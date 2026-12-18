"""Shared mutable state for zendriver-tools.

ayder re-imports browser_tools for every func_ref, so every handler holds
its own copy of that module; this module is never a func_ref target and is
imported once, so all handlers and registries share it (D11).

The private event loop runs on a daemon thread; every zendriver call runs
on it. One asyncio lock serialises tool calls; one threading mutex
(cleanup_mutex) serialises cleanup sections, whose single owner is its
holder. Cleanup ownership survives a timed-out caller: the lock is
released by the cleanup worker's outcome, never by the unwinding call.
"""
import asyncio
import atexit
import concurrent.futures
import sys
import threading
import time
from collections import deque

import zendriver_tools_leftovers as zleft

browser = None          # the zendriver Browser, once started
# The Chrome's singleton folder to remove after it exits (D55): a
# zendriver_tools_leftovers.Leftovers, or None.
leftovers = None
# Its browser websocket, for a clean close without the event loop (D55).
cdp_url = None
handle = None           # recorded Popen handle of the Chrome child we launched
profile_dir = None      # active profile directory (Path)
profile_kind = None     # "throwaway" | "persistent:<name>"
headless_setting = None
console_auto = True     # capture follows the URL host until an explicit value
webmcp_setting = None   # the webmcp value the browser was started with (D28)
device_setting = None   # "desktop" or "mobile", fixed at browser start
webmcp_responses = {}   # toolResponded buffered by invocationId (race, P-4)
webmcp_response_event = None  # asyncio.Event signaled by the response handler

loop = None
_loop_thread = None
_lock = None            # asyncio.Lock, created on the private loop
cleanup_mutex = threading.Lock()
cleanup_pending = False  # a cleanup worker is submitted, outcome not recorded
pending_reap = False     # a child may still be alive; blocks every new launch
cleanup_worker = None    # test override for the worker run_call is given


class DeadlineExpired(Exception):
    """A call's deadline passed. `detail` says what had not happened yet;
    run_call sets `limit` to (parameter, value), the parameter being None
    for a fixed deadline, so the message can name it (spec §2.1)."""

    def __init__(self, detail="the call did not finish"):
        super().__init__(detail)
        self.detail = detail
        self.limit = None


class NotOpen(Exception):
    """make_current was given a tab that is not open (phase 5 review M1):
    a guard, so the current tab always exists."""


class TabClosed(Exception):
    """The tab a call acts on closed during the call (D50). `now` is the
    current tab's id afterwards, None when it was the last tab and the
    browser stopped."""

    def __init__(self, closed, now):
        self.closed = closed
        self.now = now
        if now is None:
            text = (f"tab {closed} closed during the call; it was the last "
                    "tab, so the browser stopped. Call browser_open to start "
                    "a browser.")
        else:
            text = (f"tab {closed} closed during the call; the current tab "
                    f"is now {now}")
        super().__init__(text)


def sent_text(kind, closed, now):
    """D50 amended (phase 4 re-check N1, final re-check N3): the call's
    action was sent, then its tab closed, as a sign-in or payment popup
    closes on its button. A script's result was lost with the tab."""
    then = f"tab {closed} then closed"
    if kind == "script":
        then += " before it returned, so its result was lost"
    if now is None:
        return (f"the {kind} was sent; {then}; it was the last tab, so the "
                "browser stopped")
    return f"the {kind} was sent; {then}; the current tab is now {now}"


def sent_notice(kind, closed, now):
    text = sent_text(kind, closed, now)
    return f"[{text[0].upper()}{text[1:]}.]"


class SentThenClosed(Exception):
    """The call's action was sent and then its tab closed: the call
    succeeded (D50 amended). `kind` is "click", "key press", "form submit"
    or "script"."""

    def __init__(self, kind, closed, now):
        self.kind = kind
        super().__init__(sent_notice(kind, closed, now))


def action_sent(kind):
    """Record that the running call's action has been sent to its tab
    (D50 amended): a tab that closes after this closed because of it. In
    browser_run the running step is recorded with it."""
    call = current_call
    if call is not None and call.tab_closed is None:
        call.sent = (kind, call.step)


current_call = None     # the CallCtx holding the lock, if any

# Set when the current tab closed by itself between calls and another tab
# became current (D50); the next tool's output starts with it.
tab_notice = None

CONSOLE_MAX_ENTRIES = 500


