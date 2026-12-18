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
import re
import time
from pathlib import Path
from types import SimpleNamespace

from ayder_cli.core.result import ToolError, ToolSuccess

import zendriver_tools_actions as actions
import zendriver_tools_browser as zb
import zendriver_tools_chrome as chrome
import zendriver_tools_files as zf
import zendriver_tools_keys as zkeys
import zendriver_tools_mouse as mouse
import zendriver_tools_process as process
import zendriver_tools_profiles as profiles
import zendriver_tools_runner as zr
import zendriver_tools_screenshot as shot
import zendriver_tools_settle as zsettle
import zendriver_tools_state as state
import zendriver_tools_validation as v
from zendriver_tools_format import (RUN_HEADER, TABS_HEADER, format_eval,
                                    format_read, format_saved,
                                    untrusted_line)


def page_line(url, title):
    """The untrusted-content line, then `<tab id> | <url> | <title>`: the
    output of the action tools (spec §5.2)."""
    return f"{untrusted_line(url)}\n{state.current_tab_id()} | {url} | {title}"

MISSING_DRIVER = (
    "zendriver is not installed in ayder's Python environment. Reinstall the "
    "plugin with its dependencies: ayder plugin install <source> --force --yes")


def _err(exc):
    # A lost browser is found during the checks but is no argument error.
    lost = isinstance(exc, BrowserLost)
    return ToolError(str(exc), "execution" if lost else "validation")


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
             note=None, overwrite=False, preview_chars=500, header=None):
    """The tool's output for a payload: written to save_path when given,
    otherwise fmt (format_eval or format_read) under max_chars. A payload
    over max_chars is first spilled whole to a new file named in the notice
    (spec §3.2); with no project context it is cut as before. A save_to
    write that fails after the call adds the error and falls back to the
    inline output with its spill, so the result of a call that ran is
    never dropped (spec §3.1, review H1)."""
    extra = {"header": header} if header else {}
    # Text UTF-8 can encode (review N1): page text gets U+FFFD for a lone
    # surrogate, JSON its escape.
    payload = (zf.replace_surrogates if fmt is format_read
               else zf.escape_surrogates)(payload)
    if note is not None:
        note = zf.replace_surrogates(note)
    if save_path is not None:
        try:
            write = zf.write_replace if overwrite else zf.write_new
            chars, nbytes = write(save_path, payload)
        except OSError as e:
            failed = f"[Not saved to {save_path}: {e.strerror or e}.]"
            note = failed if note is None else f"{failed}\n{note}"
        else:
            return format_saved(url, payload, save_path, chars, nbytes,
                                preview_chars, note=note, **extra)
    if len(payload) <= max_chars or project_ctx is None:
        return fmt(url, payload, max_chars, note=note, **extra)
    ext = "txt" if fmt is format_read else "json"
    try:
        spill = zf.write_spill(project_ctx, tool, ext, payload,
                               datetime.datetime.now())
    except (OSError, zf.SaveRefused) as e:
        err = getattr(e, "strerror", None) or str(e)
        return fmt(url, payload, max_chars, note=note, spill_error=err,
                   **extra)
    return fmt(url, payload, max_chars, note=note, spill=spill, **extra)


class BrowserLost(v.ValidationError):
    """The Chrome this plugin started is no longer running (D49)."""

    def __init__(self, code):
        super().__init__(lost_message(code))
        self.code = code


def lost_message(code):
    return (f"Chrome is no longer running (exit code {code}); its browser "
            "state is cleared. Call browser_open to start a browser.")


# How long a lost connection waits for Chrome's exit to show (as the run's
# LOST_BROWSER_WAIT): a killed Chrome drops its connection first.
LOST_WAIT_SECONDS = 1.0


def _forget_lost_browser(exc=None):
    """If the Chrome we started has exited, clear its state as browser_close
    would (a throwaway profile is deleted) and return its exit code; None
    while it runs (D49, plan 4.0). After `exc`, a lost connection, it first
    waits up to LOST_WAIT_SECONDS for the exit to show."""
    code = state.browser_exit_code()
    if code is None and exc is not None and state.browser is not None \
            and actions.lost_connection(exc):
        end = time.monotonic() + LOST_WAIT_SECONDS
        while code is None and time.monotonic() < end:
            time.sleep(0.05)
            code = state.browser_exit_code()
    if code is None:
        return None
    import asyncio

    async def work(ctx):
        b, handle = state.browser, state.handle
        if b is None or state.browser_exit_code() is None:
            return
        await asyncio.get_running_loop().run_in_executor(
            None, zb.close_worker, b, handle, state.profile_dir,
            state.profile_kind == "throwaway", ctx.deadline,
            state.leftovers)

    try:
        state.run_call(work, timeout_s=10, limit=None)
    except Exception:
        pass
    return code


