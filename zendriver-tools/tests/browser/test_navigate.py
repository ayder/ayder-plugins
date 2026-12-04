"""F3 / AC-7: browser_navigate moves the current tab of a running browser."""
import time

import pytest

import browser_tools as bt
import zendriver_tools_state as state
from ayder_cli.core.result import ToolError, ToolSuccess
from zendriver_tools_format import untrusted_line

pytestmark = pytest.mark.browser

NO_BROWSER = "No browser is running. Call browser_open first."


def _js(expr):
    async def work(ctx):
        return await state.tab.evaluate(expr)
    return state.run_call(work, timeout_s=10)


def test_navigate_moves_the_tab_and_waits_for_load(fixture_server):
    assert isinstance(bt.browser_open(url=fixture_server + "/nav.html"),
                      ToolSuccess)
    first = state.browser
    new = fixture_server + "/nav_second.html"
    r = bt.browser_navigate(url=new)
    assert isinstance(r, ToolSuccess), r
    assert _js("window.__loaded") is True      # the late load was awaited
    assert str(r).split("\n") == [untrusted_line(new),
                                  f"t1 | {new} | Nav Second"]
    assert state.browser is first               # same browser, same tab


def test_navigate_fragment_only(fixture_server):
    url = fixture_server + "/nav.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    _js("window.__n = 1")
    t0 = time.monotonic()
    r = bt.browser_navigate(url=url + "#part", timeout_seconds=10)
    assert isinstance(r, ToolSuccess), r
    assert time.monotonic() - t0 < 2
    assert str(r).split("\n")[1] == f"t1 | {url}#part | Nav Page"
    assert _js("window.__n") == 1


def test_navigate_reclassifies_console_in_auto_mode(fixture_server):
    url = fixture_server + "/page.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    assert state.console_auto is True and state.console_capture is True
    assert isinstance(bt.browser_navigate(url="about:blank"), ToolSuccess)
    assert state.console_capture is False       # remote-like: off
    assert isinstance(bt.browser_navigate(url=url), ToolSuccess)
    assert state.console_capture is True        # loopback again: on
    assert "first-script-marker" in str(bt.browser_console(clear=False))


def test_navigate_without_browser_is_a_validation_error(fixture_server):
    r = bt.browser_navigate(url=fixture_server + "/page.html")
    assert isinstance(r, ToolError)
    assert r.category == "validation"
    assert str(r) == NO_BROWSER
    assert state.browser is None                 # never starts a browser


@pytest.mark.parametrize("bad", ["javascript:alert(1)", "file:///etc/passwd",
                                 "ftp://x", "", None, 5])
def test_navigate_url_validation_matches_open(bad):
    r = bt.browser_navigate(url=bad)
    o = bt.browser_open(url=bad)
    assert isinstance(r, ToolError) and r.category == "validation"
    assert str(r) == str(o)


def test_navigate_timeout_validation():
    r = bt.browser_navigate(url="about:blank", timeout_seconds=0)
    assert isinstance(r, ToolError) and r.category == "validation"
