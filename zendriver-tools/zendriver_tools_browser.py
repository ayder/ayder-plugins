"""Driver helpers: launch, tab setup, loader-correlated navigation, capture.

Every coroutine here runs on the private loop via state.run_call.

zendriver is imported inside the functions that use it, so ayder can load the
plugin's definitions without it (and without paying its import time at every
start); a missing zendriver surfaces from browser_open as ModuleNotFoundError.
"""
import asyncio
import re
import tempfile
import time
from pathlib import Path

import zendriver_tools_chrome as chrome
import zendriver_tools_console as zconsole
import zendriver_tools_leftovers as zleft
import zendriver_tools_profiles as profiles
import zendriver_tools_state as state
import zendriver_tools_webmcp as zwebmcp


class NavigationError(Exception):
    pass


class StillShuttingDown(Exception):
    pass


class ConfigMismatch(Exception):
    pass


# Event handlers take (event, connection), so zendriver passes the tab the
# event came from, and each finds that tab's state (plan 4.1). Their names
# are what settle_replay and settle_webmcp look for.

async def _on_console(event, connection):
    ts = state.tab_state(connection)
    if ts is None:
        return
    parts = []
    for arg in event.args or []:
        val = getattr(arg, "value", None)
        parts.append(str(val if val is not None else getattr(arg, "description", "")))
    ts.log(str(event.type_), " ".join(parts))


async def _on_exception(event, connection):
    ts = state.tab_state(connection)
    if ts is None:
        return
    d = event.exception_details
    text = d.text or "uncaught exception"
    exc = getattr(d, "exception", None)
    if exc is not None and getattr(exc, "description", None):
        text = f"{text}: {exc.description}"
    ts.log("exception", text)


async def enable_capture(tab, *, discard):
    """Arm console/exception capture. Handlers are attached BEFORE enable so
    the replay is delivered deterministically (review Finding 1). discard=True
    (the browser_open path, which navigates next) drops the page being left;
    discard=False (the browser_console path) keeps the current page's stored
    entries so they are recovered."""
    from zendriver import cdp
    if discard:
        await tab.send(cdp.runtime.discard_console_entries())
    tab.add_handler(cdp.runtime.ConsoleAPICalled, _on_console)
    tab.add_handler(cdp.runtime.ExceptionThrown, _on_exception)
    await tab.send(cdp.runtime.enable())


async def disable_capture(tab):
    """Stop capture and clear the buffer (explicit or automatic off, D-3)."""
    from zendriver import cdp
    tab.remove_handlers(cdp.runtime.ConsoleAPICalled, _on_console)
    tab.remove_handlers(cdp.runtime.ExceptionThrown, _on_exception)
    await tab.send(cdp.runtime.disable())
    ts = state.tab_state(tab)
    if ts is not None:
        ts.clear_console()


async def _on_page_url(ev, connection):
    """Keep the tab's main-frame URL (spec §8.2): a new document, or a
    same-document route change (pushState, a fragment), so a single-page
    app's routes count as pages. An iframe's navigation leaves it, so its
    logs carry the main page's URL."""
    from zendriver import cdp
    ts = state.tab_state(connection)
    if ts is None:
        return
    if isinstance(ev, cdp.page.FrameNavigated):
        if ev.frame.parent_id is None:
            ts.url = ev.frame.url + (ev.frame.url_fragment or "")
    elif str(ev.frame_id) == str(ts.tab.target_id):
        ts.url = ev.url


async def settle_replay(deadline):
    """Drain the capture handler tasks spawned by Runtime.enable's replay so a
    browser_console(capture=true) call returns the recovered entries in that
    same call. zendriver dispatches handlers as tasks (core/connection.py:1103,
    asyncio.create_task); this drains them without running any page JavaScript.
    Bounded by the call deadline."""
    import asyncio
    while True:
        await asyncio.sleep(0)
        pending = [t for t in asyncio.all_tasks()
                   if not t.done()
                   and getattr(t.get_coro(), "__name__", "")
                   in ("_on_console", "_on_exception")]
        if not pending:
            return
        await asyncio.gather(*pending, return_exceptions=True)
        if time.monotonic() >= deadline:
            return


async def setup_tab(tab, capture, discard=True):
    """Lifecycle events always; capture only when requested. Both armed BEFORE
    the first navigation. Page/lifecycle are independent of capture (D-5).

    Focus emulation always (spec §8.3, U7): without it a headless tab, or a
    visible window that is not frontmost, has no page focus, so focus()
    fires no focus or focusin event and a list that opens on focus stays
    closed. It holds across navigations (step 1.1 probe)."""
    from zendriver import cdp
    tab.add_handler(cdp.page.FrameNavigated, _on_page_url)
    tab.add_handler(cdp.page.NavigatedWithinDocument, _on_page_url)
    await tab.send(cdp.page.enable())
    # The page's URL as it stands (phase 4 review M2): a tab the page
    # opened may have navigated before Page.enable, so its frameNavigated
    # has gone by. Read before capture replays the page's entries.
    ts = state.tab_state(tab)
    if ts is not None:
        frame = (await tab.send(cdp.page.get_frame_tree())).frame
        ts.url = frame.url + (frame.url_fragment or "")
    await tab.send(cdp.page.set_lifecycle_events_enabled(True))
    await tab.send(cdp.emulation.set_focus_emulation_enabled(True))
    if capture:
        await enable_capture(tab, discard=discard)


