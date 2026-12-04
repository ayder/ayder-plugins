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

import zendriver_tools_actions as actions
import zendriver_tools_browser as zb
import zendriver_tools_chrome as chrome
import zendriver_tools_files as zf
import zendriver_tools_keys as zkeys
import zendriver_tools_process as process
import zendriver_tools_profiles as profiles
import zendriver_tools_settle as zsettle
import zendriver_tools_state as state
import zendriver_tools_validation as v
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
    if isinstance(exc, actions.ActionError):
        return ToolError(str(exc), exc.category)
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

    async def work(ctx):
        notices = []
        if settle_options is not None:
            notices = await actions.settle(ctx.deadline, settle_options,
                                           timeout_seconds,
                                           skipped="nothing was read")
        text, url = await actions.read(ctx.deadline, selector)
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

    async def work(ctx):
        return await actions.click(ctx.deadline, selector,
                                   navigation_start_seconds)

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

    async def work(ctx):
        return await actions.type_text(ctx.deadline, selector, value, submit,
                                       navigation_start_seconds)

    try:
        length, page = state.run_call(work, timeout_s=timeout_seconds)
    except Exception as e:
        return _map_error(e)
    typed = f"{selector} | {length} characters typed"
    if page is None:
        return ToolSuccess(typed)
    url, title = page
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

    async def work(ctx):
        return await actions.press(ctx.deadline, k, mask, commands, selector,
                                   navigation_start_seconds)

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
        notices = []
        if settle_options is not None:
            notices = await actions.settle(ctx.deadline, settle_options,
                                           timeout_seconds)
        json_text, notice = await actions.evaluate(script)
        # The URL read shares the call's deadline (timeout_seconds).
        return (json_text, _settle_note(notices, notice),
                await state.tab.evaluate("location.href"))

    try:
        json_text, notice, url = state.run_call(work,
                                                timeout_s=timeout_seconds)
    except ProtocolException as e:
        # From the URL read after the script.
        return ToolError(f"eval failed: {actions._protocol_message(e)}",
                         "execution")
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


WEBMCP_OFF = actions.WEBMCP_OFF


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

    async def work(ctx):
        return await actions.webmcp_list(ctx.deadline)

    try:
        url, tools = state.run_call(work, timeout_s=timeout_seconds)
    except Exception as e:
        return _map_error(e)
    if not tools and save_path is None:
        return ToolSuccess(untrusted_line(url)
                           + "\nNo WebMCP tools are registered on this page.")
    return ToolSuccess(_deliver(
        format_eval, url, json.dumps(tools, ensure_ascii=False), max_chars,
        save_path, project_ctx, "browser_webmcp_list", overwrite=overwrite,
        preview_chars=preview_chars))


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

    async def work(ctx):
        return await actions.webmcp_call(ctx.deadline, name, arguments,
                                         frame_id, navigation_start_seconds)

    try:
        url, output = state.run_call(work, timeout_s=timeout_seconds)
    except Exception as e:
        return _map_error(e)
    return ToolSuccess(_deliver(
        format_eval, url, json.dumps(output, ensure_ascii=False),
        max_chars, save_path, project_ctx, "browser_webmcp_call",
        overwrite=overwrite, preview_chars=preview_chars))
