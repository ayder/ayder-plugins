"""F4 / AC-8 (spec §6): settle on browser_read and browser_eval. Every
browser test runs with console capture on and off: the Runtime domain is
enabled only while capture is on (D25)."""
import time

import pytest

import browser_tools as bt
import zendriver_tools_state as state
from ayder_cli.core.context import ProjectContext
from ayder_cli.core.result import ToolError, ToolSuccess
from zendriver_tools_eval import NO_VALUE
from zendriver_tools_format import untrusted_line

EMPTY_SRC = "[...document.images].filter(i => !i.getAttribute('src')).length"


def time_notice(t):
    return (f"[Settle stopped at its time limit (timeout_seconds={t}); "
            "content further down may not have loaded. Raise "
            "timeout_seconds.]")


def scrolls_notice(n):
    return (f"[Settle stopped after {n} scrolls (max_scrolls) before reaching "
            "the bottom of the page. Raise settle.max_scrolls.]")


@pytest.fixture(params=[True, False], ids=["capture-on", "capture-off"])
def open_page(fixture_server, request):
    def open_(page):
        url = f"{fixture_server}/{page}"
        r = bt.browser_open(url=url, console=request.param)
        assert isinstance(r, ToolSuccess), r
        assert state.console_capture is request.param
        return url
    return open_


@pytest.fixture
def pctx(tmp_path):
    root = tmp_path / "project"
    scratch = tmp_path / "scratch"
    root.mkdir()
    scratch.mkdir()
    return ProjectContext(str(root), scratch_dir=scratch)


def _lines(r):
    assert isinstance(r, ToolSuccess), r
    return str(r).split("\n")


def _eval(script, **kwargs):
    """The output lines after the untrusted-content line, and the time the
    call took."""
    t0 = time.monotonic()
    r = bt.browser_eval(script=script, **kwargs)
    return _lines(r)[1:], time.monotonic() - t0


def _read(**kwargs):
    t0 = time.monotonic()
    r = bt.browser_read(**kwargs)
    return _lines(r)[1:], time.monotonic() - t0


# -- what settling loads -----------------------------------------------------

@pytest.mark.browser
def test_lazy_images_load(open_page):
    url = open_page("settle_lazy.html")
    assert int(_eval(EMPTY_SRC)[0][0]) > 10     # below the fold, not loaded
    r = bt.browser_eval(script=EMPTY_SRC + " + ',' + [...document.images]"
                        ".every(i => i.complete && i.naturalWidth === 1)",
                        settle=True)
    assert _lines(r) == [untrusted_line(url), '"0,true"']


@pytest.mark.browser
def test_settle_right_after_open_loads_the_first_screen_too(open_page):
    """The page's observers see the starting view before settle scrolls
    away from it, so its lazy images load as well."""
    url = open_page("settle_lazy.html")
    r = bt.browser_eval(script=EMPTY_SRC, settle=True)
    assert _lines(r) == [untrusted_line(url), "0"]


@pytest.mark.browser
def test_settle_false_is_today(open_page):
    """The output is unchanged (on a page that does not change by itself),
    and nothing is scrolled."""
    open_page("page.html")
    plain = str(bt.browser_eval(script="document.title"))
    assert str(bt.browser_eval(script="document.title", settle=False)) == \
        plain
    assert str(bt.browser_read()) == str(bt.browser_read(settle=False))
    open_page("settle_lazy.html")
    _eval("window.__scrolled = 0; addEventListener('scroll', "
          "() => window.__scrolled++)")
    bt.browser_read(settle=False)
    assert _eval("window.__scrolled")[0] == ["0"]


@pytest.mark.browser
def test_scroll_position_is_restored(open_page):
    open_page("settle_lazy.html")
    _eval("window.scrollTo(0, 700)")
    assert _eval("window.scrollY", settle=True)[0] == ["700"]


