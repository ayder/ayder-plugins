"""Tool handlers — the only func_ref target. All mutable state lives in
zendriver_tools_state (never re-imported by ayder). MVP: one tab.

Every plugin-local import is at module level: ayder's loader puts the plugin
folder on sys.path only while the plugin loads, so a sibling imported first
inside a tool function cannot be found at call time. zendriver itself is an
installed package and stays lazy (imported inside zendriver_tools_browser's
functions), so loading the definitions does not import it."""
import datetime
import functools
import json
import time

from ayder_cli.core.result import ToolError, ToolSuccess

import zendriver_tools_browser as zb
import zendriver_tools_chrome as chrome
import zendriver_tools_eval as zeval
import zendriver_tools_files as zf
import zendriver_tools_keys as zkeys
import zendriver_tools_process as process
import zendriver_tools_profiles as profiles
import zendriver_tools_settle as zsettle
import zendriver_tools_state as state
import zendriver_tools_validation as v
import zendriver_tools_webmcp as zwebmcp
from zendriver_tools_format import (format_eval, format_read, format_saved,
                                    untrusted_line)


def page_line(url, title):
    """The untrusted-content line, then `<tab id> | <url> | <title>`: the
    output of the action tools (spec §5.2)."""
    return f"{untrusted_line(url)}\n{state.current_tab_id()} | {url} | {title}"

MISSING_DRIVER = (
    "zendriver is not installed in ayder's Python environment. Reinstall the "
    "plugin with its dependencies: ayder install-plugin <source> --force --yes")


def _err(exc):
    return ToolError(str(exc), "validation")


# Raised by argument checks that run before any browser work.
_INVALID = (v.ValidationError, zf.SaveRefused)


def _save_path(save_to, project_ctx, save_in_project=False, overwrite=False,
               preview_chars=500):
    """Resolve save_to before the browser works (spec §3.1, H5): a refused
    path raises zf.SaveRefused and nothing runs. None without save_to."""
    if save_in_project is not False:
        v.check_bool(save_in_project, "save_in_project")
    v.check_bool(overwrite, "overwrite")
    v.check_preview_chars(preview_chars)
    if save_to is None:
        return None
    return zf.resolve_save_path(save_to, project_ctx, save_in_project,
                                overwrite)


def _deliver(fmt, url, payload, max_chars, save_path, project_ctx, tool,
             note=None, overwrite=False, preview_chars=500):
    """The tool's output for a payload: written to save_path when given,
    otherwise fmt (format_eval or format_read) under max_chars. A payload
    over max_chars is first spilled whole to a new file named in the notice
    (spec §3.2); with no project context it is cut as before. A save_to
    write that fails after the call adds the error and falls back to the
    inline output with its spill, so the result of a call that ran is
    never dropped (spec §3.1, review H1)."""
    if save_path is not None:
        try:
            write = zf.write_replace if overwrite else zf.write_new
            chars, nbytes = write(save_path, payload)
        except OSError as e:
            failed = f"[Not saved to {save_path}: {e.strerror or e}.]"
            note = failed if note is None else f"{failed}\n{note}"
        else:
            return format_saved(url, payload, save_path, chars, nbytes,
                                preview_chars, note=note)
    if len(payload) <= max_chars or project_ctx is None:
        return fmt(url, payload, max_chars, note=note)
    ext = "txt" if fmt is format_read else "json"
    try:
        spill = zf.write_spill(project_ctx, tool, ext, payload,
                               datetime.datetime.now())
    except (OSError, zf.SaveRefused) as e:
        err = getattr(e, "strerror", None) or str(e)
        return fmt(url, payload, max_chars, note=note, spill_error=err)
    return fmt(url, payload, max_chars, note=note, spill=spill)


def _missing_driver(exc):
    return (isinstance(exc, ModuleNotFoundError)
            and (exc.name or "").split(".")[0] == "zendriver")


def _map_error(exc):
    if _missing_driver(exc):
        return ToolError(MISSING_DRIVER, "execution")
    if isinstance(exc, (v.ValidationError, zf.SaveRefused,
                        profiles.ProfileError)):
        return ToolError(str(exc), "validation")
    if isinstance(exc, state.DeadlineExpired):
        return ToolError(state.deadline_message(exc), "execution")
    if isinstance(exc, (chrome.ChromeError, zb.NavigationError,
                        zsettle.Navigated,
                        zb.StillShuttingDown, zb.ConfigMismatch)):
        return ToolError(str(exc), "execution")
    return ToolError(f"browser error: {exc}", "execution")


