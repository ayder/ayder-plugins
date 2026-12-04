"""S8: browser_open — launch, one tab, loader-correlated load wait, reuse."""
import pytest

import browser_tools as bt
import zendriver_tools_state as state
from ayder_cli.core.result import ToolError, ToolSuccess
from zendriver_tools_format import untrusted_line

pytestmark = pytest.mark.browser


def _js(expr):
    async def work(ctx):
        return await state.tab.evaluate(expr)
    return state.run_call(work, timeout_s=10)


def test_open_load_and_output(fixture_server):
    url = fixture_server + "/page.html"
    r = bt.browser_open(url=url)
    assert isinstance(r, ToolSuccess), r
    text = str(r)
    assert text.split("\n")[0] == untrusted_line(url)
    assert "t1" in text and "Fixture Page" in text and "throwaway" in text
    # load completed: the JS-written text is already there
    assert _js("document.getElementById('out').textContent") == "rendered-text"
    assert state.browser is not None and state.handle is not None
    assert state.handle.poll() is None  # child running


def test_reuse_and_mismatch(fixture_server):
    url = fixture_server + "/page.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    first = state.browser
    r = bt.browser_open(url=url, headless=False)
    assert isinstance(r, ToolError) and "browser_close" in str(r)
    r = bt.browser_open(url=url, profile="work")
    assert isinstance(r, ToolError) and "browser_close" in str(r)
    r = bt.browser_open(url="about:blank")
    assert isinstance(r, ToolSuccess)
    assert state.browser is first  # reused, never restarted


def test_desktop_viewport(fixture_server):
    """Wide enough for desktop layouts (>= 992 px breakpoints)."""
    assert isinstance(bt.browser_open(url=fixture_server + "/page.html"),
                      ToolSuccess)
    # Chrome keeps part of the 1080 px window height for itself.
    w, h = _js("[window.innerWidth, window.innerHeight]")
    assert w == 1920 and h > 900, (w, h)


def test_fragment_only_open_is_same_document(fixture_server):
    """H4 / AC-7: a URL that differs only by its fragment succeeds once the
    tab's URL equals it, without waiting for a load that never comes."""
    import time
    url = fixture_server + "/page.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    _js("window.__n = 1")
    t0 = time.monotonic()
    r = bt.browser_open(url=url + "#part", timeout_seconds=10)
    elapsed = time.monotonic() - t0
    assert isinstance(r, ToolSuccess), r
    assert elapsed < 2, elapsed
    assert str(r).split("\n")[1].startswith(f"t1 | {url}#part | Fixture Page")
    assert _js("window.__n") == 1      # not reloaded
