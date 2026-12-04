"""F3 / AC-7: browser_navigate moves the current tab of a running browser."""
import time

import pytest

import browser_tools as bt
import zendriver_tools_state as state
from ayder_cli.core.result import ToolError, ToolSuccess
from zendriver_tools_format import untrusted_line

pytestmark = pytest.mark.browser

NO_BROWSER_NOTICE = ("[No browser was running; started one with "
                     "browser_open's defaults.]")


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


def test_navigate_without_browser_starts_one(fixture_server):
    """Step 1.11b (spec §5, lifted 2026-12-04): with no browser running,
    browser_navigate starts one with browser_open's defaults."""
    url = fixture_server + "/page.html"
    r = bt.browser_navigate(url=url)
    assert isinstance(r, ToolSuccess), r
    assert str(r).split("\n") == [
        untrusted_line(url), NO_BROWSER_NOTICE,
        f"t1 | {url} | Fixture Page"]
    assert state.browser is not None
    assert state.profile_kind == "throwaway"     # browser_open's defaults
    assert state.headless_setting in (None, True)
    # A second call navigates the running browser, with no notice.
    r = bt.browser_navigate(url=url)
    assert NO_BROWSER_NOTICE not in str(r)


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