def browser_open(url, profile=None, headless=None, console=None, webmcp=None,
                 device=None, timeout_seconds=30):
    try:
        v.check_url(url)
        v.check_profile(profile)
        v.check_timeout(timeout_seconds)
        if headless is not None:
            v.check_bool(headless, "headless")
        if console is not None:
            v.check_bool(console, "console")
        if webmcp is not None:
            v.check_bool(webmcp, "webmcp")
        if device is not None:
            v.check_device(device)
    except v.ValidationError as e:
        return _err(e)
    try:
        final_url, title, kind = state.run_call(
            functools.partial(zb.open_work, url=url, profile=profile,
                              headless=headless, console=console, webmcp=webmcp,
                              device=device),
            timeout_s=timeout_seconds, startup=True,
            cleanup=process.cleanup_launch)
    except Exception as e:
        return _map_error(e)
    return ToolSuccess(
        f"{untrusted_line(final_url)}\nt1 | {final_url} | {title} | {kind}")


STARTED_NOTICE = ("[No browser was running; started one with "
                  "browser_open's defaults.]")


def browser_navigate(url=None, timeout_seconds=30):
    """Move the running browser's current tab to url and wait for its load,
    exactly as browser_open does on a running browser (spec §5, F3). With
    no browser running, start one with browser_open's defaults (the same
    launch path) and say so."""
    try:
        v.check_url(url)
        v.check_timeout(timeout_seconds)
    except v.ValidationError as e:
        return _err(e)
    if state.browser is None:
        try:
            final_url, title, _kind = state.run_call(
                functools.partial(zb.open_work, url=url, profile=None,
                                  headless=None),
                timeout_s=timeout_seconds, startup=True,
                cleanup=process.cleanup_launch)
        except Exception as e:
            return _map_error(e)
        return ToolSuccess(f"{untrusted_line(final_url)}\n{STARTED_NOTICE}\n"
                           f"{state.current_tab_id()} | {final_url} | {title}")
    try:
        final_url, title, _kind = state.run_call(
            functools.partial(zb.navigate_work, url=url),
            timeout_s=timeout_seconds)
    except Exception as e:
        return _map_error(e)
    return ToolSuccess(page_line(final_url, title))


def _settle_note(notices, note=None):
    """The settle notices, then the tool's own notice, after the header."""
    lines = list(notices) + ([note] if note else [])
    return "\n".join(lines) if lines else None


def browser_read(selector=None, max_chars=20000, timeout_seconds=30,
                 save_to=None, overwrite=False, preview_chars=500,
                 settle=False, project_ctx=None):
    try:
        v.check_timeout(timeout_seconds)
        v.check_max_chars(max_chars)
        if selector is not None:
            v.require_str(selector, "selector")
        settle_options = zsettle.check_settle(settle)
        v.require_browser(state.browser is not None)
        # Read permission: the scratch directory only (U3).
        save_path = _save_path(save_to, project_ctx, overwrite=overwrite,
                               preview_chars=preview_chars)
    except _INVALID as e:
        return _err(e)
    import json

    async def work(ctx):
        import asyncio
        from zendriver import cdp
        notices = []
        if settle_options is not None:
            notices = await zsettle.settle(state.tab, cdp, settle_options,
                                           ctx.deadline, timeout_seconds,
                                           skipped="nothing was read")
        # Fetch the URL first: no driver call may run after the retry loop,
        # and the URL does not change during a read.
        url = await state.tab.evaluate("location.href")
        if selector is None:
            text = await state.tab.evaluate(
                "document.body ? document.body.innerText : ''")
        else:
            expr = ("(() => { const el = document.querySelector("
                    + json.dumps(selector) + "); return el ? el.innerText : null; })()")
            # Retry only while the element is MISSING; an existing element
            # returns its text at once, even when empty (spec: lookups double
            # as waits for an element to appear).
            state.waiting(f"selector {selector!r} not found")
            while True:
                text = await state.tab.evaluate(expr)
                if text is not None:
                    state.waiting(None)
                    break
                remaining = ctx.deadline - time.monotonic()
                if remaining <= 0:
                    raise state.DeadlineExpired(
                        f"selector {selector!r} not found")
                await asyncio.sleep(min(0.1, remaining))
        return text, url, notices

    try:
        text, url, notices = state.run_call(work, timeout_s=timeout_seconds)
    except Exception as e:
        return _map_error(e)
    return ToolSuccess(_deliver(format_read, url, text, max_chars, save_path,
                                project_ctx, "browser_read",
                                note=_settle_note(notices),
                                overwrite=overwrite,
                                preview_chars=preview_chars))


