"""The browser actions, shared by the tools and browser_run's steps (plan
step 3.1, L6).

Each coroutine works on the current tab within `deadline` (a
time.monotonic() value), returns plain values and raises:
- ActionError, carrying the final message and its category, for a failure
  the tool reports as is;
- state.DeadlineExpired, after state.waiting has said what was missing;
- the errors of the modules it uses (zendriver_tools_browser's,
  v.ValidationError) for the caller to map.

The tools keep their validation, file handling and formatting. The module
imports nothing from ayder_cli, so the runner can use it outside ayder.
"""
import asyncio
import json
import time
from types import SimpleNamespace

import zendriver_tools_browser as zb
import zendriver_tools_eval as zeval
import zendriver_tools_keys as zkeys
import zendriver_tools_mouse as mouse
import zendriver_tools_settle as zsettle
import zendriver_tools_state as state
import zendriver_tools_validation as v
import zendriver_tools_webmcp as zwebmcp


class ActionError(Exception):
    """A failure with its final message: category "execution" (default) or
    "validation". `connection` marks one that came from a lost connection
    to Chrome, which may be the first sign of a Chrome that stopped."""

    def __init__(self, message, category="execution", connection=False):
        super().__init__(message)
        self.category = category
        self.connection = connection


async def check_selector(selector):
    """Refuse a selector CSS does not accept, with one clear message for the
    tools and the steps (review M2), instead of the driver's error."""
    problem = await state.tab.evaluate(
        "(() => { try { document.querySelector(" + json.dumps(selector)
        + "); return null; } catch (e) { return String(e && e.name); } })()")
    if problem is not None:
        raise v.ValidationError(
            f"selector {selector!r} is not a valid CSS selector")


async def _page(tab):
    return (await tab.evaluate("location.href"),
            await tab.evaluate("document.title"))


async def navigate(deadline, url):
    """Navigate the current tab and wait for its load, as browser_navigate.
    Returns (final_url, title)."""
    final_url, title, _kind = await zb.navigate_work(
        SimpleNamespace(deadline=deadline), url)
    return final_url, title


async def settle(deadline, options, timeout_seconds,
                 skipped="the script did not run"):
    """Settle the page (F4). Returns the notices."""
    from zendriver import cdp
    return await zsettle.settle(state.tab, cdp, options, deadline,
                                timeout_seconds, skipped=skipped)


async def read(deadline, selector=None):
    """The page's or one element's visible text. Returns (text, url). An
    element that is missing is waited for until the deadline."""
    # Fetch the URL first: no driver call may run after the retry loop, and
    # the URL does not change during a read.
    if selector is not None:
        await check_selector(selector)
    url = await state.tab.evaluate("location.href")
    if selector is None:
        text = await state.tab.evaluate(
            "document.body ? document.body.innerText : ''")
        return text, url
    expr = ("(() => { const el = document.querySelector("
            + json.dumps(selector)
            + "); return el ? el.innerText : null; })()")
    # Retry only while the element is MISSING; an existing element returns
    # its text at once, even when empty (spec: lookups double as waits for an
    # element to appear).
    state.waiting(f"selector {selector!r} not found")
    while True:
        text = await state.tab.evaluate(expr)
        if text is not None:
            state.waiting(None)
            return text, url
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise state.DeadlineExpired(f"selector {selector!r} not found")
        await asyncio.sleep(min(0.1, remaining))


async def mouse_action(deadline, action, fields, navigation_start_seconds=0.3):
    async def send():
        return await mouse.dispatch(deadline, action, fields)

    if action == "click":
        return await zb.wait_after_action(state.tab, deadline, send,
                                          navigation_start_seconds)
    return await send()