async def navigate_and_wait(tab, url, deadline):
    """Arm the lifecycle observer, navigate, and wait for the destination's
    main-frame load with its loader. Events arriving before the navigate
    response are buffered, then matched (review 3, finding 3).

    A same-document navigation (a URL that differs only by its fragment) has
    no loader and sends no load: Page.navigate returns no loaderId for it
    (step 1.1 probe). It succeeds once the main frame reports
    navigatedWithinDocument, or once the tab's URL equals the requested URL
    (spec §5.1, H4)."""
    from zendriver import cdp
    events = []
    signaled = asyncio.Event()

    async def on_event(ev):
        events.append(ev)
        signaled.set()

    tab.add_handler(cdp.page.LifecycleEvent, on_event)
    tab.add_handler(cdp.page.NavigatedWithinDocument, on_event)
    try:
        state.waiting("page did not load")
        frame_id, loader_id, error_text, _is_download = await tab.send(
            cdp.page.navigate(url))
        if error_text:
            raise NavigationError(f"navigation failed: {error_text}")
        same_document = loader_id is None
        pos = 0
        while True:
            while pos < len(events):
                ev = events[pos]
                pos += 1
                if ev.frame_id != frame_id:
                    continue
                if same_document:
                    if isinstance(ev, cdp.page.NavigatedWithinDocument):
                        return
                elif (isinstance(ev, cdp.page.LifecycleEvent)
                        and ev.name == "load" and ev.loader_id == loader_id):
                    return
            if same_document and await tab.evaluate("location.href") == url:
                return
            signaled.clear()
            if pos < len(events):
                continue  # an event arrived while clearing
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise state.DeadlineExpired("page did not load")
            state.waiting("page did not load")
            try:
                # A same-document navigation also re-checks the URL.
                await asyncio.wait_for(
                    signaled.wait(),
                    min(remaining, 0.1) if same_document else remaining)
            except asyncio.TimeoutError:
                if not same_document or time.monotonic() >= deadline:
                    raise state.DeadlineExpired(
                        "page did not load")
    finally:
        tab.remove_handlers(cdp.page.LifecycleEvent, on_event)
        tab.remove_handlers(cdp.page.NavigatedWithinDocument, on_event)


# How long an action's main frame has to start a navigation (spec §5.2).
NAVIGATION_START_SECONDS = 0.3


async def wait_after_action(tab, deadline, action,
                            start_window=NAVIGATION_START_SECONDS):
    """Run `action` (a coroutine function) with a navigation observer armed
    before it. If the main frame starts a navigation during the action or
    within `start_window` seconds after it (the tools'
    navigation_start_seconds), wait for it, bounded by the deadline: a
    cross-document navigation until the new document's load, a
    same-document one until navigatedWithinDocument, and one that stops
    without a new document (a download, a 204) until frameStoppedLoading.
    Returns the action's result (spec §5.2, U5).

    Every navigation kind sends frameStartedLoading on the main frame within
    a few milliseconds (step 1.1 probe); frameRequestedNavigation and
    frameStartedNavigating are counted too, except a request for another
    tab or a download."""
    from zendriver import cdp
    tree = await tab.send(cdp.page.get_frame_tree())
    main = tree.frame.id_
    events = []
    signaled = asyncio.Event()

    async def on_event(ev):
        events.append(ev)
        signaled.set()

    kinds = (cdp.page.FrameRequestedNavigation, cdp.page.FrameStartedNavigating,
             cdp.page.FrameStartedLoading, cdp.page.FrameStoppedLoading,
             cdp.page.NavigatedWithinDocument, cdp.page.FrameNavigated,
             cdp.page.LifecycleEvent)
    for k in kinds:
        tab.add_handler(k, on_event)
    try:
        result = await action()
        start_by = min(deadline, time.monotonic() + start_window)
        started = False
        new_loader = None
        pos = 0
        while True:
            while pos < len(events):
                ev = events[pos]
                pos += 1
                if isinstance(ev, cdp.page.FrameNavigated):
                    if ev.frame.parent_id is None:
                        started = True
                        new_loader = ev.frame.loader_id
                    continue
                if ev.frame_id != main:
                    continue
                if isinstance(ev, cdp.page.FrameRequestedNavigation):
                    if ev.disposition == \
                            cdp.page.ClientNavigationDisposition.CURRENT_TAB:
                        started = True
                elif isinstance(ev, (cdp.page.FrameStartedNavigating,
                                     cdp.page.FrameStartedLoading)):
                    started = True
                elif isinstance(ev, cdp.page.NavigatedWithinDocument):
                    return result
                elif isinstance(ev, cdp.page.LifecycleEvent):
                    if (ev.name == "load" and new_loader is not None
                            and ev.loader_id == new_loader):
                        return result
                elif isinstance(ev, cdp.page.FrameStoppedLoading):
                    if started and new_loader is None:
                        return result   # ended without a new document
            signaled.clear()
            if pos < len(events):
                continue
            now = time.monotonic()
            if not started and now >= start_by:
                return result           # no navigation started
            limit = deadline if started else start_by
            if now >= deadline:
                raise state.DeadlineExpired(
                    "the page the action opened did not load")
            if started:
                state.waiting("the page the action opened did not load")
            try:
                await asyncio.wait_for(signaled.wait(), limit - now)
            except asyncio.TimeoutError:
                pass
    finally:
        for k in kinds:
            tab.remove_handlers(k, on_event)