def _require_browser():
    """A running browser, or the reason there is none."""
    code = _forget_lost_browser()
    if code is not None:
        raise BrowserLost(code)
    v.require_browser(state.browser is not None)


def _missing_driver(exc):
    return (isinstance(exc, ModuleNotFoundError)
            and (exc.name or "").split(".")[0] == "zendriver")


def _map_error(exc):
    if isinstance(exc, state.TabClosed):
        return ToolError(str(exc), "execution")
    if isinstance(exc, state.SentThenClosed):
        # The action went through; its tab closing was its result (D50
        # amended). A script's value was lost with the tab: null.
        text = str(exc) + ("\nnull" if exc.kind == "script" else "")
        return ToolSuccess(text)
    if _missing_driver(exc):
        return ToolError(MISSING_DRIVER, "execution")
    if not isinstance(exc, BrowserLost):
        code = _forget_lost_browser(exc)
        if code is not None:
            return ToolError(lost_message(code), "execution")
    if isinstance(exc, (v.ValidationError, zf.SaveRefused,
                        profiles.ProfileError)):
        return ToolError(str(exc), "validation")
    if isinstance(exc, mouse.MouseError):
        return ToolError(str(exc), "execution")
    if isinstance(exc, actions.ActionError):
        return ToolError(str(exc), exc.category)
    if isinstance(exc, state.DeadlineExpired):
        return ToolError(state.deadline_message(exc), "execution")
    if type(exc).__name__ == "ProtocolException":
        # The first line only (review N2).
        return ToolError(f"browser error: {actions._protocol_message(exc)}",
                         "execution")
    if isinstance(exc, (chrome.ChromeError, zb.NavigationError,
                        zsettle.Navigated,
                        zb.StillShuttingDown, zb.ConfigMismatch)):
        return ToolError(str(exc), "execution")
    return ToolError(f"browser error: {exc}", "execution")


async def _navigation_output(ctx, page, *, show_profile=False, note="",
                             later_only=False):
    """Format standalone navigation results while the destination tab is pinned."""
    url, title, kind = page
    ts = state.acting()
    if later_only:
        note += (f"[console_max_entries={state.console_max_entries} applies to tabs "
                 f"opened from now on; this tab keeps its last "
                 f"{ts.console_buffer.maxlen} entries. Open a tab with "
                 f"new_tab=true to use it here.]\n")
    text = f"{untrusted_line(url)}\n{note}{ts.id} | {url} | {title}"
    if show_profile:
        text += f" | {kind}"
    if state.webmcp_setting:
        # Drain already delivered events only. No page queries, schemas or
        # waiting for tools that a site might register later.
        await zb.settle_webmcp(ctx.deadline)
        count = len(ts.webmcp_tools)
        if count:
            noun = "tool" if count == 1 else "tools"
            text += (f"\n[{count} WebMCP {noun} available. "
                     "Check browser_webmcp_list() first. "
                     "Prefer WebMCP when it can fulfill the user's request.]")
    return text