async def click(deadline, selector, navigation_start_seconds=0.3):
    """Click the first visible match, then wait for a navigation the click
    starts (spec §5.2). Returns (url, title)."""
    await check_selector(selector)
    expr = ("(() => { for (const el of document.querySelectorAll("
            + json.dumps(selector) + ")) {"
            " if (el.getClientRects().length > 0) {"
            " el.scrollIntoView({block: 'center'}); el.click(); return true; } }"
            " return false; })()")

    async def act():
        state.waiting(f"selector {selector!r} not visible")
        while True:
            if deadline - time.monotonic() <= 0:
                raise state.DeadlineExpired(
                    f"selector {selector!r} not visible")
            if await state.tab.evaluate(expr):
                # The element was clicked (D50 amended): a tab that closes
                # from here on closed because of the click.
                state.action_sent("click")
                state.waiting(None)
                return
            await asyncio.sleep(0.1)

    await zb.wait_after_action(state.tab, deadline, act,
                               navigation_start_seconds)
    return await _page(state.tab)


async def type_text(deadline, selector, value, submit=False,
                    navigation_start_seconds=0.3):
    """Replace the value of the first ready text field (spec rev5, §8.3).
    Returns (length typed, (url, title) after submit or None)."""
    from zendriver import cdp
    await check_selector(selector)
    sel = json.dumps(selector)
    val = json.dumps(value)
    # Readiness (spec rev5): the target is the first match that is a text
    # field with a positive rendered box — sites often repeat a selector for a
    # hidden mobile or collapsed copy — or, if none is, the first match, whose
    # blocking reason is reported. The target must be editable and able to
    # take focus. Returns the blocking reason, or null once ready — focus
    # taken, the target kept on the window for the later checks, and the old
    # value selected via el.select() so Backspace replaces it
    # (setSelectionRange throws on type=email/number, which would append
    # instead of replace). A zero-sized control can still take focus, so the
    # box check comes first.
    key = "Symbol.for('zendriver-tools.typeTarget')"
    ready = (
        "(() => { const els = Array.from(document.querySelectorAll(" + sel + "));"
        " if (!els.length) return 'not found';"
        " const types = ['text','search','tel','url','password','email','number'];"
        " const isText = (e) => e.tagName === 'TEXTAREA' || (e.tagName === 'INPUT' &&"
        "   types.indexOf((e.type || '').toLowerCase()) !== -1);"
        " const shown = (e) => { const r = e.getBoundingClientRect();"
        "   return r.width > 0 && r.height > 0; };"
        " const el = els.find((e) => isText(e) && shown(e)) || els[0];"
        " const n = els.length > 1 ? ' (first of ' + els.length + ' matches)' : '';"
        " if (!isText(el)) return 'not a text field' + n;"
        " if (!shown(el)) return 'hidden' + n;"
        " if (el.disabled || el.readOnly) return 'not editable';"
        " el.focus();"
        " if (document.activeElement !== el) return 'not focused';"
        " window[" + key + "] = el;"
        " try { el.select(); } catch (e) {}"
        " return null; })()")
    focused = ("(() => { const el = window[" + key + "];"
               " return !!el && document.activeElement === el; })()")
    # Post-check: compare the field's value in-page and return only whether
    # it matches, the length present and whether the field still has focus —
    # never either value.
    post = ("(() => { const el = window[" + key + "]; delete window[" + key + "];"
            " if (!el || typeof el.value !== 'string')"
            "   return {match: false, len: -1, focused: false};"
            " return {match: el.value === " + val + ", len: el.value.length,"
            " focused: document.activeElement === el}; })()")

    last_reason = "not found"
    state.waiting(f"selector {selector!r} not ready: {last_reason}")
    while True:
        if deadline - time.monotonic() <= 0:
            raise state.DeadlineExpired(
                f"selector {selector!r} not ready: {last_reason}")
        reason = await state.tab.evaluate(ready)
        if reason is None:
            state.waiting(None)
            break
        last_reason = reason
        state.waiting(f"selector {selector!r} not ready: {reason}")
        await asyncio.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
    for kind in ("keyDown", "keyUp"):
        await state.tab.send(cdp.input_.dispatch_key_event(
            type_=kind, key="Backspace", code="Backspace",
            windows_virtual_key_code=8, native_virtual_key_code=8))
    # A Backspace/keydown handler may have moved focus; stop without
    # replaying the edit so the element that took focus is not typed into.
    if not await state.tab.evaluate(focused):
        raise ActionError(
            "Focus left the field during the edit; input was not sent.")
    if value:
        await state.tab.send(cdp.input_.insert_text(value))
    result = await state.tab.evaluate(post)
    length = result.get("len", 0)
    if not result.get("match"):
        raise ActionError(f"The field did not retain the requested text "
                          f"({length} characters present).")
    if not submit:
        return length, None
    # submit (spec §8.3): Enter in the same field, only while it still has
    # focus, then the navigation wait of §5.2.
    if not result.get("focused"):
        raise ActionError(
            "Focus left the field after typing; Enter was not pressed.")
    enter = zkeys.resolve_key("Enter")

    async def press_enter():
        state.action_sent("form submit")
        await zkeys.dispatch(state.tab, cdp, enter)

    await zb.wait_after_action(state.tab, deadline, press_enter,
                               navigation_start_seconds)
    return length, await _page(state.tab)


