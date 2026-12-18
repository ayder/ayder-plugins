"""Validate and dispatch mouse input on the pinned tab. Chrome is imported lazily."""
import asyncio
import json
import sys
import time

import zendriver_tools_state as state
import zendriver_tools_validation as v


UNSET = object()
_TARGET = {"selector", "x", "y"}
_FIELDS = {"click": {"button"}, "hover": set(), "wheel": {"delta_x", "delta_y"}}


class MouseError(Exception):
    """Targeting failed, possibly after the move."""


def validate(action, fields, *, deferred=()):
    """Shared by the standalone call and the runner, including after substitution."""
    if not isinstance(action, str) or action not in _FIELDS:
        raise v.ValidationError("action must be click, hover or wheel")
    if not isinstance(fields, dict):
        raise v.ValidationError(f"{action} must be an object")
    for key in fields:
        if key not in _TARGET and key not in _FIELDS[action]:
            raise v.ValidationError(f"{key} is not supported for {action}")
    if "selector" in fields:
        if "x" in fields or "y" in fields:
            raise v.ValidationError("give selector or both x and y, never both forms")
        if not isinstance(fields["selector"], str) or not fields["selector"].strip():
            raise v.ValidationError("selector must be a nonblank CSS selector")
    elif "x" not in fields or "y" not in fields:
        raise v.ValidationError("give selector or both x and y")
    for key in ("x", "y", "delta_x", "delta_y"):
        if key not in fields or key in deferred:
            continue
        n = fields[key]
        if (isinstance(n, bool) or not isinstance(n, (int, float))
                or not -sys.float_info.max <= n <= sys.float_info.max):
            raise v.ValidationError(f"{key} must be a finite number")
        if key in ("x", "y") and n < 0:
            raise v.ValidationError(f"{key} must be nonnegative")
    if action == "click" and fields.get("button", "left") not in ("left", "right"):
        raise v.ValidationError("button must be left or right")
    if action == "wheel" and not (fields.get("delta_x") or fields.get("delta_y")):
        raise v.ValidationError("wheel requires a nonzero delta_x or delta_y")


def describe(receipt):
    what = receipt["action"]
    if what == "click":
        what = receipt["button"] + " click"
    text = f"mouse {what} sent at ({receipt['x']}, {receipt['y']}) CSS px"
    if "requested_x" in receipt:
        text += f" (requested {receipt['requested_x']}, {receipt['requested_y']})"
    if what == "wheel":
        text += f" | delta_x={receipt['delta_x']} delta_y={receipt['delta_y']}"
    return text


# A closure in an isolated world retains real node references between CDP
# commands. A page can replace an element while keeping its id and attributes.
_TARGET_JS = r"""
(options => {
  const {selector, action} = options;
  const token = s => s.replace(/[^a-zA-Z0-9_-]/g,
      c => "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0"));
  const label = n => n ? token(n.localName.slice(0, 32)) +
      (n.id ? "#" + token(n.id.slice(0, 64)) : "") : "none";
  const rendered = n => getComputedStyle(n).visibility === "visible" &&
      Array.from(n.getClientRects()).some(r => r.width > 0 && r.height > 0);
  const first = () => Array.from(document.querySelectorAll(selector)).find(rendered);
  const contains = (n, h) => n === h || n.contains(h);
  const ancestors = new Set();
  const relation = (a,b) => !b ? "missing" : a === b ? "same" :
      a.contains(b) ? "descendant" : ancestors.has(b) ? "ancestor" : "unrelated";
  function center(node, width, height) {
    let l = 0, t = 0, r = width, b = height;
    for (let p = node.parentElement; p && p !== document.documentElement; p = p.parentElement) {
      const s = getComputedStyle(p), box = p.getBoundingClientRect();
      const x = box.left + p.clientLeft, y = box.top + p.clientTop;
      if (s.overflowX !== "visible") {
        l = Math.max(l, x); r = Math.min(r, x + p.clientWidth);
      }
      if (s.overflowY !== "visible") {
        t = Math.max(t, y); b = Math.min(b, y + p.clientHeight);
      }
    }
    for (const box of node.getClientRects()) {
      const x1 = Math.max(l, box.left), x2 = Math.min(r, box.right);
      const y1 = Math.max(t, box.top), y2 = Math.min(b, box.bottom);
      if (x1 < x2 && y1 < y2) return [(x1+x2)/2, (y1+y2)/2];
    }
  }
  let node, original, before, scrolled = false, x, y;
  if (selector) {
    try { document.querySelector(selector); }
    catch { return () => ({invalid:"selector is not a valid CSS selector"}); }
  }
  return () => {
    const v = visualViewport, w = v.width, h = v.height;
    if (v.offsetLeft || v.offsetTop || v.scale > 1.0001)
      return {error:"panned or zoomed viewport, reset the viewport before targeting"};
    if (original) {
      const now = document.elementFromPoint(x,y);
      if (now !== original || (node && (first() !== node || !contains(node,now))) ||
          (action === "click" && now.closest(":disabled"))) {
        return {error:"target changed at ("+x+", "+y+"). Untrusted nodes: before "+
                before+", after "+label(now)+" ("+relation(original,now)+")"};
      }
      return {ok:true};
    }
    let px = options.x, py = options.y;
    if (selector) {
      if (!node) node = first();
      if (!node) return {wait:"no rendered match for selector"};
      if (!node.isConnected || !node.matches(selector))
        return {error:"original selector target detached or changed, inspect the page again"};
      if (!rendered(node)) return {wait:"original selector target hidden"};
      let point = center(node,w,h);
      if (!point && !scrolled) {
        scrolled = true;
        node.scrollIntoView({block:"center", inline:"center", behavior:"instant"});
        return {wait:"selector target outside visible area"};
      }
      if (!point) return {wait:"selector target outside visible area"};
      [px,py] = point;
    }
    if (px < 0 || py < 0 || px >= w || py >= h)
      return {invalid:"point outside viewport ("+w+" x "+h+" CSS px)"};
    x = Math.floor(px); y = Math.floor(py);
    const hit = document.elementFromPoint(x,y);
    if (!hit || hit !== document.elementFromPoint(px,py))
      return {error:"ambiguous or missing hit, choose a point farther inside the target"};
    if (node && !contains(node,hit))
      return {wait:"target covered by untrusted node "+label(hit)};
    if (action === "click" && hit.closest(":disabled"))
      return {error:"cannot click a disabled control"};
    original = hit; before = label(hit);
    for (let n = hit.parentElement; n; n = n.parentElement) ancestors.add(n);
    return {x,y,...(px === x && py === y ? {} : {requested_x:px, requested_y:py})};
  };
})
"""