def browser_open(url, profile=None, headless=None, console=None, webmcp=None,
                 device=None, new_tab=False, console_max_entries=None,
                 timeout_seconds=30):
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
        v.check_bool(new_tab, "new_tab")
        if console_max_entries is not None:
            v.check_console_max_entries(console_max_entries)
    except v.ValidationError as e:
        return _err(e)
    lost = _forget_lost_browser()
    # console_max_entries on a running browser, for the tab it already
    # has: it applies to tabs opened later only (review L2).
    later_only = (console_max_entries is not None and not new_tab
                  and state.browser is not None)
    opened = {}

    async def work(ctx):
        page = await zb.open_work(
            ctx, url=url, profile=profile, headless=headless, console=console,
            webmcp=webmcp, device=device, new_tab=new_tab,
            console_max_entries=console_max_entries, opened=opened)
        note = ("" if lost is None else f"[Chrome was no longer running (exit "
                f"code {lost}); started a new browser.]\n")
        return await _navigation_output(ctx, page, show_profile=True, note=note,
                                        later_only=later_only)

    try:
        return ToolSuccess(state.run_call(
            work, timeout_s=timeout_seconds, startup=True,
            cleanup=process.cleanup_launch))
    except Exception as e:
        r = _map_error(e)
        tab = opened.get("id")
        if tab is not None and state.current_tab_id() == tab:
            # The new tab stays, and is current: say so, since the agent
            # would otherwise act on a tab it does not know (review M3).
            return ToolError(f"{r} {tab} was opened and is now the current "
                             "tab.", r.category)
        return r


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
    lost = _forget_lost_browser()
    if lost is not None:
        return ToolError(lost_message(lost), "execution")
    starting = state.browser is None

    async def work(ctx):
        if starting:
            page = await zb.open_work(ctx, url=url, profile=None, headless=None)
            return await _navigation_output(ctx, page, note=STARTED_NOTICE + "\n")
        page = await zb.navigate_work(ctx, url=url)
        return await _navigation_output(ctx, page)

    try:
        return ToolSuccess(state.run_call(
            work, timeout_s=timeout_seconds, startup=starting,
            cleanup=process.cleanup_launch if starting else None))
    except Exception as e:
        return _map_error(e)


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
        _require_browser()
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


def browser_screenshot(selector=None, full_page=False, max_dim=None,
                       save_to=None, overwrite=False, timeout_seconds=30,
                       project_ctx=None):
    try:
        v.check_timeout(timeout_seconds)
        shot.validate(selector, full_page, max_dim, save_to, overwrite)
        _require_browser()
        target = shot.destination(project_ctx, save_to, overwrite)
    except _INVALID as e:
        return _err(e)

    async def work(ctx):
        return await shot.capture(ctx, selector, full_page, max_dim)

    try:
        data, receipt = state.run_call(work, timeout_s=timeout_seconds)
    except Exception as e:
        return _map_error(e)
    try:
        if shot.destination(project_ctx, save_to or str(target), overwrite) != target:
            raise zf.SaveRefused("screenshot destination changed during capture")
        if overwrite:
            zf.write_replace(target, data)
        else:
            zf.write_new_atomic(target, data)
    except zf.SaveRefused as e:
        return _err(e)
    except OSError as e:
        return ToolError(f"could not save screenshot: {e.strerror or e}", "execution")
    receipt["path"] = str(target)
    receipt["hint"] = ("Open the local PNG or, if available and authorized, "
                       "pass its path to analyze_image.")
    header = zf.replace_surrogates(untrusted_line(receipt["url"]))
    return ToolSuccess(header + "\n" + zf.json_text(receipt))


def browser_mouse(action=None, selector=mouse.UNSET, x=mouse.UNSET, y=mouse.UNSET,
                  button=mouse.UNSET, delta_x=mouse.UNSET, delta_y=mouse.UNSET,
                  timeout_seconds=30, navigation_start_seconds=mouse.UNSET):
    fields = dict(selector=selector, x=x, y=y, button=button,
                  delta_x=delta_x, delta_y=delta_y)
    fields = {k: n for k, n in fields.items() if n is not mouse.UNSET}
    try:
        mouse.validate(action, fields)
        v.check_timeout(timeout_seconds)
        if navigation_start_seconds is mouse.UNSET:
            navigation_start_seconds = 0.3
        elif action != "click":
            raise v.ValidationError("navigation_start_seconds is only for click")
        v.check_navigation_start(navigation_start_seconds)
        _require_browser()
    except v.ValidationError as e:
        return _err(e)

    call = None

    async def work(ctx):
        nonlocal call
        call = ctx
        receipt = await actions.mouse_action(ctx.deadline, action, fields,
                                             navigation_start_seconds)
        url, title = await actions._page(ctx.ts.tab)
        return (f"{untrusted_line(url)}\n{receipt['tab']} | {url} | {title}\n"
                f"{mouse.describe(receipt)}")

    try:
        return ToolSuccess(zf.replace_surrogates(state.run_call(work, timeout_s=timeout_seconds)))
    except Exception as e:
        result = _map_error(e)
        if (result.is_error and call and call.mouse_stage
                and call.mouse_stage not in str(result)):
            return ToolError(call.delivery_detail(str(result)), result.category)
        return result