async def press(deadline, key, mask=0, commands=None, selector=None,
                navigation_start_seconds=0.3):
    """Send one real key (spec §8.3, F8, D38), `key` a resolved
    zendriver_tools_keys.Key. With a selector, the first visible match is
    focused (never clicked) first. Then the navigation wait of §5.2.
    Returns (url, title)."""
    from zendriver import cdp
    if selector is not None:
        await check_selector(selector)
        # Readiness: the first match with a rendered box; focus() it and
        # report whether it took focus. Returns null while none is visible.
        focus = ("(() => { for (const el of document.querySelectorAll("
                 + json.dumps(selector) + ")) {"
                 " if (el.getClientRects().length > 0) { el.focus();"
                 " return document.activeElement === el ? 'focused'"
                 " : 'not focusable'; } } return null; })()")
        state.waiting(f"selector {selector!r} not visible")
        while True:
            if deadline - time.monotonic() <= 0:
                raise state.DeadlineExpired(
                    f"selector {selector!r} not visible")
            outcome = await state.tab.evaluate(focus)
            if outcome == "focused":
                state.waiting(None)
                break
            if outcome == "not focusable":
                raise zb.NavigationError(
                    f"selector {selector!r} matched an element that "
                    "cannot take focus; the key was not sent")
            await asyncio.sleep(0.1)

    async def act():
        state.action_sent("key press")
        await zkeys.dispatch(state.tab, cdp, key, mask, commands)

    await zb.wait_after_action(state.tab, deadline, act,
                               navigation_start_seconds)
    return await _page(state.tab)


def _protocol_message(e):
    """A driver error's message: a page exception's description, or else
    the first line only. zendriver appends "command:" and "params:" lines,
    and params holds the whole expression, which in browser_run includes
    every stored value (review N2)."""
    detail = e.args[0] if e.args else None
    exc_obj = getattr(detail, "exception", None)
    if exc_obj is not None and getattr(exc_obj, "description", None):
        return exc_obj.description
    msg = getattr(detail, "text", None) or getattr(e, "message", None) \
        or str(e)
    first = str(msg).strip().split("\n")[0].strip()
    return first or type(e).__name__


# What zendriver raises itself when its connection to Chrome goes away; a
# ProtocolException that answers a command carries Chrome's error object.
_CONNECTION_MESSAGES = ("target session was detached",
                        "connection was closed")


def connection_error(exc):
    """Whether exc says the connection to Chrome went away (review N4), as
    opposed to an answer from a running Chrome or the plugin's own
    errors."""
    if type(exc).__name__ == "ProtocolException":
        first = exc.args[0] if exc.args else None
        return isinstance(first, str) and first.startswith(
            _CONNECTION_MESSAGES)
    if isinstance(exc, (ConnectionError, EOFError)):
        return True
    return type(exc).__name__ in ("ConnectionClosed", "ConnectionClosedError",
                                  "ConnectionClosedOK")


def lost_connection(exc):
    """connection_error, also for an ActionError made from one."""
    if isinstance(exc, ActionError):
        return exc.connection
    return connection_error(exc)


