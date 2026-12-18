"""Local PNG capture with document-space geometry for browser_mouse."""
import asyncio
import json
import math
from pathlib import Path
import secrets
import struct
import time

import zendriver_tools_actions as actions
import zendriver_tools_files as files
import zendriver_tools_state as state
import zendriver_tools_validation as v

MAX_SIDE = 16_384
MAX_PIXELS = 32_000_000
_CHANGED = "the document or screenshot geometry changed; inspect the page and capture again"


def validate(selector, full_page, max_dim, save_to, overwrite):
    v.check_bool(full_page, "full_page")
    v.check_bool(overwrite, "overwrite")
    if selector is not None:
        if not isinstance(selector, str) or not selector.strip():
            raise v.ValidationError("selector must be a nonblank CSS selector")
        if full_page:
            raise v.ValidationError("full_page and selector cannot be combined")
    if max_dim is not None and (type(max_dim) is not int or max_dim < 1):
        raise v.ValidationError("max_dim must be a positive integer in pixels")
    if save_to is not None:
        v.require_str(save_to, "save_to")
        if ("\x00" in save_to or Path(save_to).is_absolute()
                or Path(save_to).suffix.lower() != ".png"):
            raise v.ValidationError("save_to must be a relative .png filename")
    elif overwrite:
        raise v.ValidationError("overwrite requires an explicit save_to filename")


def destination(project_ctx, save_to, overwrite):
    """Check the destination before scrolling and again before publication."""
    if project_ctx is None:
        raise v.ValidationError("browser_screenshot needs Ayder's project context")
    if save_to is None:
        folder = files.spill_dir(project_ctx)
        name = time.strftime("%Y%m%d-%H%M%S") + "-screenshot-" + secrets.token_hex(6)
        save_to = str(folder / (name + ".png"))
    path = files.resolve_save_path(save_to, project_ctx, overwrite=overwrite)
    if path.suffix.lower() != ".png":
        raise files.SaveRefused("save_to must resolve to a .png file")
    return path


# The retained function binds all reads to one document and one element.
# Each sample reads the viewport and the crop in the same JS turn.
_READER = r"""
(({selector, full}) => {
  const root = document.documentElement;
  let element;
  return () => {
    if (root !== document.documentElement) return {changed:true};
    if (selector && !element) {
      let matches;
      try { matches = document.querySelectorAll(selector); }
      catch { return {invalid:true}; }
      for (const el of matches) {
        const r = el.getBoundingClientRect();
        if (r.width > 0 && r.height > 0 && getComputedStyle(el).visibility === 'visible') {
          element = el;
          el.scrollIntoView({block:'center', inline:'center', behavior:'instant'});
          break;
        }
      }
      if (!element) return {waiting:true};
    }
    const v = visualViewport;
    if (v.offsetLeft || v.offsetTop || v.scale > 1.0001) return {zoom:true};
    const viewport = {left:v.pageLeft, top:v.pageTop, width:v.width, height:v.height};
    let capture = viewport;
    if (element) {
      if (!element.isConnected || !element.matches(selector) ||
          getComputedStyle(element).visibility !== 'visible') return {changed:true};
      const box = element.getBoundingClientRect();
      if (!box.width || !box.height) return {changed:true};
      capture = {left:box.left+scrollX, top:box.top+scrollY,
                 width:box.width, height:box.height};
    } else if (full) {
      const doc = document.scrollingElement || root;
      capture = {left:0, top:0, width:doc.scrollWidth, height:doc.scrollHeight};
    }
    return {url:location.href, capture_css:capture, viewport_css:viewport,
            scroll_css:{x:scrollX, y:scrollY}, device_pixel_ratio:devicePixelRatio,
            visual_scale:v.scale};
  };
})
"""


async def _reader(tab, cdp, group, selector, full):
    frame = (await tab.send(cdp.page.get_frame_tree())).frame
    world = await tab.send(cdp.page.create_isolated_world(
        frame_id=frame.id_, world_name="zendriver-tools-screenshot"))
    options = json.dumps({"selector": selector, "full": full})
    obj, error = await tab.send(cdp.runtime.evaluate(
        expression=_READER + "(" + options + ")", context_id=world,
        object_group=group, allow_unsafe_eval_blocked_by_csp=True))
    if error or obj.object_id is None:
        raise actions.ActionError("could not inspect the screenshot document")
    return obj.object_id