def browser_click(selector=None, timeout_seconds=30,
                  navigation_start_seconds=0.3):
    try:
        v.require_str(selector, "selector")
        v.check_timeout(timeout_seconds)
        v.check_navigation_start(navigation_start_seconds)
        _require_browser()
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
        _require_browser()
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
        _require_browser()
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
        _require_browser()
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
        _require_browser()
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
                state.acting().console_capture = capture
        ts = state.acting()
        entries = list(ts.console_buffer)
        dropped = (ts.console_dropped, ts.console_buffer.maxlen)
        if clear:
            ts.clear_console()
        url = await state.tab.evaluate("location.href")
        return entries, dropped, url, state.console_capture

    try:
        entries, (dropped, kept), url, capture_state = state.run_call(
            work, timeout_s=timeout_seconds)
    except Exception as e:
        return _map_error(e)
    lines = []
    if dropped:
        lines.append(dropped_notice(dropped, kept))
    page = None
    for level, text, at in entries:
        if at != page:     # a marker for each page, in order (spec §8.2)
            lines.append(f"--- {at}")
            page = at
        lines.append(f"[{level}] {text}")
    body = ("\n" + "\n".join(lines)) if lines else ""
    if not capture_state:
        body = ("\nConsole capture is off; enable it with "
                "browser_console(capture=true) or browser_open(console=true).")
    return ToolSuccess(untrusted_line(url) + body)


def dropped_notice(dropped, kept):
    """Spec §8.2 and §2.1: the limit, its value, and how to raise it."""
    which = "entry was" if dropped == 1 else "entries were"
    return (f"[Console: {dropped} older {which} dropped; this tab keeps "
            f"the last {kept} (console_max_entries). Raise "
            f"console_max_entries in browser_open; it applies to tabs opened "
            f"after it is set.]")


def browser_tabs(switch_to=None, timeout_seconds=30):
    """List the open tabs, `<id> | <URL> | <title>`, the current one marked
    with `*`; with switch_to, make that tab current and bring it to the
    front first (spec §8.1)."""
    try:
        v.check_timeout(timeout_seconds)
        if switch_to is not None:
            v.require_str(switch_to, "switch_to")
        _require_browser()
    except v.ValidationError as e:
        return _err(e)

    async def work(ctx):
        pages = await zb.sync_tabs()
        if switch_to is not None:
            ts = state.tabs.get(switch_to)
            if ts is None:
                raise v.ValidationError(
                    f"no open tab has the id {switch_to!r}; the open tabs "
                    f"are {', '.join(state.tabs)}")
            state.make_current(ts)
            await zb.activate(ts)
        rows = []
        for ts in state.tabs.values():
            info = pages.get(ts.tab.target_id)
            mark = "* " if ts.id == state.current_id else ""
            rows.append(f"{mark}{ts.id} | {info.url if info else ''} | "
                        f"{info.title if info else ''}")
        return rows

    try:
        rows = state.run_call(work, timeout_s=timeout_seconds, pin=False)
    except Exception as e:
        return _map_error(e)
    return ToolSuccess(zf.replace_surrogates("\n".join([TABS_HEADER] + rows)))


def browser_close(tab=None, timeout_seconds=30):
    """Stop the browser; with tab, close that tab only (spec §8.1)."""
    try:
        v.check_timeout(timeout_seconds)
        if tab is not None:
            v.require_str(tab, "tab")
        lost = _forget_lost_browser()
        if lost is not None:
            return ToolSuccess(f"browser closed (Chrome was no longer "
                               f"running; exit code {lost})")
        v.require_browser(state.browser is not None)
    except v.ValidationError as e:
        return _err(e)

    async def work(ctx):
        if tab is None:
            await zb.stop_browser(ctx.deadline)
            return "browser closed"
        await zb.sync_tabs()
        ts = state.tabs.get(tab)
        if ts is None:
            raise v.ValidationError(
                f"no open tab has the id {tab!r}; the open tabs are "
                f"{', '.join(state.tabs)}")
        now = await zb.close_tab(ts, ctx.deadline)
        if now is None:
            return (f"tab {tab} closed; it was the last tab, so the browser "
                    "is closed")
        return f"tab {tab} closed; the current tab is {now.id}"

    try:
        text = state.run_call(work, timeout_s=timeout_seconds, pin=False)
    except Exception as e:
        return _map_error(e)
    return ToolSuccess(text)