async def evaluate(script, bindings=None):
    """Run the agent's script once (spec §7). Returns (json_text, notice).
    A failure raises ActionError("eval failed: …"). `bindings` (vars,
    lists) are passed as values the script can read (browser_run)."""
    from zendriver import cdp
    from zendriver.core.connection import ProtocolException
    state.waiting("the script did not finish")
    try:
        json_text, notice = await zeval.evaluate(
            state.tab, cdp, script, bindings,
            on_send=lambda: state.action_sent("script"))
    except zeval.EvalFailed as e:
        raise ActionError(f"eval failed: {e}") from None
    except ProtocolException as e:
        raise ActionError(f"eval failed: {_protocol_message(e)}",
                          connection=connection_error(e)) from None
    state.waiting(None)
    return json_text, notice


WEBMCP_OFF = ("WebMCP is off for this browser; call browser_close, then "
              "browser_open(..., webmcp=true).")


async def _require_webmcp():
    from zendriver import cdp
    if state.webmcp_setting is False:
        raise ActionError(WEBMCP_OFF)
    if not await zb.webmcp_available(state.tab):
        info = await state.tab.send(cdp.browser.get_version())
        product = info[1]
        ver = product.split("/", 1)[-1] if "/" in product else product
        raise ActionError(f"WebMCP is not available on this page "
                          f"(Chrome {ver}).")


def _webmcp_tool_json(t, fid, frame, origin):
    obj = {"name": t["name"], "description": t.get("description", ""),
           "inputSchema": t.get("inputSchema") or {},
           "declarative": t.get("backendNodeId") is not None,
           "frameId": fid, "frame": frame, "origin": origin}
    ann = t.get("annotations") or {}
    mapped = {}
    if ann.get("readOnly") is not None:
        mapped["readOnlyHint"] = ann["readOnly"]
    if ann.get("untrustedContent") is not None:
        mapped["untrustedContentHint"] = ann["untrustedContent"]
    if ann.get("consequential") is not None:
        mapped["consequentialHint"] = ann["consequential"]
    if ann.get("autosubmit") is not None:
        mapped["autosubmit"] = ann["autosubmit"]
    if mapped:
        obj["annotations"] = mapped
    return obj


async def webmcp_list(deadline):
    """The WebMCP tools of every frame. Returns (url, tools)."""
    from zendriver import cdp
    await _require_webmcp()
    await zb.settle_webmcp(deadline)
    tree = await state.tab.send(cdp.page.get_frame_tree())
    frames = {}

    def walk(node):
        f = node.frame
        frames[str(f.id_)] = (
            "main" if f.parent_id is None else "child", f.security_origin)
        for c in node.child_frames or []:
            walk(c)
    walk(tree)
    tools = []
    for (fid, name), t in state.webmcp_tools.items():
        frame, origin = frames.get(fid, ("child", ""))
        tools.append(_webmcp_tool_json(t, fid, frame, origin))
    tools.sort(key=lambda x: (x["name"], x["frameId"]))
    return await state.tab.evaluate("location.href"), tools


def _webmcp_error_message(ev):
    exc = ev.exception
    if exc is not None and getattr(exc, "description", None):
        return exc.description.split("\n")[0]
    if ev.error_text:
        return ev.error_text
    return "no error message"