class TabState:
    """One tab (spec §8.1, plan 4.1): the zendriver tab, its console buffer
    and capture setting, and its live WebMCP registry, keyed
    (frameId, name)."""

    def __init__(self, tab_id, tab, capture=False,
                 max_entries=CONSOLE_MAX_ENTRIES):
        self.id = tab_id
        self.tab = tab
        self.console_buffer = deque(maxlen=max_entries)
        self.console_dropped = 0    # entries the bound dropped, since a clear
        self.console_capture = capture
        self.webmcp_tools = {}
        self.url = ""               # the main frame's URL (spec §8.2)
        self.opener = None          # the target id of the tab that opened it

    def log(self, level, text):
        """Keep an entry with the page that logged it (spec §8.2): the
        main-frame URL current when it arrived. Events on one connection
        are handled in arrival order. The oldest entry goes once the
        buffer is full, and is counted."""
        if len(self.console_buffer) == self.console_buffer.maxlen:
            self.console_dropped += 1
        self.console_buffer.append((level, text, self.url))

    def clear_console(self):
        self.console_buffer.clear()
        self.console_dropped = 0


# The console entries each tab opened from now on keeps (browser_open's
# console_max_entries, spec §8.2, D43); back to the default with a new
# browser.
console_max_entries = CONSOLE_MAX_ENTRIES

tabs = {}               # tab id ("t1", …) -> TabState, in opening order
# Tabs that closed: id -> (the target id of the tab that opened it, or None;
# time.monotonic() of the close). browser_run's switch_tab "newest" tells a
# popup that came and went.
closed = {}
current_id = None       # the id of the tab every tool acts on
_next_tab = 1           # ids are never reused within a browser's lifetime

# Read-only views of the acting tab's state, for code and tests that read
# state.tab and the rest. Writes go through a TabState.
_TAB_VIEWS = {
    "tab": lambda ts: ts.tab,
    "console_buffer": lambda ts: ts.console_buffer,
    "console_capture": lambda ts: ts.console_capture,
    "webmcp_tools": lambda ts: ts.webmcp_tools,
}
_NO_TAB = {"tab": None, "console_capture": False}


def __getattr__(name):
    view = _TAB_VIEWS.get(name)
    if view is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    ts = acting()
    if ts is None:
        if name == "console_buffer":
            return deque(maxlen=CONSOLE_MAX_ENTRIES)
        if name == "webmcp_tools":
            return {}
        return _NO_TAB[name]
    return view(ts)


def current():
    """The current tab's TabState, or None with no browser."""
    return tabs.get(current_id)


def acting():
    """The tab this call acts on (D50): the one that was current when the
    call started, kept even if another tab becomes current meanwhile, so
    nothing is done on a tab the agent did not choose. Outside a call, or
    in a call that started with no tab, the current tab."""
    call = current_call
    if call is not None and call.ts is not None:
        return call.ts
    return current()


def make_current(ts):
    """Make ts the current tab on purpose (a new tab, switch_to, a close):
    the running call acts on it from here on. A tab that is not open is
    refused, so the current tab always exists (phase 5 review M1)."""
    global current_id
    if tabs.get(ts.id) is not ts:
        raise NotOpen(f"tab {ts.id} is not open; the open tabs are "
                      f"{', '.join(tabs) or 'none'}")
    current_id = ts.id
    if current_call is not None and current_call.pins:
        current_call.ts = ts


def add_tab(tab, capture=False):
    """Register a tab under the next id; returns its TabState."""
    global _next_tab
    ts = TabState(f"t{_next_tab}", tab, capture, console_max_entries)
    _next_tab += 1
    tabs[ts.id] = ts
    return ts


def remove_tab(ts, by_itself=False):
    """Forget a closed tab. If it was current, another tab becomes current
    (spec §8.1, D50): for a tab that closed by itself, the tab that opened
    it if that is still open, as Chrome shows it (the user, 2026-12-04);
    otherwise, and always for browser_close(tab), the remaining tab with
    the lowest id. Returns the new current TabState, or None when the
    closed tab was not current or none remain."""
    global current_id
    tabs.pop(ts.id, None)
    closed[ts.id] = (ts.opener, time.monotonic())
    if current_id != ts.id:
        return None
    opener = next((t for t in tabs.values() if ts.opener is not None
                   and t.tab.target_id == ts.opener), None) \
        if by_itself else None
    if opener is not None:
        current_id = opener.id
    else:
        current_id = min(tabs, key=lambda i: int(i[1:])) if tabs else None
    return tabs.get(current_id)