def browser_click(selector=None, timeout_seconds=30,
                  navigation_start_seconds=0.3):
    try:
        v.require_str(selector, "selector")
        v.check_timeout(timeout_seconds)
        v.check_navigation_start(navigation_start_seconds)
        v.require_browser(state.browser is not None)
    except v.ValidationError as e:
        return _err(e)
    import json

    async def work(ctx):
        import asyncio
        expr = ("(() => { for (const el of document.querySelectorAll("
                + json.dumps(selector) + ")) {"
                " if (el.getClientRects().length > 0) {"
                " el.scrollIntoView({block: 'center'}); el.click(); return true; } }"
                " return false; })()")
        async def click():
            state.waiting(f"selector {selector!r} not visible")
            while True:
                if ctx.deadline - time.monotonic() <= 0:
                    raise state.DeadlineExpired(
                        f"selector {selector!r} not visible")
                if await state.tab.evaluate(expr):
                    state.waiting(None)
                    return
                await asyncio.sleep(0.1)

        # A click that starts a navigation returns the new page (spec §5.2).
        await zb.wait_after_action(state.tab, ctx.deadline, click,
                                   navigation_start_seconds)
        url = await state.tab.evaluate("location.href")
        title = await state.tab.evaluate("document.title")
        return url, title

    try:
        url, title = state.run_call(work, timeout_s=timeout_seconds)
    except Exception as e:
        return _map_error(e)
    return ToolSuccess(page_line(url, title))


def browser_type(selector=None, value=None, timeout_seconds=30, submit=False,
                 navigation_start_seconds=0.3):
    try:
        v.require_str(selector, "selector")
        if not isinstance(value, str):
            raise v.ValidationError("value is required and must be a string")
        v.check_bool(submit, "submit")
        v.check_navigation_start(navigation_start_seconds)
        v.check_timeout(timeout_seconds)
        v.require_browser(state.browser is not None)
    except v.ValidationError as e:
        return _err(e)
    import json
    from zendriver import cdp

    sel = json.dumps(selector)
    val = json.dumps(value)
    # Readiness (spec rev5): the target is the first match that is a text field
    # with a positive rendered box — sites often repeat a selector for a hidden
    # mobile or collapsed copy — or, if none is, the first match, whose
    # blocking reason is reported. The target must be editable and able to
    # take focus. Returns the blocking reason, or null once ready — focus taken,
    # the target kept on the window for the later checks, and the old value
    # selected via el.select() so Backspace replaces it (setSelectionRange
    # throws on type=email/number, which would append instead of replace). A
    # zero-sized control can still take focus, so the box check comes first.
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
    # Post-check: compare the field's value in-page and return only whether it
    # matches, the length present and whether the field still has focus —
    # never either value.
    post = ("(() => { const el = window[" + key + "]; delete window[" + key + "];"
            " if (!el || typeof el.value !== 'string')"
            "   return {match: false, len: -1, focused: false};"
            " return {match: el.value === " + val + ", len: el.value.length,"
            " focused: document.activeElement === el}; })()")

    last_reason = ["not found"]

    async def work(ctx):
        import asyncio
        state.waiting(f"selector {selector!r} not ready: {last_reason[0]}")
        while True:
            if ctx.deadline - time.monotonic() <= 0:
                raise state.DeadlineExpired(
                    f"selector {selector!r} not ready: {last_reason[0]}")
            reason = await state.tab.evaluate(ready)
            if reason is None:
                state.waiting(None)
                break
            last_reason[0] = reason
            state.waiting(f"selector {selector!r} not ready: {reason}")
            await asyncio.sleep(
                min(0.1, max(0.0, ctx.deadline - time.monotonic())))
        for kind in ("keyDown", "keyUp"):
            await state.tab.send(cdp.input_.dispatch_key_event(
                type_=kind, key="Backspace", code="Backspace",
                windows_virtual_key_code=8, native_virtual_key_code=8))
        # A Backspace/keydown handler may have moved focus; stop without
        # replaying the edit so the element that took focus is not typed into.
        if not await state.tab.evaluate(focused):
            return "focus_lost", 0
        if value:
            await state.tab.send(cdp.input_.insert_text(value))
        result = await state.tab.evaluate(post)
        if not result.get("match"):
            return "mismatch", result.get("len", 0)
        if not submit:
            return "ok", result.get("len", 0)
        # submit (spec §8.3): Enter in the same field, only while it still
        # has focus, then the navigation wait of §5.2.
        if not result.get("focused"):
            return "focus_moved", result.get("len", 0)
        enter = zkeys.resolve_key("Enter")

        async def press():
            await zkeys.dispatch(state.tab, cdp, enter)

        await zb.wait_after_action(state.tab, ctx.deadline, press,
                                   navigation_start_seconds)
        page[0] = (await state.tab.evaluate("location.href"),
                   await state.tab.evaluate("document.title"))
        return "ok", result.get("len", 0)

    page = [None]
    try:
        outcome, length = state.run_call(work, timeout_s=timeout_seconds)
    except Exception as e:
        return _map_error(e)
    if outcome == "focus_lost":
        return ToolError(
            "Focus left the field during the edit; input was not sent.",
            "execution")
    if outcome == "mismatch":
        return ToolError(
            f"The field did not retain the requested text "
            f"({length} characters present).", "execution")
    if outcome == "focus_moved":
        return ToolError(
            "Focus left the field after typing; Enter was not pressed.",
            "execution")
    typed = f"{selector} | {length} characters typed"
    if page[0] is None:
        return ToolSuccess(typed)
    url, title = page[0]
    return ToolSuccess(f"{untrusted_line(url)}\n{typed}\n"
                       f"{state.current_tab_id()} | {url} | {title}")


