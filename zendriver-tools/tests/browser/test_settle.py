"""F4 / AC-8 (spec §6): the settle routine, run directly (step 2.1). The
tools' settle option is tested in test_settle_tools.py (step 2.2)."""
import time

import pytest

import browser_tools as bt
import zendriver_tools_settle as zs
import zendriver_tools_state as state
from ayder_cli.core.result import ToolSuccess

pytestmark = pytest.mark.browser


@pytest.fixture(params=[True, False], ids=["capture-on", "capture-off"])
def capture(request):
    return request.param


@pytest.fixture
def open_page(fixture_server, capture):
    """Opens a fixture with console capture on and off: the Runtime domain
    is enabled only while capture is on (D25)."""
    def open_(page):
        r = bt.browser_open(url=f"{fixture_server}/{page}", console=capture)
        assert isinstance(r, ToolSuccess), r
        assert state.console_capture is capture
    return open_


def _js(expr):
    async def work(ctx):
        return await state.tab.evaluate(expr)
    return state.run_call(work, timeout_s=10)


def _settle(value=True, timeout=30):
    """Runs the routine within a call of `timeout` seconds; returns its
    notices and the time it took."""
    options = zs.check_settle(value)

    async def work(ctx):
        from zendriver import cdp
        return await zs.settle(state.tab, cdp, options, ctx.deadline, timeout)
    t0 = time.monotonic()
    notices = state.run_call(work, timeout_s=timeout)
    return notices, time.monotonic() - t0


EMPTY_SRC = "[...document.images].filter(i => !i.getAttribute('src')).length"


def test_lazy_images_load(open_page):
    open_page("settle_lazy.html")
    assert _js(EMPTY_SRC) > 10                  # below the fold, not loaded
    notices, _ = _settle(True)
    assert notices == []
    assert _js(EMPTY_SRC) == 0
    assert _js("[...document.images].every(i => i.complete "
               "&& i.naturalWidth === 1)") is True


def test_scroll_position_is_restored(open_page):
    open_page("settle_lazy.html")
    _js("window.scrollTo(0, 700)")
    _settle(True)
    assert _js("window.scrollY") == 700


def test_short_page_returns_within_a_second(open_page):
    open_page("page.html")
    notices, took = _settle(True)
    assert notices == []
    assert took < 1, took


def test_infinite_scroll_stops_at_max_scrolls(open_page):
    open_page("settle_infinite.html")
    notices, took = _settle(True)
    assert notices == [zs.scrolls_notice(30)]
    assert took < 27, took
    assert _js("window.__batches") >= 30
    assert _js("window.scrollY") == 0


def test_max_scrolls_raises_the_stop(open_page):
    open_page("settle_infinite.html")
    notices, _ = _settle({"max_scrolls": 50, "idle_ms": 100})
    assert notices == [zs.scrolls_notice(50)]
    assert _js("window.__batches") >= 50


def test_time_budget_returns_with_the_notice(open_page):
    """A deadline shorter than a full settle: the routine keeps 3 s of the
    call's deadline for the read that follows, stops, scrolls back and
    reports the time limit."""
    open_page("settle_infinite.html")
    _js("window.scrollTo(0, 300)")
    notices, took = _settle(True, timeout=6)
    assert notices == [zs.time_notice(6)]
    assert 2.5 < took < 4.5, took
    assert _js("window.scrollY") == 300


def test_a_deadline_with_no_time_to_settle(open_page):
    open_page("settle_lazy.html")
    notices, took = _settle(True, timeout=3)
    assert notices == [zs.time_notice(3)]
    assert took < 1, took
    assert _js(EMPTY_SRC) > 10                  # nothing was scrolled


def test_full_resource_buffer_still_waits(open_page):
    """M10: with the resource-timing buffer full, a PerformanceObserver
    still sees each new request, so settle waits for the chain of eight."""
    open_page("settle_buffer.html")
    assert _js("performance.getEntriesByType('resource').length") == 5
    _settle(True)
    assert _js("document.getElementById('chain').textContent") == "8"


def test_idle_ms_sets_the_quiet_wait(open_page):
    open_page("page.html")
    _, took = _settle({"idle_ms": 1000})
    assert took >= 2, took                      # two scrolls at the bottom


def test_max_wait_per_scroll_bounds_a_busy_page(open_page):
    open_page("settle_busy.html")
    _, took = _settle(True)
    assert took >= 2, took                      # never quiet: 1 s per scroll
    _, took = _settle({"max_wait_per_scroll_seconds": 0.2})
    assert took < 1, took


def test_image_wait_seconds_bounds_an_image_that_never_loads(open_page):
    open_page("settle_hang_image.html")
    assert _js("document.images.length") == 1
    _, took = _settle(True)
    assert 2 <= took < 4, took
    _, took = _settle({"image_wait_seconds": 0})
    assert took < 1, took
    _, took = _settle({"image_wait_seconds": 3.5})
    assert 3.5 <= took < 5.5, took


def test_selector_settles_a_scrollable_panel(open_page):
    open_page("settle_panel.html")
    assert _js(EMPTY_SRC) > 10
    _settle(True)                               # the window cannot scroll
    assert _js(EMPTY_SRC) > 10
    _js("document.getElementById('panel').scrollTop = 100")
    notices, _ = _settle({"selector": "#panel"})
    assert notices == []
    assert _js(EMPTY_SRC) == 0
    assert _js("document.getElementById('panel').scrollTop") == 100
    assert _js("window.scrollY") == 0


def test_a_missing_selector_waits_until_the_deadline(open_page):
    open_page("settle_panel.html")
    with pytest.raises(state.DeadlineExpired) as e:
        _settle({"selector": "#nope"}, timeout=2)
    assert "settle selector '#nope' not found" in state.deadline_message(
        e.value)