def tab_state(connection):
    """The TabState whose zendriver tab is `connection`, or None."""
    for ts in tabs.values():
        if ts.tab is connection:
            return ts
    return None


def _forget_tabs():
    global current_id, _next_tab, console_max_entries, tab_notice
    tab_notice = None
    tabs.clear()
    closed.clear()
    current_id = None
    _next_tab = 1
    console_max_entries = CONSOLE_MAX_ENTRIES


def waiting(detail):
    """Record what the current call waits for (None once it is done), so
    its deadline message names it whichever timer fires first. Returns
    `detail`."""
    if current_call is not None:
        current_call.waiting = detail
    return detail


def deadline_message(exc):
    """`browser call exceeded its deadline (timeout_seconds=30): <detail>.
    Raise timeout_seconds to wait longer.` (spec §2.1)."""
    name, value = exc.limit or (None, None)
    if name is not None:
        return (f"browser call exceeded its deadline ({name}={value}): "
                f"{exc.detail}. Raise {name} to wait longer.")
    if value is not None:
        return (f"browser call exceeded its fixed deadline of {value} s: "
                f"{exc.detail}.")
    return f"browser call exceeded its deadline: {exc.detail}."


def current_tab_id():
    """The acting tab's id for tool output; output takes the id from here,
    never a literal (L7)."""
    return current_id


def browser_exit_code():
    """The exit code of the Chrome we launched once it has exited; None
    while it runs or when no browser is recorded (D49)."""
    h = handle
    if browser is None or h is None:
        return None
    return h.returncode if h.poll() is not None else None


def clear_browser():
    """Forget the browser and everything its start recorded: the next
    browser_open starts a fresh one. Called once its process is reaped, by
    the normal close and by the clean-up of a launch that failed."""
    global browser, handle, profile_dir, profile_kind, headless_setting
    global console_auto, webmcp_setting, device_setting
    global webmcp_response_event, leftovers, cdp_url
    browser = None
    handle = None
    leftovers = None
    cdp_url = None
    profile_dir = None
    profile_kind = None
    headless_setting = None
    _forget_tabs()
    console_auto = True
    webmcp_setting = None
    device_setting = None
    webmcp_responses.clear()
    webmcp_response_event = None


# How long a lost connection waits for Chrome to report that the call's
# tab closed (D50).
TAB_CLOSE_WAIT = 1.0


class CallCtx:
    """Per-call record. Cleanup reads ONLY this record, so a queued or
    reused-browser call can never clean up an existing browser."""

    def __init__(self, deadline):
        self.deadline = deadline
        self.launch_began = False
        self.browser = None
        self.handle = None
        # Its Chrome's singleton folder (D55), once started.
        self.leftovers = None
        self.profile_dir = None
        self.throwaway = False
        # What the call is waiting for, named in its deadline message.
        self.waiting = None
        # The tab the call acts on (D50), taken when it starts.
        self.ts = None
        self.pins = True
        # The task a closed tab cancels: the call's work, or in browser_run
        # the running step's (None between steps).
        self.target = None
        # (closed id, current id or None) once the call's tab closed.
        self.tab_closed = None
        # The browser's stop, when the call's tab was the last one.
        self.stopping = None
        # (kind, step) once the call's action was sent (D50 amended); step
        # is browser_run's (step, path) running then, else None.
        self.sent = None
        self.mouse_stage = None  # survives cancellation and the synchronous timeout
        self.mouse_pending = False
        self.step = None
        # The running step does not hold its tab (a switch_tab to "opener"
        # or an id, D52): a tab closing then hands the call over to the tab
        # that became current instead of failing it.
        self.loose = False

    def delivery_detail(self, detail):
        if not self.mouse_stage:
            return detail
        return f"{self.mouse_stage}. {detail}. Inspect the page before retrying"

    async def tab_closed_after(self, exc):
        """After the work failed with `exc`: True when the call's tab
        closed. A command pending on a closing tab fails ("target session
        was detached") before Chrome reports the close, so a lost
        connection waits up to TAB_CLOSE_WAIT for the report."""
        if self.tab_closed is not None:
            return True
        actions = sys.modules.get("zendriver_tools_actions")
        if (self.ts is None or actions is None
                or not actions.lost_connection(exc)):
            return False
        end = time.monotonic() + TAB_CLOSE_WAIT
        while self.tab_closed is None and time.monotonic() < end:
            # A Chrome that exited reports no closed tab: stop waiting as
            # soon as its exit shows (phase 4 re-check N2).
            if browser is None or browser_exit_code() is not None:
                return False
            await asyncio.sleep(0.05)
        return self.tab_closed is not None

    def tab_gone(self, now):
        """The call's tab closed: record it and stop the work on it."""
        self.tab_closed = (self.ts.id, now)
        if self.target is not None and not self.target.done():
            self.target.cancel()