def browser_press(key=None, selector=None, modifiers=None, commands=None,
                  timeout_seconds=30, navigation_start_seconds=0.3):
    """Send one real key through Chrome (spec §8.3, F8, D38). With a
    selector, the first visible match is focused (never clicked) first;
    without one, the key goes to the element that has focus. The key down
    carries the editing table's commands, or `commands` when given. Then
    the navigation wait of §5.2."""
    try:
        k = zkeys.resolve_key(key)
        mask = zkeys.modifier_mask(modifiers)
        commands = zkeys.check_commands(commands)
        v.check_navigation_start(navigation_start_seconds)
        if selector is not None:
            v.require_str(selector, "selector")
        v.check_timeout(timeout_seconds)
        v.require_browser(state.browser is not None)
    except (v.ValidationError, zkeys.InvalidKey) as e:
        return _err(e)

    focus = None
    if selector is not None:
        # Readiness: the first match with a rendered box; focus() it and
        # report whether it took focus. Returns null while none is visible.
        focus = ("(() => { for (const el of document.querySelectorAll("
                 + json.dumps(selector) + ")) {"
                 " if (el.getClientRects().length > 0) { el.focus();"
                 " return document.activeElement === el ? 'focused'"
                 " : 'not focusable'; } } return null; })()")

    async def work(ctx):
        import asyncio
        from zendriver import cdp
        if focus is not None:
            state.waiting(f"selector {selector!r} not visible")
            while True:
                if ctx.deadline - time.monotonic() <= 0:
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

        async def press():
            await zkeys.dispatch(state.tab, cdp, k, mask, commands)

        await zb.wait_after_action(state.tab, ctx.deadline, press,
                                   navigation_start_seconds)
        return (await state.tab.evaluate("location.href"),
                await state.tab.evaluate("document.title"))

    try:
        url, title = state.run_call(work, timeout_s=timeout_seconds)
    except Exception as e:
        return _map_error(e)
    return ToolSuccess(page_line(url, title))