async def _on_tools_added(ev, connection):
    ts = state.tab_state(connection)
    if ts is None:
        return
    for t in ev.tools:
        ts.webmcp_tools[(str(t["frameId"]), t["name"])] = t


async def _on_tools_removed(ev, connection):
    ts = state.tab_state(connection)
    if ts is None:
        return
    for t in ev.tools:
        ts.webmcp_tools.pop((str(t.frame_id), t.name), None)


async def _on_tool_responded(ev):
    # Buffer from the moment the handler is attached: a fast tool can answer
    # before the invokeTool response is processed (P-4, AC-W7b).
    state.webmcp_responses[ev.invocation_id] = ev
    if state.webmcp_response_event is not None:
        state.webmcp_response_event.set()


def _clear_webmcp_frame(tools, fid):
    for key in [k for k in tools if k[0] == fid]:
        del tools[key]


async def _on_frame_navigated(ev, connection):
    ts = state.tab_state(connection)
    if ts is None:
        return
    if ev.frame.parent_id is None:
        ts.webmcp_tools.clear()   # main frame navigated: a new document
    else:
        _clear_webmcp_frame(ts.webmcp_tools, str(ev.frame.id_))


async def _on_frame_detached(ev, connection):
    ts = state.tab_state(connection)
    if ts is not None:
        _clear_webmcp_frame(ts.webmcp_tools, str(ev.frame_id))


async def setup_webmcp(tab):
    """Enable WebMCP once, before the first navigation, and attach the live
    registry + response-buffer handlers (spec rev 2 §5.1). Handlers precede
    enable so no event is missed."""
    from zendriver import cdp
    zwebmcp.register_parser()
    state.webmcp_response_event = asyncio.Event()
    tab.add_handler(zwebmcp.ToolsAdded, _on_tools_added)
    tab.add_handler(zwebmcp.ToolsRemoved, _on_tools_removed)
    tab.add_handler(zwebmcp.ToolResponded, _on_tool_responded)
    tab.add_handler(cdp.page.FrameNavigated, _on_frame_navigated)
    tab.add_handler(cdp.page.FrameDetached, _on_frame_detached)
    await tab.send(cdp.web_mcp.enable())


async def settle_webmcp(deadline):
    """Drain pending WebMCP handler tasks so a read sees every event delivered
    so far, deterministically and without a fixed sleep."""
    names = ("_on_tools_added", "_on_tools_removed", "_on_tool_responded",
             "_on_frame_navigated", "_on_frame_detached")
    while True:
        await asyncio.sleep(0)
        pending = [t for t in asyncio.all_tasks()
                   if not t.done()
                   and getattr(t.get_coro(), "__name__", "") in names]
        if not pending:
            return
        await asyncio.gather(*pending, return_exceptions=True)
        if time.monotonic() >= deadline:
            return


async def webmcp_available(tab):
    """Whether the current page has document.modelContext (checked at call
    time, not cached; spec rev 2 §5.3)."""
    return await tab.evaluate("typeof document.modelContext") == "object"


async def wait_webmcp_response(invocation_id, deadline, name):
    """Wait for the toolResponded with this invocationId. Checks the buffer
    first so a fast tool's response is never lost to the race between the
    invokeTool response and the event (P-4, AC-W7b). No fixed sleep."""
    import asyncio
    state.waiting(f"WebMCP tool '{name}' did not answer")
    while True:
        if invocation_id in state.webmcp_responses:
            return state.webmcp_responses.pop(invocation_id)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise state.DeadlineExpired(
                f"WebMCP tool '{name}' did not answer")
        ev = state.webmcp_response_event
        if ev is None:
            raise state.DeadlineExpired(
                f"WebMCP tool '{name}' did not answer")
        ev.clear()
        if invocation_id in state.webmcp_responses:
            continue
        try:
            await asyncio.wait_for(ev.wait(), remaining)
        except asyncio.TimeoutError:
            raise state.DeadlineExpired(
                f"WebMCP tool '{name}' did not answer")