async def _target(tab, cdp, group, options):
    tree = await tab.send(cdp.page.get_frame_tree())
    world = await tab.send(cdp.page.create_isolated_world(
        frame_id=tree.frame.id_, world_name="zendriver-tools-mouse"))
    obj, error = await tab.send(cdp.runtime.evaluate(
        expression=_TARGET_JS + "(" + json.dumps(options) + ")",
        context_id=world, object_group=group, allow_unsafe_eval_blocked_by_csp=True))
    if error or obj.object_id is None:
        raise MouseError("cannot prepare target in the current document")
    return obj.object_id


async def _check(tab, cdp, handle):
    from zendriver.core.connection import ProtocolException
    try:
        obj, error = await tab.send(cdp.runtime.call_function_on(
            function_declaration="function(){return this()}",
            object_id=handle, return_by_value=True))
    except ProtocolException as exc:
        if "context" in str(exc.message).lower() or "object" in str(exc.message).lower():
            raise MouseError("document changed, inspect the page again") from None
        raise
    if error or not isinstance(obj.value, dict):
        raise MouseError("could not verify the mouse target in this document")
    data = obj.value
    if "invalid" in data:
        raise v.ValidationError(data["invalid"])
    if "error" in data:
        raise MouseError(data["error"])
    return data


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise state.DeadlineExpired(state.current_call.waiting or "mouse deadline reached")
    return remaining


async def _click(tab, cdp, point, button, call, deadline):
    mask = 1 if button == "left" else 2
    args = dict(point, button=cdp.input_.MouseButton(button), click_count=1)
    _remaining(deadline)
    pressed = False
    call.mouse_stage = "mouse press attempted, delivery uncertain"
    try:
        await tab.send(cdp.input_.dispatch_mouse_event(
            type_="mousePressed", buttons=mask, **args))
        pressed = True
    finally:
        # Once a press may have reached Chrome, release on this tab only.
        # The bounded cleanup runs before the call lock is released.
        if call.tab_closed is None:
            call.mouse_stage = "mouse release attempted, click delivery uncertain"
            release = tab.send(cdp.input_.dispatch_mouse_event(
                type_="mouseReleased", buttons=0, **args))
            if pressed:
                # A click listener may take time. The caller's deadline
                # bounds an ordinary release, including any page work.
                await release
            else:
                # Only an interrupted press needs a separate cleanup bound.
                try:
                    await asyncio.wait_for(release, timeout=1)
                except Exception:
                    pass  # preserve the original error and uncertainty


async def dispatch(deadline, action, fields):
    """One move, then at most one click or wheel. Never replay a partial gesture."""
    from zendriver import cdp
    ts, call = state.acting(), state.current_call
    tab = ts.tab
    group = "mouse-" + str(time.monotonic_ns())
    state.waiting("checking mouse target")
    try:
        handle = await _target(tab, cdp, group, dict(fields, action=action))
        while True:
            _remaining(deadline)
            result = await _check(tab, cdp, handle)
            if "wait" not in result:
                break
            state.waiting(result["wait"])
            await asyncio.sleep(min(.05, _remaining(deadline)))
        point = {k: result[k] for k in ("x", "y")}
        receipt = dict(result, action=action, tab=ts.id)
        state.waiting(None)
        _remaining(deadline)
        call.mouse_pending = True
        call.mouse_stage = "pointer move attempted, delivery uncertain"
        await tab.send(cdp.input_.dispatch_mouse_event(type_="mouseMoved", **point))
        if action != "hover":
            call.mouse_pending = False
            call.mouse_stage = f"move sent, {action} withheld"
            await _check(tab, cdp, handle)
            _remaining(deadline)
            call.mouse_pending = True
            if action == "wheel":
                deltas = {k: fields.get(k, 0) for k in ("delta_x", "delta_y")}
                receipt.update(deltas)
                call.mouse_stage = "wheel attempted, delivery uncertain"
                await tab.send(cdp.input_.dispatch_mouse_event(
                    type_="mouseWheel", **point, **deltas))
            else:
                receipt["button"] = fields.get("button", "left")
                await _click(tab, cdp, point, receipt["button"], call, deadline)
        if call.tab_closed is not None:
            raise MouseError("tab closed during dispatch")
        call.mouse_pending = False
        call.mouse_stage = f"mouse {action} sent"
        state.action_sent("mouse " + action)
        return receipt
    finally:
        # A navigation already drops all handles with the execution context.
        if call.tab_closed is None:
            try:
                await asyncio.wait_for(tab.send(cdp.runtime.release_object_group(group)), .5)
            except Exception:
                pass