def browser_eval(script=None, max_chars=20000, timeout_seconds=30,
                 save_to=None, save_in_project=False, overwrite=False,
                 preview_chars=500, settle=False, project_ctx=None):
    try:
        v.require_str(script, "script")
        v.check_timeout(timeout_seconds)
        v.check_max_chars(max_chars)
        settle_options = zsettle.check_settle(settle)
        v.require_browser(state.browser is not None)
        save_path = _save_path(save_to, project_ctx, save_in_project,
                               overwrite, preview_chars)
    except _INVALID as e:
        return _err(e)
    from zendriver.core.connection import ProtocolException

    async def work(ctx):
        from zendriver import cdp
        notices = []
        if settle_options is not None:
            notices = await zsettle.settle(state.tab, cdp, settle_options,
                                           ctx.deadline, timeout_seconds)
        state.waiting("the script did not finish")
        json_text, notice = await zeval.evaluate(state.tab, cdp, script)
        state.waiting(None)
        # The URL read shares the call's deadline (timeout_seconds).
        return (json_text, _settle_note(notices, notice),
                await state.tab.evaluate("location.href"))

    try:
        json_text, notice, url = state.run_call(work,
                                                timeout_s=timeout_seconds)
    except zeval.EvalFailed as e:
        return ToolError(f"eval failed: {e}", "execution")
    except ProtocolException as e:
        detail = e.args[0] if e.args else None
        msg = getattr(detail, "text", None) or str(e)
        exc_obj = getattr(detail, "exception", None)
        if exc_obj is not None and getattr(exc_obj, "description", None):
            msg = exc_obj.description
        return ToolError(f"eval failed: {msg}", "execution")
    except Exception as e:
        return _map_error(e)
    return ToolSuccess(_deliver(format_eval, url, json_text, max_chars,
                                save_path, project_ctx, "browser_eval",
                                note=notice, overwrite=overwrite,
                                preview_chars=preview_chars))


def browser_console(clear=True, capture=None, timeout_seconds=30):
    try:
        v.check_timeout(timeout_seconds)
        v.check_bool(clear, "clear")
        if capture is not None:
            v.check_bool(capture, "capture")
        v.require_browser(state.browser is not None)
    except v.ValidationError as e:
        return _err(e)

    async def work(ctx):
        if capture is not None:
            state.console_auto = False
            if capture != state.console_capture:
                if capture:
                    # No navigation: keep the current page's stored entries and
                    # recover them in this same call (review Finding 3).
                    await zb.enable_capture(state.tab, discard=False)
                    await zb.settle_replay(ctx.deadline)
                else:
                    await zb.disable_capture(state.tab)
                state.console_capture = capture
        entries = list(state.console_buffer)
        if clear:
            state.console_buffer.clear()
        url = await state.tab.evaluate("location.href")
        return entries, url, state.console_capture

    try:
        entries, url, capture_state = state.run_call(
            work, timeout_s=timeout_seconds)
    except Exception as e:
        return _map_error(e)
    lines = [f"[{level}] {text}" for level, text in entries]
    body = ("\n" + "\n".join(lines)) if lines else ""
    if not capture_state:
        body = ("\nConsole capture is off; enable it with "
                "browser_console(capture=true) or browser_open(console=true).")
    return ToolSuccess(untrusted_line(url) + body)


def browser_close(timeout_seconds=30):
    try:
        v.check_timeout(timeout_seconds)
        v.require_browser(state.browser is not None)
    except v.ValidationError as e:
        return _err(e)
    import asyncio

    async def work(ctx):
        b = state.browser
        handle = state.handle
        directory = state.profile_dir
        throwaway = state.profile_kind == "throwaway"
        await asyncio.get_running_loop().run_in_executor(
            None, zb.close_worker, b, handle, directory, throwaway, ctx.deadline)
        return True

    try:
        state.run_call(work, timeout_s=timeout_seconds)
    except Exception as e:
        return _map_error(e)
    return ToolSuccess("browser closed")


WEBMCP_OFF = ("WebMCP is off for this browser; call browser_close, then "
              "browser_open(..., webmcp=true).")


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


def browser_webmcp_list(max_chars=20000, timeout_seconds=30, save_to=None,
                        overwrite=False, preview_chars=500, project_ctx=None):
    try:
        v.check_max_chars(max_chars)
        v.check_timeout(timeout_seconds)
        v.require_browser(state.browser is not None)
        # Read permission: the scratch directory only (U3).
        save_path = _save_path(save_to, project_ctx, overwrite=overwrite,
                               preview_chars=preview_chars)
    except _INVALID as e:
        return _err(e)
    if state.webmcp_setting is False:
        return ToolError(WEBMCP_OFF, "execution")

    async def work(ctx):
        from zendriver import cdp
        if not await zb.webmcp_available(state.tab):
            info = await state.tab.send(cdp.browser.get_version())
            product = info[1]
            ver = product.split("/", 1)[-1] if "/" in product else product
            return ("unavailable", ver)
        await zb.settle_webmcp(ctx.deadline)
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
        url = await state.tab.evaluate("location.href")
        return ("ok", url, tools)

    try:
        res = state.run_call(work, timeout_s=timeout_seconds)
    except Exception as e:
        return _map_error(e)
    if res[0] == "unavailable":
        return ToolError(
            f"WebMCP is not available on this page (Chrome {res[1]}).",
            "execution")
    _, url, tools = res
    if not tools and save_path is None:
        return ToolSuccess(untrusted_line(url)
                           + "\nNo WebMCP tools are registered on this page.")
    return ToolSuccess(_deliver(
        format_eval, url, json.dumps(tools, ensure_ascii=False), max_chars,
        save_path, project_ctx, "browser_webmcp_list", overwrite=overwrite,
        preview_chars=preview_chars))