def ensure_loop():
    global loop, _loop_thread, _lock
    if loop is not None and _loop_thread is not None and _loop_thread.is_alive():
        return loop
    loop = asyncio.new_event_loop()
    _loop_thread = threading.Thread(
        target=loop.run_forever, daemon=True, name="zendriver-tools-loop")
    _loop_thread.start()

    async def _init():
        global _lock
        _lock = asyncio.Lock()

    asyncio.run_coroutine_threadsafe(_init(), loop).result(5)
    return loop


def run_call(work, *, timeout_s, startup=False, cleanup=None,
             limit="timeout_seconds", pin=True):
    """run_call, with a DeadlineExpired labelled by the parameter that set
    timeout_s (`limit`; None for a fixed deadline)."""
    try:
        return _run_call(work, timeout_s=timeout_s, startup=startup,
                         cleanup=cleanup, pin=pin)
    except DeadlineExpired as exc:
        if exc.limit is None:
            exc.limit = (limit, timeout_s)
        raise


def _run_call(work, *, timeout_s, startup=False, cleanup=None, pin=True):
    """Run one tool's driver work on the private loop under the lock.
    The deadline is absolute from tool entry; the extra 10 s grace applies
    only to a call that actually began a launch. `cleanup(ctx, end)` reaps a
    launch that began and then failed; the caller passes it in (browser_open
    gives zendriver_tools_process.cleanup_launch) because that module imports
    this one, and importing it here at call time fails once ayder's loader has
    taken the plugin folder off sys.path."""
    deadline = time.monotonic() + timeout_s
    if time.monotonic() >= deadline:
        raise DeadlineExpired("the call could not start")
    ctx = CallCtx(deadline)
    # A call that acts on a tab keeps it (D50); browser_tabs and
    # browser_close manage tabs and act on none (pin=False).
    ctx.pins = pin
    lp = ensure_loop()
    fut = asyncio.run_coroutine_threadsafe(
        _guarded(work, ctx, deadline + 10.0, startup, cleanup), lp)
    try:
        return fut.result(timeout=max(0.0, deadline - time.monotonic()))
    except (concurrent.futures.TimeoutError, concurrent.futures.CancelledError):
        if startup and ctx.launch_began:
            try:
                return fut.result(
                    timeout=max(0.0, deadline + 10.0 - time.monotonic()))
            except (concurrent.futures.TimeoutError,
                    concurrent.futures.CancelledError):
                pass
            except Exception as exc:
                raise exc
        # Never cancel fut: the loop-side guards invalidate late work, and
        # state-owned cleanup must finish regardless of this caller.
        detail = ctx.waiting or "the call did not finish"
        raise DeadlineExpired(ctx.delivery_detail(detail))