@pytest.mark.browser
def test_short_page_returns_within_a_second(open_page):
    open_page("page.html")
    lines, took = _read(settle=True)
    assert not lines[0].startswith("[Settle")
    assert took < 2, took                       # it does not scroll on


@pytest.mark.browser
def test_full_resource_buffer_still_waits(open_page):
    """M10: the page fills its resource-timing buffer, then a chain of eight
    requests runs when its element scrolls into view. Settle waits for all
    of them."""
    open_page("settle_buffer.html")
    assert _eval("performance.getEntriesByType('resource').length")[0] == \
        ["5"]
    lines, _ = _eval("document.getElementById('chain').textContent",
                     settle=True)
    assert lines[-1] == '"8"'


@pytest.mark.browser
def test_selector_settles_a_scrollable_panel(open_page):
    open_page("settle_panel.html")
    lines, _ = _eval(EMPTY_SRC, settle=True)     # the window cannot scroll
    assert int(lines[0]) > 10
    _eval("document.getElementById('panel').scrollTop = 100")
    lines, _ = _eval(EMPTY_SRC + " + ',' + document.getElementById('panel')"
                     ".scrollTop + ',' + window.scrollY",
                     settle={"selector": "#panel"})
    assert lines == ['"0,100,0"']


@pytest.mark.browser
def test_a_missing_settle_selector_is_waited_for_until_the_deadline(
        open_page):
    open_page("settle_panel.html")
    r = bt.browser_read(settle={"selector": "#nope"}, timeout_seconds=2)
    assert isinstance(r, ToolError) and r.category == "execution", r
    assert str(r) == (
        "browser call exceeded its deadline (timeout_seconds=2): settle "
        "selector '#nope' not found. Raise timeout_seconds to wait longer.")


# -- the stop notices ---------------------------------------------------------

@pytest.mark.browser
def test_infinite_scroll_stops_at_30_scrolls(open_page):
    open_page("settle_infinite.html")
    assert "Row 100" not in str(bt.browser_read())
    lines, took = _read(settle=True)
    assert lines[0] == scrolls_notice(30)
    assert "Row 100" in "\n".join(lines[1:])
    assert took < 27, took
    assert _eval("window.scrollY")[0] == ["0"]


@pytest.mark.browser
def test_max_scrolls_raises_the_stop(open_page):
    open_page("settle_infinite.html")
    lines, _ = _eval("window.__batches",
                     settle={"max_scrolls": 50, "idle_ms": 100})
    assert lines[0] == scrolls_notice(50)
    assert int(lines[1]) >= 50


@pytest.mark.browser
def test_time_limit_returns_content_with_the_notice(open_page):
    """A deadline shorter than a full settle: 3 s of it are kept for the
    evaluation, settling stops, scrolls back and says so."""
    open_page("settle_infinite.html")
    _eval("window.scrollTo(0, 300)")
    lines, took = _eval("window.scrollY", settle=True, timeout_seconds=6)
    assert lines == [time_notice(6), "300"]
    assert 2.5 < took < 4.5, took


@pytest.mark.browser
def test_a_deadline_with_no_time_to_settle(open_page):
    open_page("settle_lazy.html")
    lines, took = _read(settle=True, timeout_seconds=3)
    assert lines[0] == time_notice(3)
    assert "Item 0" in "\n".join(lines[1:])
    assert took < 1, took
    assert int(_eval(EMPTY_SRC)[0][0]) > 10     # nothing was scrolled


@pytest.mark.browser
def test_settle_notice_comes_before_the_eval_notice(open_page):
    open_page("settle_infinite.html")
    lines, _ = _eval("const x = 1;", settle={"max_scrolls": 1})
    assert lines == [scrolls_notice(1), NO_VALUE, "null"]


