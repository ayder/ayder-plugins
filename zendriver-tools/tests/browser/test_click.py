"""S11: selector click, retry-until-deadline, bounded missing-selector error."""
import time

import pytest

import browser_tools as bt
import zendriver_tools_state as state
from ayder_cli.core.result import ToolError, ToolSuccess
from zendriver_tools_format import untrusted_line

pytestmark = pytest.mark.browser


def test_click_changes_page(fixture_server):
    url = fixture_server + "/page.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    r = bt.browser_click(selector="#btn")
    assert isinstance(r, ToolSuccess)
    assert str(r).split("\n") == [untrusted_line(url),
                                  f"t1 | {url} | Fixture Page"]
    assert "changed-text" in str(bt.browser_read(selector="#out"))


def test_missing_selector_bounded(fixture_server):
    assert isinstance(bt.browser_open(url=fixture_server + "/page.html"),
                      ToolSuccess)
    t0 = time.monotonic()
    r = bt.browser_click(selector="#never", timeout_seconds=2)
    assert isinstance(r, ToolError)
    assert time.monotonic() - t0 < 5


def _js(expr):
    async def work(ctx):
        return await state.tab.evaluate(expr)
    return state.run_call(work, timeout_s=10)


def test_click_link_waits_for_the_new_page(fixture_server):
    """U5 / AC-7c: the click returns the new page's URL and title, after its
    load."""
    assert isinstance(bt.browser_open(url=fixture_server + "/nav.html"),
                      ToolSuccess)
    r = bt.browser_click(selector="#to-second")
    assert isinstance(r, ToolSuccess), r
    assert _js("window.__loaded") is True   # returned after the load
    new = fixture_server + "/nav_second.html"
    assert str(r).split("\n") == [untrusted_line(new),
                                  f"t1 | {new} | Nav Second"]


def test_click_fragment_link_returns_new_url(fixture_server):
    url = fixture_server + "/nav.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    _js("window.__n = 1")
    r = bt.browser_click(selector="#to-part")
    assert isinstance(r, ToolSuccess), r
    assert str(r).split("\n")[1] == f"t1 | {url}#part | Nav Page"
    assert _js("window.__n") == 1      # same document


def test_click_without_navigation_returns_quickly(fixture_server):
    url = fixture_server + "/nav.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    t0 = time.monotonic()
    r = bt.browser_click(selector="#noop")
    elapsed = time.monotonic() - t0
    assert isinstance(r, ToolSuccess), r
    # navigation_start_seconds is 0.3 by default; 0.5 s is the margin (L5).
    assert elapsed < 0.3 + 0.5, elapsed
    assert str(r).split("\n")[1] == f"t1 | {url} | Nav Page"


def test_late_navigation_needs_a_longer_start_window(fixture_server):
    """Step 1.11b: a handler that navigates after 600 ms is not waited for
    with the default 0.3 s, and is followed with
    navigation_start_seconds=1."""
    url = fixture_server + "/nav.html"
    second = fixture_server + "/nav_second.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    r = bt.browser_click(selector="#late")
    assert str(r).split("\n")[1] == f"t1 | {url} | Nav Page"
    assert isinstance(bt.browser_navigate(url=url), ToolSuccess)
    r = bt.browser_click(selector="#late", navigation_start_seconds=1)
    assert str(r).split("\n")[1] == f"t1 | {second} | Nav Second", r
    assert _js("window.__loaded") is True


@pytest.mark.parametrize("bad", [-0.1, "1", True, None])
def test_navigation_start_seconds_validation(fixture_server, bad):
    assert isinstance(bt.browser_open(url=fixture_server + "/nav.html"),
                      ToolSuccess)
    for call in (lambda: bt.browser_click(selector="#noop",
                                          navigation_start_seconds=bad),
                 lambda: bt.browser_press(key="a",
                                          navigation_start_seconds=bad),
                 lambda: bt.browser_type(selector="#x", value="a",
                                         navigation_start_seconds=bad),
                 lambda: bt.browser_webmcp_call(
                     name="x", navigation_start_seconds=bad)):
        r = call()
        assert isinstance(r, ToolError) and r.category == "validation"
        assert "navigation_start_seconds" in str(r)