def close_worker(b, handle, directory, throwaway, end, leftovers=None):
    """One executor worker owns the WHOLE normal shutdown: it takes
    cleanup_mutex BEFORE stop(), runs stop() on the loop and awaits it
    (Browser.close), lets Chrome exit by itself for up to CLOSE_WAIT_SECONDS,
    then terminates and kills as before, confirms the reap through the
    recorded handle, deletes only an owned throwaway dir and Chrome's
    singleton folder (D55), resets state. Runs in an executor worker, never on the
    daemon loop thread."""
    import shutil
    import subprocess
    with state.cleanup_mutex:
        try:
            if leftovers is not None and handle is not None \
                    and handle.poll() is None:
                leftovers.read()    # if still unknown, while it runs
        except Exception:
            pass
        try:
            # zendriver's stop() sends Browser.close and then terminates at
            # once, before Chrome can exit by itself and remove its
            # singleton folder; the handle is ours to end (D55).
            b._process = None
            fut = asyncio.run_coroutine_threadsafe(b.stop(), state.loop)
            fut.result(timeout=max(0.0, end - time.monotonic()))
        except Exception:
            pass
        if handle is not None:
            try:
                handle.wait(timeout=max(0.0, min(
                    CLOSE_WAIT_SECONDS, end - time.monotonic())))
            except subprocess.TimeoutExpired:
                pass
            except Exception:
                pass
            try:
                if handle.poll() is None:
                    handle.terminate()
                    try:
                        handle.wait(timeout=5)
                    except Exception:
                        handle.kill()
                        handle.wait(timeout=2)
            except Exception:
                pass
        reaped = handle is None or handle.poll() is not None
        if throwaway and reaped and directory is not None:
            shutil.rmtree(directory, ignore_errors=True)
        if reaped and leftovers is not None:
            leftovers.remove()
        state.clear_browser()


CLOSE_WAIT_SECONDS = zleft.CLOSE_WAIT_SECONDS


def webmcp_flags(webmcp):
    """The single WebMCP feature flag for the launch (D28). True/omitted enables;
    False disables (zendriver merges it into its --disable-features switch)."""
    if webmcp is False:
        return ["--disable-features=WebMCP"]
    return ["--enable-features=WebMCP"]


# How long open_work waits for a started Chrome to answer: tries 0.25 s apart
# covering the time left in the call's deadline, and at least 40 (10 s).
# zendriver's default (2.5 s) is too short for a freshly updated Chrome or a
# Mac under heavy load; a warm Chrome answers in < 1 s. Covering the deadline
# lets timeout_seconds bound the wait, so its message names timeout_seconds
# (spec §2.1).
CONNECTION_TRY_INTERVAL = 0.25
CONNECTION_TRIES = 40

# Desktop window size Chrome starts with. Without it Chrome opened at about
# 756x469, below the 992 px breakpoint where many sites hide their desktop
# controls (search boxes, menus) behind a collapsed mobile layout.
WINDOW_SIZE = (1920, 1080)

# device="mobile" emulates a Pixel 7 in Chrome for Android: its viewport and
# pixel density, touch input, and a matching user agent with client hints. A
# narrow window alone is not enough: sites pick their phone layout from the
# user agent and touch support too, and would serve a collapsed desktop page.
MOBILE_VIEWPORT = (412, 915)
MOBILE_SCALE = 2.625
MOBILE_MODEL = "Pixel 7"