async def _sample(tab, cdp, handle):
    from zendriver.core.connection import ProtocolException
    try:
        obj, error = await tab.send(cdp.runtime.call_function_on(
            function_declaration="function(){return this()}",
            object_id=handle, return_by_value=True))
    except ProtocolException as exc:
        if "context" in str(exc.message).lower() or "object" in str(exc.message).lower():
            raise actions.ActionError(_CHANGED) from None
        raise
    data = obj.value
    if error or not isinstance(data, dict) or data.get("changed"):
        raise actions.ActionError(_CHANGED)
    if data.get("invalid"):
        raise v.ValidationError("selector is not a valid CSS selector")
    if data.get("zoom"):
        raise actions.ActionError("reset the panned or zoomed viewport before capturing")
    return None if data.get("waiting") else data


async def _geometry(tab, cdp, handle, selector, deadline):
    previous = None
    while True:
        current = await _sample(tab, cdp, handle)
        if current and (selector is None or current == previous):
            state.waiting(None)
            return current
        previous = current
        why = ("waiting for stable screenshot geometry" if current else
               "screenshot selector is not visible")
        state.waiting(why)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise state.DeadlineExpired(why)
        await asyncio.sleep(min(.05, remaining))


def _check_size(width, height):
    if min(width, height) < 1:
        raise actions.ActionError("screenshot would be empty; enlarge the target or max_dim")
    if max(width, height) > MAX_SIDE or width * height > MAX_PIXELS:
        raise actions.ActionError(
            "screenshot exceeds 16384 pixels per side or 32000000 pixels total; "
            "use a smaller max_dim, a viewport shot or a selector")


def _clip(cdp, geometry, mode, max_dim):
    rect = geometry["capture_css"]
    if min(rect["left"], rect["top"]) < 0:
        raise actions.ActionError("screenshot extends outside the document; capture the viewport")
    w, h = rect["width"], rect["height"]
    dpr = geometry["device_pixel_ratio"]
    density = dpr * geometry["visual_scale"] if mode == "viewport" else dpr
    reduce = max_dim is not None and max(w, h) * density > max_dim
    if reduce:
        density = max_dim / max(w, h)
    size = tuple(math.floor(side * density + .5) for side in (w, h))
    _check_size(*size)
    if mode == "viewport" and not reduce:
        return None, size
    # Explicit CDP clips use document CSS coordinates and the device scale,
    # even on mobile pages whose visual viewport has a different scale.
    return cdp.page.Viewport(x=rect["left"], y=rect["top"], width=w, height=h,
                             scale=density / dpr), size


def _png_info(data, expected, max_dim):
    if len(data) < 24 or not data.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"):
        raise actions.ActionError("Chrome returned an invalid screenshot PNG")
    width, height = struct.unpack_from(">II", data, 16)
    _check_size(width, height)
    if max_dim is not None and max(width, height) > max_dim:
        raise actions.ActionError("Chrome exceeded max_dim; try a smaller max_dim")
    if abs(width - expected[0]) > 1 or abs(height - expected[1]) > 1:
        raise actions.ActionError("unexpected PNG dimensions; inspect the viewport and retry")
    return {"width": width, "height": height, "bytes": len(data)}


async def capture(ctx, selector, full_page, max_dim):
    """Return verified bytes to the synchronous caller. Never write from a late task."""
    from zendriver import cdp
    ts = state.acting()
    tab = ts.tab
    mode = "element" if selector else "full_page" if full_page else "viewport"
    group = "screenshot-" + str(time.monotonic_ns())
    try:
        handle = await _reader(tab, cdp, group, selector, full_page)
        geo = await _geometry(tab, cdp, handle, selector, ctx.deadline)
        clip, expected = _clip(cdp, geo, mode, max_dim)
        state.waiting("waiting for Chrome to capture the screenshot")
        data = await actions.capture_png(tab, clip)
        if await _sample(tab, cdp, handle) != geo:
            raise actions.ActionError(_CHANGED)
        info = _png_info(data, expected, max_dim)
        state.waiting(None)
        return data, dict(geo, tab=ts.id, mode=mode, png=info)
    finally:
        if ctx.tab_closed is None:
            try:
                await asyncio.wait_for(tab.send(cdp.runtime.release_object_group(group)), .5)
            except Exception:
                pass  # Navigation also discards the isolated context.