def _webmcp_error_message(ev):
    exc = ev.exception
    if exc is not None and getattr(exc, "description", None):
        return exc.description.split("\n")[0]
    if ev.error_text:
        return ev.error_text
    return "no error message"


def browser_webmcp_call(name, arguments=None, frame_id=None, max_chars=20000,
                        timeout_seconds=30, save_to=None, save_in_project=False,
                        overwrite=False, preview_chars=500,
                        navigation_start_seconds=0.3, project_ctx=None):
    if arguments is None:
        arguments = {}
    try:
        v.require_str(name, "name")
        if not isinstance(arguments, dict):
            raise v.ValidationError("arguments must be a JSON object")
        if frame_id is not None and not isinstance(frame_id, str):
            raise v.ValidationError("frame_id must be a string")
        v.check_max_chars(max_chars)
        v.check_timeout(timeout_seconds)
        v.check_navigation_start(navigation_start_seconds)
        v.require_browser(state.browser is not None)
        save_path = _save_path(save_to, project_ctx, save_in_project,
                               overwrite, preview_chars)
    except _INVALID as e:
        return _err(e)
    if state.webmcp_setting is False:
        return ToolError(WEBMCP_OFF, "execution")

    async def work(ctx):
        from zendriver import cdp
        if not await zb.webmcp_available(state.tab):
            info = await state.tab.send(cdp.browser.get_version())
            product = info[1]
            ver = product.split("/", 1)[-1] if "/" in product else product
            return ("unavailable", ver)
        await zb.settle_webmcp(ctx.deadline)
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
                return ("notfound", None)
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
                return ("ambiguous", listing)
            else:
                return ("notfound", None)
        zwebmcp.register_parser()

        async def call():
            try:
                resp = await state.tab.send(
                    zwebmcp.invoke_tool(fid, name, arguments))
            except Exception as e:
                if "Tool not found" in str(e):
                    return None
                raise
            invocation_id = resp["invocationId"]
            try:
                return await zb.wait_webmcp_response(
                    invocation_id, ctx.deadline, name)
            except BaseException:
                import asyncio
                try:
                    await asyncio.shield(state.tab.send(
                        zwebmcp.cancel_invocation(invocation_id)))
                except Exception:
                    pass
                raise

        # A tool that navigates the page returns the new page (spec §5.2).
        ev = await zb.wait_after_action(state.tab, ctx.deadline, call,
                                        navigation_start_seconds)
        if ev is None:
            return ("notfound", None)
        url = await state.tab.evaluate("location.href")
        return ("responded", ev, url)

    try:
        res = state.run_call(work, timeout_s=timeout_seconds)
    except Exception as e:
        return _map_error(e)
    if res[0] == "unavailable":
        return ToolError(
            f"WebMCP is not available on this page (Chrome {res[1]}).",
            "execution")
    if res[0] == "notfound":
        return ToolError(
            f"No WebMCP tool named '{name}' on this page; "
            "call browser_webmcp_list.", "execution")
    if res[0] == "ambiguous":
        return ToolError(
            f"Several frames register '{name}'; pass frame_id to choose. "
            f"Frames: {res[1]}.", "execution")
    _, ev, url = res
    if ev.status == "Completed":
        return ToolSuccess(_deliver(
            format_eval, url, json.dumps(ev.output, ensure_ascii=False),
            max_chars, save_path, project_ctx, "browser_webmcp_call",
            overwrite=overwrite, preview_chars=preview_chars))
    if ev.status == "Error":
        return ToolError(
            f"WebMCP tool '{name}' failed: {_webmcp_error_message(ev)}",
            "execution")
    return ToolError(f"WebMCP tool '{name}' was cancelled.", "execution")