def mobile_user_agent(product):
    """The Android Chrome user agent and client-hint metadata for the running
    Chrome's major version, taken from Browser.getVersion's product string."""
    from zendriver import cdp
    m = re.search(r"Chrome/(\d+)", product or "")
    major = m.group(1) if m else "120"
    ua = ("Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 "
          f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Mobile Safari/537.36")
    brands = [cdp.emulation.UserAgentBrandVersion(brand=b, version=v)
              for b, v in (("Chromium", major), ("Google Chrome", major),
                           ("Not_A Brand", "99"))]
    meta = cdp.emulation.UserAgentMetadata(
        platform="Android", platform_version="14.0.0", architecture="",
        model=MOBILE_MODEL, mobile=True, brands=brands)
    return ua, meta


async def setup_device(tab, device):
    """Arm mobile emulation on the tab before its first navigation; desktop
    needs nothing beyond the launch window size."""
    if device != "mobile":
        return
    from zendriver import cdp
    _protocol, product, _rev, _ua, _js = await tab.send(cdp.browser.get_version())
    ua, meta = mobile_user_agent(product)
    w, h = MOBILE_VIEWPORT
    await tab.send(cdp.emulation.set_device_metrics_override(
        width=w, height=h, device_scale_factor=MOBILE_SCALE, mobile=True,
        screen_width=w, screen_height=h))
    await tab.send(cdp.emulation.set_touch_emulation_enabled(
        enabled=True, max_touch_points=5))
    await tab.send(cdp.emulation.set_user_agent_override(
        user_agent=ua, platform="Linux armv8l", user_agent_metadata=meta))


def connection_tries(seconds_left):
    """Connection attempts for the time left: at least CONNECTION_TRIES."""
    if seconds_left is None:
        return CONNECTION_TRIES
    import math
    return max(CONNECTION_TRIES,
               math.ceil(round(seconds_left / CONNECTION_TRY_INTERVAL, 6)))


# A throwaway profile starts without what a fresh profile leaves in the
# user's temp folders when its Chrome is killed (D55, the user's
# decisions): the component updater (url_fetcher and Unpacker folders),
# the default apps (.com.google.Chrome.XXXXXX CRX files) and the app-bundle
# clone. zendriver merges every --disable-features into its own single
# switch (merge_disable_features_args), as Chrome reads only the last one.
# A named profile keeps Chrome's defaults.
THROWAWAY_FLAGS = ["--disable-component-update", "--disable-default-apps",
                   "--disable-features=MacAppCodeSignClone"]


def make_open_config(exe, directory, headless, webmcp, seconds_left=None,
                     throwaway=False):
    """The zd.Config open_work launches with; extracted so the launch flags are
    unit-testable without Chrome (AC-W13)."""
    import zendriver as zd
    return zd.Config(
        browser="chrome",
        user_data_dir=directory,
        headless=headless,
        browser_executable_path=str(exe),
        browser_args=webmcp_flags(webmcp)
        + ["--window-size=%d,%d" % WINDOW_SIZE]
        + (THROWAWAY_FLAGS if throwaway else []),
        browser_connection_timeout=CONNECTION_TRY_INTERVAL,
        browser_connection_max_tries=connection_tries(seconds_left),
    )


async def _start_watching(b, exe):
    """b.start(), while watching the Chrome child: one that exits before
    it answers fails at once with its exit code and the start of what it
    printed (review M3). The connection attempts cover the whole deadline,
    so without this an exited Chrome would be waited for until then."""
    from zendriver.core import util
    start = asyncio.ensure_future(b.start())
    try:
        while True:
            done, _ = await asyncio.wait({start}, timeout=0.1)
            if done:
                return start.result()
            proc = getattr(b, "_process", None)
            if proc is not None and proc.poll() is not None:
                break
        start.cancel()
        try:
            await start
        except BaseException:
            pass
        try:
            # Since 0.18.1 zendriver drains stderr into a background buffer.
            capture = getattr(b, "_process_stderr", None)
            if capture is not None:
                stderr = (await capture.get_text()).strip()
            else:
                stderr = (await util._read_process_stderr(proc)).strip()
        except Exception:
            stderr = ""
        printed = f": {stderr[:500]}" if stderr else ""
        raise chrome.ChromeError(
            f"Chrome exited during start-up with exit code "
            f"{proc.returncode}{printed} (executable: {exe})")
    finally:
        if not start.done():
            start.cancel()


async def open_work(ctx, url, profile, headless, console=None, webmcp=None,
                    device=None, new_tab=False, console_max_entries=None,
                    opened=None):
    """browser_open: start the browser with these options if none is
    running (its first tab is t1, new_tab or not), then navigate the
    current tab. On a running browser, exactly navigate_work, or with
    new_tab, open a tab and make it current (spec §8.1).
    console_max_entries applies to the tabs opened from here on (§8.2)."""
    if state.browser is not None:
        # Every option is checked before any is stored (review L1).
        _check_options(profile, headless, webmcp, device)
    if console_max_entries is not None:
        state.console_max_entries = console_max_entries
    if state.browser is not None:
        if new_tab:
            return await new_tab_work(ctx, url, profile=profile,
                                      headless=headless, console=console,
                                      webmcp=webmcp, device=device,
                                      opened=opened)
        return await navigate_work(ctx, url, profile=profile,
                                   headless=headless, console=console,
                                   webmcp=webmcp, device=device)
    await _launch(ctx, url, profile, headless, console, webmcp, device)
    return await _navigate_current(ctx, url)


def _check_options(profile, headless, webmcp, device):
    """Start-up options given on a running browser must match it."""
    kind = state.profile_kind
    if profile is not None and kind != f"persistent:{profile}":
        raise ConfigMismatch(
            "a different profile is in use; call browser_close first")
    if headless is not None and headless != state.headless_setting:
        raise ConfigMismatch(
            "a different headless setting is in use; call browser_close first")
    if webmcp is not None and webmcp != state.webmcp_setting:
        raise ConfigMismatch(
            "a different webmcp setting is in use; call browser_close first")
    if device is not None and device != state.device_setting:
        raise ConfigMismatch(
            "a different device setting is in use; call browser_close first")


def _capture_for(url, console):
    """The capture setting a page at url gets. Capture is runtime-mutable,
    never a ConfigMismatch (D25/D26): an explicit value sticks; auto
    reclassifies the requested URL; an omitted value in explicit mode keeps
    the current setting."""
    if console is not None:
        state.console_auto = False
        return console
    if state.console_auto:
        return zconsole.default_capture_for(url)
    return state.console_capture


async def navigate_work(ctx, url, profile=None, headless=None, console=None,
                        webmcp=None, device=None):
    """Navigate the running browser's current tab (browser_navigate, and
    browser_open on a running browser): check that the start-up options
    given match, reclassify console capture, then navigate and wait."""
    _check_options(profile, headless, webmcp, device)
    new_capture = _capture_for(url, console)
    if new_capture != state.console_capture:
        if new_capture:
            await enable_capture(state.tab, discard=True)
        else:
            await disable_capture(state.tab)
    state.acting().console_capture = new_capture
    return await _navigate_current(ctx, url)


async def activate(ts):
    """Bring a tab to the front, so a visible window shows the tab the
    tools act on (spec §8.1, U4). Not for rendering: focus emulation keeps
    every tab the plugin set up rendering (phase 4 review T1)."""
    from zendriver import cdp
    await state.browser.connection.send(
        cdp.target.activate_target(ts.tab.target_id))


async def sync_tabs():
    """Check the tabs against Chrome's targets, so a tab that just opened or
    closed is listed correctly (spec §8.1: listing is up to date). Returns
    the page targets' info by target id."""
    from zendriver import cdp
    infos = await state.browser.connection.send(cdp.target.get_targets())
    pages = {i.target_id: i for i in infos if i.type_ == "page"}
    for ts in list(state.tabs.values()):
        if ts.tab.target_id not in pages:
            await _gone(ts)
    for info in list(pages.values()):
        try:
            await adopt(info)
        except Exception as e:
            # A listing never fails because a tab went away during it
            # (plan 5.10): a target that is gone is skipped, as a tab that
            # closed by itself.
            if not await _target_gone(info.target_id, e):
                raise
            pages.pop(info.target_id, None)
            ts = next((t for t in state.tabs.values()
                       if t.tab.target_id == info.target_id), None)
            if ts is not None:
                await _gone(ts)
    return pages


async def _gone(ts):
    """A listed tab whose target is gone: removed as one that closed by
    itself. If it was current, this listing call shows it and acts on the
    new current tab (D50)."""
    now = state.remove_tab(ts, by_itself=True)
    if now is not None:
        state.tab_notice = _changed_notice(ts.id, now.id)
        state.make_current(now)
        await activate(now)


async def _target_gone(target_id, exc):
    """Whether a target whose adoption failed with exc is gone: its session
    was detached, or Chrome no longer lists it. When Chrome cannot be asked,
    it is not (the caller's error stands)."""
    from zendriver import cdp
    first = exc.args[0] if getattr(exc, "args", None) else None
    if isinstance(first, str) and first.startswith(
            "target session was detached"):
        return True
    try:
        infos = await state.browser.connection.send(cdp.target.get_targets())
    except Exception:
        return False
    return all(i.target_id != target_id for i in infos)


def _changed_notice(closed, now):
    return f"[The current tab {closed} closed; the current tab is now {now}.]"


# Tabs this plugin is creating (new_tab_work): their Target.targetCreated
# is theirs to register, not the page-opened-tab handler's.
_creating = 0
_adopting = {}          # target id -> the task registering that tab
# Targets this plugin closed (close_tab): Chrome can still list one for a
# moment after Target.closeTarget, and it is not a new tab (plan 5.10).
_closed = set()


def _known(target_id):
    return any(ts.tab.target_id == target_id for ts in state.tabs.values())


async def _on_target_created(event):
    """A tab appeared that this plugin did not create: one the page opened
    (target=_blank, window.open), or one the user opened in a visible
    window (spec §8.1, U4)."""
    info = event.target_info
    if info.type_ != "page" or (_creating and not info.opener_id):
        return
    try:
        await adopt(info)
    except Exception:
        pass   # the browser may be stopping; browser_tabs reconciles


async def adopt(info):
    """Register a page target that has no tab yet, once, however many
    callers ask (the handler and browser_tabs's reconcile). A tab is
    registered before its set-up ends (capture, focus emulation, device,
    WebMCP, bringing the current tab back), so a set-up in flight is waited
    for even when the tab is known: a call that lists or switches tabs then
    sees them set up (advice-5, plan 5.9). For a known tab that wait is
    bounded by SETUP_WAIT_SECONDS: a page that shows a dialog as it loads
    never finishes its set-up, and must not block the listing, nor closing
    that tab (phase 5 review M2)."""
    if state.browser is None or info.target_id in _closed:
        return
    task = _adopting.get(info.target_id)
    if task is None:
        if _known(info.target_id):
            return
        task = asyncio.ensure_future(_adopt(info))
        _adopting[info.target_id] = task
        task.add_done_callback(
            lambda _t, tid=info.target_id: _adopted(tid, _t))
    # Until the tab is registered, its registration is waited for in full,
    # as before 5.9; from then on its set-up only within the bound.
    while not task.done() and not _known(info.target_id):
        await asyncio.wait({task}, timeout=0.05)
    if task.done():
        await task      # its result, or its error for sync_tabs (5.10)
    else:
        await _bounded(task)


def _adopted(target_id, task):
    """A set-up ended: forget it, and take its error, which a caller that
    stopped waiting at the bound will not."""
    _adopting.pop(target_id, None)
    if not task.cancelled():
        task.exception()


# How long a call waits for a registered tab's set-up in flight before it
# goes on without it (phase 5 review M2). The slowest set-up measured under
# load took about 0.4 s (advice-5); a page showing a dialog never finishes.
SETUP_WAIT_SECONDS = 3


async def _bounded(task):
    """Wait for a set-up task up to SETUP_WAIT_SECONDS, then go on with it
    still running. An error it ends with within the bound is raised."""
    try:
        await asyncio.wait_for(asyncio.shield(task), SETUP_WAIT_SECONDS)
    except asyncio.TimeoutError:
        pass


async def adoptions():
    """Wait for every tab set-up in flight, for a call that switches to a
    tab it did not list first (browser_run's switch_tab; plan 5.9), each up
    to SETUP_WAIT_SECONDS (phase 5 review M2)."""
    tasks = list(_adopting.values())
    if tasks:
        await asyncio.gather(*(_bounded(t) for t in tasks),
                             return_exceptions=True)


async def _adopt(info):
    """Register the tab under the next id and set it up as soon as it
    appears. Its capture follows the opener's setting (U7), since its URL
    may still be empty; entries it logged before this are replayed, not
    discarded. WebMCP's enable replays its tools, and mobile emulation
    applies from its next navigation. Chrome brings a new tab to the
    front, so after a tab the page opened (one with an opener) the
    current tab is brought back (U4). A tab opened from outside, such as
    one the user opens in a visible window, is left in front (D51)."""
    tab = await state.browser._get_tab(info.target_id)
    if _known(info.target_id):
        return
    opener = next((ts for ts in state.tabs.values()
                   if ts.tab.target_id == info.opener_id), None)
    source = opener or state.current()
    capture = source.console_capture if source is not None else False
    ts = state.add_tab(tab, capture)
    ts.opener = info.opener_id
    await setup_tab(tab, capture, discard=False)
    await setup_device(tab, state.device_setting)
    if state.webmcp_setting:
        await setup_webmcp(tab)
    current = state.current()
    if info.opener_id and current is not None and current is not ts:
        await activate(current)


_stopping = False        # stop_browser is running: its tabs' ends are its own


async def stop_browser(deadline):
    """Stop the browser as browser_close does: one executor worker owns the
    shutdown (close_worker); a throwaway profile is deleted."""
    global _stopping
    _stopping = True
    try:
        await asyncio.get_running_loop().run_in_executor(
            None, close_worker, state.browser, state.handle,
            state.profile_dir, state.profile_kind == "throwaway", deadline,
            state.leftovers)
    finally:
        _stopping = False


# A tab that closed by itself is removed within this long when it was the
# last one, as browser_close would remove it.
SELF_CLOSE_SECONDS = 30


async def _on_target_destroyed(event):
    """A tab closed by itself (a popup's window.close(), the user closing a
    tab in a visible window): removed as browser_close(tab) would remove
    it, including the choice of a new current tab and stopping the browser
    after the last one (spec §8.1, U4). The plugin's own closes have
    removed their tab already."""
    _closed.discard(event.target_id)   # its close is over (plan 5.10)
    if _stopping or state.browser is None:
        return
    ts = next((t for t in state.tabs.values()
               if t.tab.target_id == event.target_id), None)
    if ts is None:
        return
    # A call acting on this tab fails, naming both tabs, instead of going
    # on in another tab (D50).
    call = state.current_call
    if call is None or call.ts is not ts:
        call = None
    try:
        if list(state.tabs) == [ts.id]:
            stop = asyncio.ensure_future(
                stop_browser(time.monotonic() + SELF_CLOSE_SECONDS))
            if call is not None:
                call.stopping = stop
                call.tab_gone(None)
            await stop
            return
        now = state.remove_tab(ts, by_itself=True)
        if call is not None and call.loose and now is not None:
            # A switch_tab step does not hold its tab (D52): the run goes
            # on from the tab that became current; the step says where.
            state.make_current(now)
        elif call is not None:
            call.tab_gone(state.current_id)
        elif now is not None:
            # Between calls: the next tool's output says so (D50).
            state.tab_notice = _changed_notice(ts.id, now.id)
        if now is not None:
            await activate(now)
    except Exception:
        pass   # the browser may be stopping; browser_tabs reconciles


async def close_tab(ts, deadline):
    """Close one tab (spec §8.1). If it is the last tab, the browser is
    closed. Otherwise the tab's target is closed; if it was current, the
    remaining tab with the lowest id becomes current and is brought to the
    front. Returns the new current TabState, or None when the browser
    closed."""
    from zendriver import cdp
    if list(state.tabs) == [ts.id]:
        await stop_browser(deadline)
        return None
    _closed.add(ts.tab.target_id)
    await state.browser.connection.send(
        cdp.target.close_target(ts.tab.target_id))
    now = state.remove_tab(ts)
    if now is not None:
        state.make_current(now)
        await activate(now)
    return state.current()


async def new_tab_work(ctx, url, profile=None, headless=None, console=None,
                       webmcp=None, device=None, opened=None):
    """browser_open(new_tab=true) on a running browser: create a tab on
    about:blank, set it up as t1 was set up (capture, focus, device,
    WebMCP) before its first navigation, make it current and the foreground
    tab, then navigate it. Not browser.get(new_tab=True), whose fixed 10 s
    wait ignores the deadline (M12)."""
    from zendriver import cdp
    _check_options(profile, headless, webmcp, device)
    capture = _capture_for(url, console)
    global _creating
    b = state.browser
    state.waiting("the new tab did not open")
    _creating += 1
    try:
        target_id = await b.connection.send(
            cdp.target.create_target("about:blank"))
        tab = await b._get_tab(target_id)
        ts = state.add_tab(tab, capture)
    finally:
        _creating -= 1
    await setup_tab(tab, capture)
    await setup_device(tab, state.device_setting)
    if state.webmcp_setting:
        await setup_webmcp(tab)
    state.make_current(ts)
    if opened is not None:
        # Named in the error if the page does not load (review M3).
        opened["id"] = ts.id
    await activate(ts)
    return await _navigate_current(ctx, url)


async def launch(ctx, url):
    """Start Chrome with browser_open's defaults, its tab still blank
    (browser_run: the first goto step navigates)."""
    await _launch(ctx, url, None, None, None, None, None)


async def _launch(ctx, url, profile, headless, console, webmcp, device):
    """Start Chrome with the browser_open options and set up its first tab
    before its first navigation."""
    if state.cleanup_pending or state.pending_reap:
        raise StillShuttingDown(
            "the previous browser is still shutting down; try again later")
    import zendriver as zd   # before the Chrome search: a missing driver
    exe = chrome.resolve_executable()  # must not read as a missing Chrome
    if profile is not None:
        directory = profiles.prepare_profile(profile)
        profiles.check_profile_lock(directory)
        kind = f"persistent:{profile}"
        throwaway = False
    else:
        directory = Path(tempfile.mkdtemp(prefix="ayder-zendriver-"))
        kind = "throwaway"
        throwaway = True
    h = True if headless is None else headless
    ctx.profile_dir = directory
    ctx.throwaway = throwaway
    config = make_open_config(exe, directory, h, webmcp,
                              ctx.deadline - time.monotonic(), throwaway)
    state.webmcp_setting = True if webmcp is None else webmcp
    state.device_setting = "desktop" if device is None else device
    b = zd.Browser(config)   # retained BEFORE awaiting start (finding 2)
    ctx.browser = b
    ctx.launch_began = True
    state.waiting("Chrome did not answer")
    await _start_watching(b, exe)
    ctx.handle = b._process
    # Its singleton folder, removed after it exits (D55).
    ctx.leftovers = zleft.Leftovers(directory)
    ctx.leftovers.read()
    state.browser = b
    state.handle = b._process
    state.leftovers = ctx.leftovers
    try:
        state.cdp_url = b.websocket_url
    except Exception:
        state.cdp_url = None
    state.profile_dir = directory
    state.profile_kind = kind
    state.headless_setting = h
    if console is not None:
        capture = console
        state.console_auto = False
    else:
        capture = zconsole.default_capture_for(url)
        state.console_auto = True
    tab = None
    state.waiting("no tab appeared")
    while tab is None:
        tab = b.main_tab
        if tab is None:
            if time.monotonic() >= ctx.deadline:
                raise state.DeadlineExpired("no tab appeared")
            await asyncio.sleep(0.05)
    ts = state.add_tab(tab, capture)
    state.make_current(ts)
    # Tabs the page opens are registered as they appear (spec §8.1).
    from zendriver import cdp
    b.connection.add_handler(cdp.target.TargetCreated, _on_target_created)
    b.connection.add_handler(cdp.target.TargetDestroyed,
                             _on_target_destroyed)
    await setup_tab(tab, capture)
    await setup_device(tab, state.device_setting)
    if state.webmcp_setting:
        await setup_webmcp(tab)


async def _navigate_current(ctx, url):
    await navigate_and_wait(state.tab, url, ctx.deadline)
    final_url = await state.tab.evaluate("location.href")
    title = await state.tab.evaluate("document.title")
    return final_url, title, state.profile_kind
