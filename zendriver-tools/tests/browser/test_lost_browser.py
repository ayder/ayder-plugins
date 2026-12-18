"""Plan 4.0 (D49): when the Chrome this plugin started stops, the plain
tools say so, its state is cleared as browser_close would clear it, and
browser_open starts a fresh browser without browser_close first."""
import re
import threading
import time

import pytest

import browser_tools as bt
import zendriver_tools_state as state
from ayder_cli.core.result import ToolError, ToolSuccess

pytestmark = pytest.mark.browser

LOST = re.compile(r"Chrome is no longer running \(exit code -?\d+\); its "
                  r"browser state is cleared\. Call browser_open to start a "
                  r"browser\.")


@pytest.fixture
def killed(fixture_server):
    """A browser on page.html whose Chrome was killed; yields its profile
    directory."""
    r = bt.browser_open(url=fixture_server + "/page.html")
    assert isinstance(r, ToolSuccess), r
    directory = state.profile_dir
    assert directory.exists()
    state.handle.kill()
    state.handle.wait(timeout=5)
    return directory


def _lost(r):
    assert isinstance(r, ToolError), r
    assert r.category == "execution"
    assert LOST.fullmatch(str(r)), str(r)


@pytest.mark.parametrize("call", [
    lambda: bt.browser_read(),
    lambda: bt.browser_screenshot(),
    lambda: bt.browser_eval(script="1"),
    lambda: bt.browser_click(selector="h1"),
    lambda: bt.browser_mouse(action="click", selector="h1"),
    lambda: bt.browser_console(),
    lambda: bt.browser_navigate(url="about:blank"),
    lambda: bt.browser_run(script={"steps": [{"eval": "1"}]}),
])
def test_the_next_tool_says_chrome_stopped(killed, call):
    _lost(call())
    # The state is cleared as browser_close clears it.
    assert state.browser is None and state.handle is None
    assert not killed.exists()          # the throwaway profile is deleted
    # The call after that finds no browser, as after browser_close.
    r = bt.browser_read()
    assert isinstance(r, ToolError)
    assert str(r) == "No browser is running. Call browser_open first."


def test_browser_open_starts_fresh(killed, fixture_server):
    r = bt.browser_open(url=fixture_server + "/search.html")
    assert isinstance(r, ToolSuccess), r
    lines = str(r).split("\n")
    assert re.fullmatch(r"\[Chrome was no longer running \(exit code -?\d+\); "
                        r"started a new browser\.\]", lines[1]), lines
    assert lines[2].startswith(f"t1 | {fixture_server}/search.html | ")
    assert not killed.exists()
    assert state.handle.poll() is None
    r = bt.browser_eval(script="location.pathname")
    assert str(r).split("\n")[1] == '"/search.html"'


def test_browser_close_clears_it(killed):
    r = bt.browser_close()
    assert isinstance(r, ToolSuccess), r
    assert re.fullmatch(r"browser closed \(Chrome was no longer running; exit "
                        r"code -?\d+\)", str(r))
    assert state.browser is None and not killed.exists()


def test_chrome_stopping_during_a_call(fixture_server):
    """Killed while a tool waits: the tool says so at once, not at its
    deadline, and browser_open then starts fresh."""
    assert isinstance(bt.browser_open(url=fixture_server + "/page.html"),
                      ToolSuccess)
    threading.Timer(1.0, state.handle.kill).start()
    started = time.monotonic()
    r = bt.browser_eval(script="await new Promise(r => setTimeout(r, 20000))",
                        timeout_seconds=30)
    assert time.monotonic() - started < 5
    _lost(r)
    assert state.browser is None
    assert isinstance(bt.browser_open(url=fixture_server + "/page.html"),
                      ToolSuccess)


def test_a_persistent_profile_is_kept(fixture_server):
    r = bt.browser_open(url=fixture_server + "/page.html", profile="keep")
    assert isinstance(r, ToolSuccess), r
    directory = state.profile_dir
    state.handle.kill()
    state.handle.wait(timeout=5)
    _lost(bt.browser_read())
    assert directory.exists()
    r = bt.browser_open(url=fixture_server + "/page.html", profile="keep")
    assert isinstance(r, ToolSuccess), r
    assert state.profile_dir == directory