async def webmcp_call(deadline, name, arguments, frame_id=None,
                      navigation_start_seconds=0.3):
    """Call a page's WebMCP tool, then wait for a navigation it starts
    (spec §5.2). Returns (url, output)."""
    from zendriver import cdp
    await _require_webmcp()
    not_found = ActionError(f"No WebMCP tool named '{name}' on this page; "
                            "call browser_webmcp_list.")
    await zb.settle_webmcp(deadline)
    tree = await state.tab.send(cdp.page.get_frame_tree())
    main_fid = str(tree.frame.id_)
    origins = {}

    def walk(node):
        origins[str(node.frame.id_)] = node.frame.security_origin
        for c in node.child_frames or []:
            walk(c)
    walk(tree)
    matches = [(fid, t) for (fid, n), t in state.webmcp_tools.items()
               if n == name]
    if frame_id is not None:
        matches = [(fid, t) for fid, t in matches if fid == frame_id]
        if not matches:
            raise not_found
        fid = matches[0][0]
    else:
        main_matches = [fid for fid, _ in matches if fid == main_fid]
        if main_matches:
            fid = main_matches[0]
        elif len(matches) == 1:
            fid = matches[0][0]
        elif len(matches) > 1:
            listing = ", ".join(f"{f} ({origins.get(f, '')})"
                                for f, _ in matches)
            raise ActionError(f"Several frames register '{name}'; pass "
                              f"frame_id to choose. Frames: {listing}.")
        else:
            raise not_found
    zwebmcp.register_parser()

    async def call():
        # The call goes out now (D50 amended, final re-check N4): a tab
        # that closes from here on closed because of it.
        state.action_sent("WebMCP call")
        try:
            resp = await state.tab.send(
                zwebmcp.invoke_tool(fid, name, arguments))
        except Exception as e:
            if "Tool not found" in str(e):
                return None
            raise
        invocation_id = resp["invocationId"]
        try:
            return await zb.wait_webmcp_response(invocation_id, deadline, name)
        except BaseException:
            try:
                await asyncio.shield(state.tab.send(
                    zwebmcp.cancel_invocation(invocation_id)))
            except Exception:
                pass
            raise

    # A tool that navigates the page returns the new page (spec §5.2).
    ev = await zb.wait_after_action(state.tab, deadline, call,
                                    navigation_start_seconds)
    if ev is None:
        raise not_found
    url = await state.tab.evaluate("location.href")
    if ev.status == "Completed":
        return url, ev.output
    if ev.status == "Error":
        raise ActionError(
            f"WebMCP tool '{name}' failed: {_webmcp_error_message(ev)}")
    raise ActionError(f"WebMCP tool '{name}' was cancelled.")


async def wait_for(deadline, selector):
    """Wait until an element matching the selector has a rendered box
    (browser_run's wait_for step). An element present with no box does not
    count."""
    await check_selector(selector)
    expr = ("(() => { for (const el of document.querySelectorAll("
            + json.dumps(selector) + ")) {"
            " if (el.getClientRects().length > 0) return true; }"
            " return false; })()")
    state.waiting(f"selector {selector!r} not visible")
    while True:
        if await state.tab.evaluate(expr):
            state.waiting(None)
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise state.DeadlineExpired(f"selector {selector!r} not visible")
        await asyncio.sleep(min(0.1, remaining))


async def screenshot(deadline, full_page=False, selector=None):
    """PNG bytes of the viewport, the whole page, or the first visible
    element matching the selector (scrolled into view first)."""
    from zendriver import cdp
    clip = None
    if selector is not None:
        await check_selector(selector)
        expr = ("(() => { for (const el of document.querySelectorAll("
                + json.dumps(selector) + ")) {"
                " const r = el.getBoundingClientRect();"
                " if (r.width > 0 && r.height > 0) {"
                " el.scrollIntoView({block: 'center'});"
                " const q = el.getBoundingClientRect();"
                " return {x: q.left + scrollX, y: q.top + scrollY,"
                " width: q.width, height: q.height}; } }"
                " return null; })()")
        state.waiting(f"selector {selector!r} not visible")
        while True:
            box = await state.tab.evaluate(expr)
            if box:
                state.waiting(None)
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise state.DeadlineExpired(
                    f"selector {selector!r} not visible")
            await asyncio.sleep(min(0.1, remaining))
        clip = cdp.page.Viewport(x=box["x"], y=box["y"], width=box["width"],
                                 height=box["height"], scale=1)
    elif full_page:
        size = await state.tab.evaluate(
            "({width: document.documentElement.scrollWidth,"
            " height: Math.max(document.documentElement.scrollHeight,"
            " document.body ? document.body.scrollHeight : 0)})")
        clip = cdp.page.Viewport(x=0, y=0, width=size["width"],
                                 height=size["height"], scale=1)
    return await capture_png(state.tab, clip)


async def capture_png(tab, clip):
    """The shared CDP operation for browser_run and standalone screenshots."""
    import base64
    from zendriver import cdp
    data = await tab.send(cdp.page.capture_screenshot(
        format_="png", clip=clip, capture_beyond_viewport=clip is not None))
    if not data:
        raise ActionError("the screenshot came back empty")
    return base64.b64decode(data)