@pytest.mark.browser
def test_settle_notice_with_save_to(open_page, pctx):
    open_page("settle_infinite.html")
    lines, _ = _eval("document.title", settle={"max_scrolls": 1},
                     save_to="t.json", project_ctx=pctx)
    assert lines[0] == scrolls_notice(1)
    assert lines[1].startswith("Saved ")
    assert (pctx.scratch_dir / "t.json").read_text() == '"Infinite feed"'


# -- the waits the options set ------------------------------------------------

@pytest.mark.browser
def test_idle_ms_sets_the_quiet_wait(open_page):
    open_page("page.html")
    _, took = _read(settle={"idle_ms": 1000})
    assert took >= 2, took                      # two scrolls at the bottom


@pytest.mark.browser
def test_a_page_that_never_goes_quiet(open_page):
    """Each of the two scrolls at the bottom waits max_wait_per_scroll_seconds
    and says so; settling still finishes."""
    open_page("settle_busy.html")
    lines, took = _read(settle=True)
    assert lines[0] == (
        "[Settle: the page was still loading after 1 s "
        "(max_wait_per_scroll_seconds) at 2 scrolls. Raise "
        "settle.max_wait_per_scroll_seconds.]")
    assert "never stops loading" in lines[1]
    assert took >= 2, took
    lines, took = _read(settle={"max_wait_per_scroll_seconds": 0.2})
    assert lines[0] == (
        "[Settle: the page was still loading after 0.2 s "
        "(max_wait_per_scroll_seconds) at 2 scrolls. Raise "
        "settle.max_wait_per_scroll_seconds.]")
    assert took < 1, took
    assert _eval("window.scrollY")[0] == ["0"]


def images_notice(seconds):
    return (f"[Settle: 1 image had not loaded after {seconds} s "
            "(image_wait_seconds). Raise settle.image_wait_seconds.]")


@pytest.mark.browser
def test_an_image_that_never_loads(open_page):
    """The image's URL never answers. Settle waits image_wait_seconds, says
    so, and still returns the page."""
    open_page("settle_hang_image.html")
    assert _eval("document.images.length")[0] == ["1"]
    lines, took = _read(settle=True)
    assert lines[0] == images_notice(2)
    assert "never finishes loading" in lines[1]
    assert 2 <= took < 4, took
    lines, took = _read(settle={"image_wait_seconds": 0})
    assert lines[0] == images_notice(0)
    assert took < 1, took
    lines, took = _read(settle={"image_wait_seconds": 3.5})
    assert lines[0] == images_notice(3.5)
    assert 3.5 <= took < 5.5, took


# -- refusals (before any browser work; no browser needed) -------------------

@pytest.mark.parametrize("value, message", [
    ("true", "settle must be true, false or an object with any of: "
             "max_scrolls, idle_ms, max_wait_per_scroll_seconds, "
             "image_wait_seconds, selector"),
    ([], "settle must be true, false or an object"),
    ({"scrolls": 5}, "unknown settle option 'scrolls'; settle must be"),
    ({"max_scrolls": 2.5}, "settle.max_scrolls must be an integer of 0 or "
                           "more (default 30, no upper limit)"),
    ({"max_scrolls": -1}, "settle.max_scrolls must be an integer"),
    ({"idle_ms": -1}, "settle.idle_ms must be a number of 0 or more "
                      "(default 300, no upper limit)"),
    ({"max_wait_per_scroll_seconds": float("nan")},
     "settle.max_wait_per_scroll_seconds must be a number"),
    ({"image_wait_seconds": "2"}, "settle.image_wait_seconds must be a "
                                  "number"),
    ({"selector": ""}, "settle.selector must be a non-empty CSS selector"),
])
@pytest.mark.parametrize("tool", ["read", "eval"])
def test_bad_settle_values_are_refused(tool, value, message):
    if tool == "eval":
        r = bt.browser_eval(script="1", settle=value)
    else:
        r = bt.browser_read(settle=value)
    assert isinstance(r, ToolError) and r.category == "validation", r
    assert str(r).startswith(message), str(r)