WEBMCP_OFF = actions.WEBMCP_OFF


def browser_webmcp_list(max_chars=20000, timeout_seconds=30, save_to=None,
                        overwrite=False, preview_chars=500, project_ctx=None):
    try:
        v.check_max_chars(max_chars)
        v.check_timeout(timeout_seconds)
        _require_browser()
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
        _require_browser()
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


# -- browser_run (F2, spec §4.5–4.6) ------------------------------------------

RUN_MARGIN_SECONDS = 5   # run_call's margin past the run's own deadline


def _load_script(script, script_path):
    """The script object from `script` or the file at `script_path` (which
    ayder resolved inside the project). Raises v.ValidationError."""
    if (script is None) == (script_path is None):
        raise v.ValidationError(
            "pass exactly one of script (the steps as a JSON object) and "
            "script_path (a JSON file of the steps)")
    if script_path is not None:
        v.require_str(script_path, "script_path")
        try:
            text = Path(script_path).read_text(encoding="utf-8")
        except OSError as e:
            raise v.ValidationError(
                f"script_path {script_path} could not be read: "
                f"{e.strerror or e}") from None
        where = f"script_path {script_path}"
    elif isinstance(script, str):
        # Some models send the object as JSON text.
        text, where = script, "script"
    else:
        return script
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise v.ValidationError(
            f"{where} is not valid JSON: {e.msg} (line {e.lineno}, column "
            f"{e.colno})") from None


def _screenshot_path(path, project_ctx, in_project, overwrite):
    """resolve_save_path for a screenshot step, its refusals worded for the
    step rather than for save_to (review L4)."""
    try:
        return zf.resolve_save_path(path, project_ctx, in_project, overwrite)
    except zf.SaveRefused as e:
        text = str(e)
        taken = re.match(r"save_to (.+) already exists", text)
        if taken:
            raise zf.SaveRefused(
                f"screenshot {path!r}: {taken.group(1)} already exists. Give "
                "each run of the step its own file with ${…} in the path, "
                "such as \"shots/${n}.png\", or set \"overwrite\": true on "
                "the step.") from None
        raise zf.SaveRefused(
            text.replace("save_to", "the screenshot path", 1)) from None


def _screenshot_saver(project_ctx, in_project):
    def save(path, overwrite, data):
        if path is None:
            return zf.write_spill(project_ctx, "screenshot", "png", data,
                                  datetime.datetime.now())
        target = _screenshot_path(path, project_ctx, in_project, overwrite)
        write = zf.write_replace if overwrite else zf.write_new
        write(target, data)
        return target
    return save


def _literal_screenshots(steps):
    for step in steps:
        if isinstance(step.get("screenshot"), str) \
                and "${" not in step["screenshot"]:
            yield step
        for key in ("steps", "then", "else", "repeat"):
            if isinstance(step.get(key), list):
                yield from _literal_screenshots(step[key])


def _run_notes(runner, started):
    """The lines after the run's header: the start notice, the error count
    (M16) and the output's notices, each once per step with the number of
    iterations it came in."""
    notes = []
    if started:
        notes.append(STARTED_NOTICE)
    if runner.ended_in is not None:
        # The agent's next call acts there (D52, advice-4 B).
        notes.append(f"[The run ended in tab {runner.ended_in}; it started "
                     f"in {runner.start_id}.]")
    if runner.errors:
        n = runner.iterations
        notes.append(f"{len(runner.errors)} of {n} iteration"
                     f"{'' if n == 1 else 's'} failed; see errors.")
    for entry in runner.notices:
        iterations = entry["iterations"]
        if iterations is None:
            notes.append(f"{entry['step']}: {entry['notice']}")
        else:
            count = len(iterations)
            notes.append(f"{entry['step']}: {entry['notice']} (in {count} "
                         f"iteration{'' if count == 1 else 's'})")
    return "\n".join(notes) if notes else None


def _failure_text(error):
    where = error["step"]
    if error.get("name"):
        where += f" ({error['name']})"
    if error.get("iteration") is not None:
        where += f", iteration {error['iteration']}"
    if error.get("url"):
        where += f", on {error['url']}"
    return f"browser_run stopped at {where}: {error['message']}"