async def _guarded(work, ctx, cleanup_end, startup, cleanup):
    remaining = ctx.deadline - time.monotonic()
    if remaining <= 0:
        raise DeadlineExpired("the call could not start")
    ctx.waiting = "another browser call was still running"
    try:
        await asyncio.wait_for(_lock.acquire(), remaining)
    except asyncio.TimeoutError:
        raise DeadlineExpired(ctx.waiting)
    ctx.waiting = None
    global current_call
    current_call = ctx
    ctx.ts = current() if ctx.pins else None
    ownership_transferred = False
    try:
        remaining = ctx.deadline - time.monotonic()
        if remaining <= 0:
            raise DeadlineExpired("another browser call was still running")
        try:
            # The work runs as its own task, so a tab that closes under it
            # can stop it (D50).
            task = asyncio.ensure_future(work(ctx))
            ctx.target = task
            try:
                return await asyncio.wait_for(task, remaining)
            except asyncio.CancelledError:
                me = asyncio.current_task()
                if ctx.tab_closed is None or me.cancelling():
                    raise
                await _wait_stop(ctx)
                raise _closed(ctx) from None
            except Exception as exc:
                if not await ctx.tab_closed_after(exc):
                    raise
                await _wait_stop(ctx)
                raise _closed(ctx) from None
        except BaseException:
            if startup and ctx.launch_began:
                global cleanup_pending
                cleanup_pending = True
                worker = cleanup_worker or cleanup
                if worker is None:
                    # No worker available: block replacement conservatively.
                    global pending_reap
                    pending_reap = True
                    cleanup_pending = False
                else:
                    exec_fut = loop.run_in_executor(None, worker, ctx, cleanup_end)
                    exec_fut.add_done_callback(_finish_cleanup)
                    ownership_transferred = True
                    try:
                        await asyncio.shield(exec_fut)
                    except BaseException:
                        pass  # the worker records its own outcome
            raise
    finally:
        if current_call is ctx:
            current_call = None
        if not ownership_transferred:
            _lock.release()


def _closed(ctx):
    """The call's tab closed: a failure, unless the call's own action had
    been sent (D50 amended)."""
    if ctx.sent is not None:
        return SentThenClosed(ctx.sent[0], *ctx.tab_closed)
    return TabClosed(*ctx.tab_closed)


async def _wait_stop(ctx):
    """The call's tab was the last one: wait for the browser to stop, so
    the next call starts a fresh one."""
    if ctx.stopping is not None:
        try:
            await asyncio.wait_for(asyncio.shield(ctx.stopping), 15)
        except Exception:
            pass


def _finish_cleanup(exec_fut):
    """Runs on the loop when the worker has recorded its outcome."""
    global cleanup_pending
    cleanup_pending = False
    _lock.release()


def _exit_handler():
    """Normal interpreter exit: end the recorded Chrome child with a clean
    close (Browser.close over a plain websocket, then terminate; D55),
    delete an owned throwaway dir and Chrome's singleton folder. Uses
    neither stop() nor the event loop (D12).
    Single cleanup owner: if another owner holds cleanup_mutex, take no
    action (executor workers are joined before ordinary atexit handlers,
    so this is unreachable in practice)."""
    import shutil

    h = handle
    if h is None and browser is not None:
        h = getattr(browser, "_process", None)
    if h is None:
        return
    if not cleanup_mutex.acquire(timeout=2):
        return
    lo = leftovers
    try:
        try:
            if lo is not None and h.poll() is None:
                lo.read()       # if not known yet, while it runs
        except Exception:
            pass
        try:
            # A clean close over a plain websocket, then terminate (D55).
            zleft.end_chrome(h, cdp_url)
        except Exception:
            pass
        try:
            if h.poll() is not None and profile_kind == "throwaway" \
                    and profile_dir is not None:
                shutil.rmtree(profile_dir, ignore_errors=True)
        except Exception:
            pass
        try:
            # Chrome's singleton folder (D55).
            if lo is not None and h.poll() is not None:
                lo.remove()
        except Exception:
            pass
    finally:
        cleanup_mutex.release()


atexit.register(_exit_handler)


def reset_for_test():
    """Teardown helper: drain/stop/join/close the loop, then clear state."""
    global loop, _loop_thread, _lock, browser, handle, profile_dir
    global profile_kind, headless_setting, cleanup_pending, pending_reap
    global cleanup_worker, console_auto, webmcp_setting
    global device_setting
    global webmcp_responses, webmcp_response_event
    if loop is not None and _loop_thread is not None:
        async def _drain():
            tasks = [t for t in asyncio.all_tasks()
                     if t is not asyncio.current_task()]
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        try:
            asyncio.run_coroutine_threadsafe(_drain(), loop).result(5)
            loop.call_soon_threadsafe(loop.stop)
            _loop_thread.join(5)
            loop.close()
        except Exception:
            pass
    loop = None
    _loop_thread = None
    _lock = None
    browser = None
    handle = None
    global leftovers, cdp_url
    leftovers = None
    cdp_url = None
    profile_dir = None
    profile_kind = None
    headless_setting = None
    _forget_tabs()
    console_auto = True
    webmcp_setting = None
    device_setting = None
    webmcp_responses = {}
    webmcp_response_event = None
    cleanup_pending = False
    pending_reap = False
    cleanup_worker = None