def browser_run(script=None, script_path=None, max_chars=20000,
                timeout_seconds=60, save_to=None, save_in_project=False,
                overwrite=False, preview_chars=500, project_ctx=None):
    """Run a JSON step script in one call (F2, spec §4)."""
    try:
        v.check_timeout(timeout_seconds)
        v.check_max_chars(max_chars)
        steps = zr.validate(_load_script(script, script_path))
        lost = _forget_lost_browser()
        if lost is not None:
            raise BrowserLost(lost)
        if state.browser is None:
            first = steps["steps"][0]
            if "goto" not in first:
                raise v.ValidationError(
                    "no browser is running, so the script's first step must "
                    "be a goto, which starts one with browser_open's "
                    "defaults (or call browser_open first)")
            if "${" in first["goto"]:
                raise v.ValidationError(
                    "no browser is running, so the first goto, which starts "
                    "one, needs a literal URL")
        save_path = _save_path(save_to, project_ctx, save_in_project,
                               overwrite, preview_chars)
        # A literal screenshot path is checked before anything runs, as
        # save_to is (spec §3.1).
        for step in _literal_screenshots(steps["steps"]):
            _screenshot_path(step["screenshot"], project_ctx,
                             save_in_project, step.get("overwrite", False))
    except _INVALID as e:
        return _err(e)
    deadline = time.monotonic() + timeout_seconds
    env = SimpleNamespace(
        save_screenshot=_screenshot_saver(project_ctx, save_in_project))
    started = [False]

    async def work(ctx):
        if state.browser is None:
            # Start Chrome with browser_open's defaults; the first goto then
            # navigates as any goto. Once started, a failing step no longer
            # counts as a failed launch: the browser stays for the agent to
            # inspect (spec §4.6, M4).
            await zb.launch(ctx, steps["steps"][0]["goto"])
            ctx.launch_began = False
            started[0] = True
        runner = zr.Runner(steps, deadline, timeout_seconds, env)
        return runner, await runner.run()

    try:
        runner, output = state.run_call(
            work, timeout_s=timeout_seconds + RUN_MARGIN_SECONDS,
            startup=state.browser is None, cleanup=process.cleanup_launch)
    except Exception as e:
        return _map_error(e)
    payload = zf.json_text(output)
    notes = _run_notes(runner, started[0])
    if output["error"] is None:
        return ToolSuccess(_deliver(
            format_eval, None, payload, max_chars, save_path, project_ctx,
            "browser_run", note=notes, overwrite=overwrite,
            preview_chars=preview_chars, header=RUN_HEADER))
    # On failure the partial output is always written to a file: save_to,
    # or a spill file (spec §4.5).
    lines = [RUN_HEADER] + ([notes] if notes else [])
    lines.append(_failure_text(output["error"]))
    try:
        if save_path is not None:
            write = zf.write_replace if overwrite else zf.write_new
            write(save_path, payload)
            where = save_path
        elif project_ctx is not None:
            where = zf.write_spill(project_ctx, "browser_run", "json",
                                   payload, datetime.datetime.now())
        else:
            where = None
    except (OSError, zf.SaveRefused) as e:
        lines.append(f"[The partial output could not be saved: "
                     f"{getattr(e, 'strerror', None) or e}. It follows.]")
        lines.append(payload)
    else:
        if where is None:
            lines.append("[No project context to save the partial output "
                         "in; it follows.]")
            lines.append(payload)
        else:
            lines.append(f"[The partial output (vars collected so far, "
                         f"errors, error) is in {where}.]")
    return ToolError(zf.replace_surrogates("\n".join(lines)), "execution")


def _with_tab_notice(tool):
    """D50: when the current tab closed by itself and another became
    current, the next tool's output starts with a notice saying so."""
    @functools.wraps(tool)
    def wrapper(*args, **kwargs):
        result = tool(*args, **kwargs)
        notice = state.tab_notice
        if notice is None:
            return result
        state.tab_notice = None
        text = f"{notice}\n{result}"
        if isinstance(result, ToolError):
            return ToolError(text, result.category)
        return ToolSuccess(text)
    return wrapper


for _name in [n for n in list(globals()) if n.startswith("browser_")
              and callable(globals()[n])]:
    globals()[_name] = _with_tab_notice(globals()[_name])
