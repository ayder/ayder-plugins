"""F4 / AC-8 (spec §6): settle on browser_read and browser_eval. Every
browser test runs with console capture on and off: the Runtime domain is
enabled only while capture is on (D25)."""
import re
import time

import pytest

import browser_tools as bt
import zendriver_tools_state as state
from ayder_cli.core.context import ProjectContext
from ayder_cli.core.result import ToolError, ToolSuccess
from zendriver_tools_eval import NO_VALUE
from zendriver_tools_format import untrusted_line

# Settle on a page that draws no frame: 1 s for the frame wait once, then
# the quiet waits, which Chrome slows down on a hidden page (advice-5:
# 12.1 s and 13.0 s; 21.5 s and 22.0 s when it waited at every scroll).
TOOK_HIDDEN = 18
EMPTY_SRC = "[...document.images].filter(i => !i.getAttribute('src')).length"


def time_notice(t):
    return (f"[Settle stopped at its time limit (timeout_seconds={t}); "
            "content further down may not have loaded. Raise "
            "timeout_seconds.]")


def scrolls_notice(n):
    scrolls = "1 scroll" if n == 1 else f"{n} scrolls"
    return (f"[Settle stopped after {scrolls} (max_scrolls) before reaching "
            "the bottom of the page. Raise settle.max_scrolls.]")


def unscrollable_notice(what, scroller=None):
    if scroller:
        return (f"[Settle: nothing could be scrolled ({what}). {scroller} "
                f'scrolls: set settle.selector to "{scroller}".]')
    return (f"[Settle: nothing could be scrolled ({what}). If the content "
            "sits in a scrollable panel, set settle.selector to it.]")


def instead_notice(scroller):
    return (f'[Settle: the window does not scroll; "{scroller}" was scrolled '
            f'instead. Set settle.selector to "{scroller}".]')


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


def _no_frames_for_t1(base):
    """The one state found in which a tab draws no frame (advice-5, probe
    S2): t1 is current but not in front, because a tab opened from outside
    is left in front (D51), and t1's focus emulation is switched off. No
    tool produces this state; it is built through CDP below the tools."""
    async def work(ctx):
        from zendriver import cdp
        await state.browser.connection.send(
            cdp.target.create_target(f"{base}/page.html"))
        await state.tabs["t1"].tab.send(
            cdp.emulation.set_focus_emulation_enabled(False))
    state.run_call(work, timeout_s=30, pin=False)


@pytest.mark.browser
def test_a_page_that_draws_no_frame_is_reported_and_waited_for_once(
        open_page, fixture_server):
    """Lazy content that cannot load is reported, not returned silently
    (advice-5: 21 of 24 images were missing with no notice), and a page
    that draws nothing is waited for once, not at every scroll."""
    open_page("settle_lazy.html")
    _no_frames_for_t1(fixture_server)
    assert _eval("document.visibilityState")[0] == ['"hidden"']
    lines, took = _eval(EMPTY_SRC, settle=True, timeout_seconds=120)
    *notices, missing = lines
    assert int(missing) > 0
    assert len(notices) == 1, notices
    assert re.fullmatch(
        r"\[Settle: the page drew no frame within 1 s "
        r"\(max_wait_per_scroll_seconds\) for the starting view and after "
        r"\d+ scrolls; content that loads when scrolled into view may be "
        r"missing\. The tab was hidden, and Chrome draws no frames for a "
        r"hidden tab\.\]",
        notices[0]), notices[0]
    assert took < TOOK_HIDDEN, took


# -- settle as a string, as ayder passes a model's value (phase 5, 5.5) ------

@pytest.mark.browser
@pytest.mark.parametrize("tool", ["read", "eval"])
@pytest.mark.parametrize("given", ["true", " TRUE "])
def test_settle_given_as_the_string_true_settles(open_page, tool, given):
    url = open_page("settle_lazy.html")
    if tool == "read":
        r = bt.browser_read(settle=given)
        assert isinstance(r, ToolSuccess), r
    else:
        r = bt.browser_eval(script="1", settle=given)
        assert _lines(r) == [untrusted_line(url), "1"]
    assert _eval(EMPTY_SRC)[0] == ["0"]     # every lazy image got its src


@pytest.mark.browser
@pytest.mark.parametrize("tool", ["read", "eval"])
def test_settle_given_as_a_json_object_string_is_read(open_page, tool):
    open_page("settle_infinite.html")
    given = '{"max_scrolls": 2, "idle_ms": 100}'
    if tool == "read":
        lines, _ = _read(settle=given)
    else:
        lines, _ = _eval("window.__batches", settle=given)
    assert lines[0] == scrolls_notice(2)


@pytest.mark.browser
def test_settle_given_as_the_string_false_does_not_settle(open_page):
    open_page("settle_lazy.html")
    _eval("window.__scrolled = 0; addEventListener('scroll', "
          "() => window.__scrolled++)")
    assert isinstance(bt.browser_read(settle="false"), ToolSuccess)
    assert _eval("window.__scrolled", settle=" False ")[0] == ["0"]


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


def _wait_for_first_screen(bottom):
    """Wait until the page's own observer has set the src of every image in
    the first screen (above `bottom`, a JavaScript expression). Settle only
    scrolls down from where it starts, so a test that moves the start below
    the first screen must let those images load first."""
    lines, _ = _eval(
        "const first = () => [...document.images].filter((i) => "
        "i.getBoundingClientRect().top < " + bottom + " && "
        "!i.getAttribute('src')).length;"
        "for (let n = 0; n < 100 && first(); n++)"
        " await new Promise((r) => setTimeout(r, 50));"
        "first()")
    assert lines == ["0"]


@pytest.mark.browser
def test_smooth_scrolling_page_is_read_at_its_starting_position(open_page):
    """Review M1: CSS scroll-behavior: smooth does not animate settle's
    scrolls, so the script runs back at the start."""
    open_page("settle_smooth.html")
    _wait_for_first_screen("innerHeight")
    _eval("window.scrollTo({top: 700, behavior: 'instant'})")
    lines, _ = _eval("window.scrollY + ',' + " + EMPTY_SRC, settle=True)
    assert lines == ['"700,0"']


@pytest.mark.browser
def test_smooth_scrolling_panel_is_read_at_its_starting_position(open_page):
    open_page("settle_smooth_panel.html")
    _wait_for_first_screen(
        "document.getElementById('panel').getBoundingClientRect().bottom")
    _eval("document.getElementById('panel').scrollTo("
          "{top: 100, behavior: 'instant'})")
    lines, _ = _eval("document.getElementById('panel').scrollTop + ',' + "
                     + EMPTY_SRC, settle={"selector": "#panel"})
    assert lines == ['"100,0"']


@pytest.mark.browser
def test_short_page_returns_within_a_second(open_page):
    open_page("page.html")
    lines, took = _read(settle=True)
    assert not lines[0].startswith("[Settle")
    assert took < 2, took                       # it does not scroll on


@pytest.mark.browser
def test_hidden_lazy_images_are_not_waited_for(open_page):
    """Review L5: a lazy image inside display:none never starts loading; no
    image notice, and the rendered ones all load."""
    open_page("settle_hidden_image.html")
    lines, _ = _eval("[...document.images].filter(i => !i.complete).length",
                     settle=True)
    assert lines == ["1"]                       # only the hidden one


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
    # The window cannot scroll, so settle scrolls the panel instead (D54).
    lines, _ = _eval(EMPTY_SRC + " + ',' + document.getElementById('panel')"
                     ".scrollTop", settle=True)
    assert lines == [instead_notice("#panel"), '"0,0"']
    open_page("settle_panel.html")
    _wait_for_first_screen(
        "document.getElementById('panel').getBoundingClientRect().bottom")
    _eval("document.getElementById('panel').scrollTop = 100")
    lines, _ = _eval(EMPTY_SRC + " + ',' + document.getElementById('panel')"
                     ".scrollTop + ',' + window.scrollY",
                     settle={"selector": "#panel"})
    assert lines == ['"0,100,0"']


@pytest.mark.browser
def test_an_app_layout_says_to_set_the_selector(open_page):
    """Review L3: the window does not scroll and the content sits in #main.
    Settle scrolls #main instead and names it (D54). With a selector that
    does not scroll, it names #main and scrolls nothing else; with #main,
    the images load."""
    open_page("settle_app.html")
    lines, _ = _read(settle=True)
    assert lines[0] == instead_notice("#main")
    open_page("settle_app.html")
    lines, _ = _eval(EMPTY_SRC, settle={"selector": "body"})
    assert lines[0] == unscrollable_notice("'body' does not scroll", "#main")
    assert int(lines[1]) > 10
    lines, _ = _eval(EMPTY_SRC, settle={"selector": "#main"})
    assert lines == ["0"]


# -- a view that does not move (phase 5, 5.2; advice-4 c and addendum; D54) -

BATCHES = "document.title"      # "batches 3" once every batch has loaded


@pytest.mark.browser
@pytest.mark.parametrize("page", ["settle_batches.html",
                                  "settle_batches_smooth.html"])
def test_an_ordinary_or_smooth_page_still_loads_its_list(open_page, page):
    open_page(page)
    lines, _ = _eval(BATCHES + " + ',' + scrollY", settle=True)
    assert lines == ['"batches 3,0"']


@pytest.mark.browser
@pytest.mark.parametrize("page", ["settle_stub.html", "settle_stub_all.html"])
def test_a_page_that_replaced_its_scroll_functions_still_loads(open_page,
                                                               page):
    """bim's case: the page replaced window.scrollTo (settle_stub_all.html
    also scroll, scrollBy and Element's) and has CSS smooth scrolling.
    Settle runs in an isolated world, where scrollTo is Chrome's own."""
    open_page(page)
    assert _eval("String(window.scrollTo).includes('native code')")[0] == \
        ["false"]
    lines, _ = _eval(BATCHES + " + ',' + scrollY", settle=True)
    assert lines == ['"batches 3,0"']


@pytest.mark.browser
def test_a_snapping_page_settles_with_no_notice(open_page):
    open_page("settle_snap.html")
    lines, took = _eval("scrollY", settle=True)
    assert lines == ["0"]
    assert took < 6, took


@pytest.mark.browser
@pytest.mark.parametrize("page, scroller", [
    ("settle_body_scroller.html", "body"),
    ("settle_app_panel.html", "#app")])
def test_a_window_stuck_from_the_start_settles_the_real_scroller(
        open_page, page, scroller):
    """The window does not move; settle scrolls the body when it scrolls,
    otherwise the largest panel, says so, and puts it back."""
    open_page(page)
    where = ("document.body" if scroller == "body"
             else "document.getElementById('app')")
    lines, _ = _eval(f"{BATCHES} + ',' + {where}.scrollTop", settle=True)
    assert lines == [instead_notice(scroller), '"batches 3,0"']


@pytest.mark.browser
@pytest.mark.parametrize("page", ["settle_scroll_lock.html",
                                  "settle_scroll_back.html"])
def test_a_view_that_never_moves_ends_quickly_with_the_notice(open_page,
                                                              page):
    """A scroll lock (nothing scrolls), and a page that puts every scroll
    back: two stuck rounds end settle, with nothing to name."""
    open_page(page)
    lines, took = _eval(BATCHES, settle=True)
    assert lines == [unscrollable_notice("the window does not scroll"),
                     '"batches 0"']
    assert took < 3, took


@pytest.mark.browser
@pytest.mark.parametrize("page, selector", [
    ("settle_boxes.html", "#wrap"),             # overflow: visible
    ("settle_boxes.html", "#clip"),             # overflow: clip
    ("settle_chat_reverse.html", "#chat")])     # starts at its bottom
def test_a_selector_that_does_not_move_ends_quickly(open_page, page,
                                                    selector):
    open_page(page)
    lines, took = _eval("1", settle={"selector": selector})
    assert lines == [unscrollable_notice(f"{selector!r} does not scroll"),
                     "1"]
    assert took < 3, took


@pytest.mark.browser
def test_a_stuck_selector_names_the_pages_scroller(open_page):
    """Only the element given is scrolled; the page's scroller is named as
    advice."""
    open_page("settle_app_panel.html")
    lines, took = _eval(BATCHES, settle={"selector": "#list"})
    assert lines == [unscrollable_notice("'#list' does not scroll", "#app"),
                     '"batches 0"']
    assert took < 3, took


@pytest.mark.browser
def test_a_scrollable_selector_is_unchanged(open_page):
    open_page("settle_boxes.html")
    lines, _ = _eval("document.getElementById('ok').scrollTop",
                     settle={"selector": "#ok"})
    assert lines == ["0"]


@pytest.mark.browser
def test_a_target_at_its_bottom_is_not_called_unscrollable(open_page):
    """Re-check R1: a chat panel that opens at its bottom, and a tall page
    whose window is at its bottom, can scroll; they get no notice."""
    open_page("settle_chat.html")
    lines, _ = _eval("document.getElementById('chat').scrollTop > 0",
                     settle={"selector": "#chat"})
    assert lines == ["true"]
    _eval("window.scrollTo({top: document.documentElement.scrollHeight, "
          "behavior: 'instant'})")
    lines, _ = _eval("window.scrollY > 0", settle=True)
    assert lines == ["true"]


@pytest.mark.browser
def test_a_small_scrollable_block_is_not_a_panel(open_page):
    """Re-check R3: a short page with a 100 px code block gets no advice to
    set a selector."""
    open_page("settle_code.html")
    lines, _ = _read(settle=True)
    assert lines[0] == "A short page with a small scrollable code block."


@pytest.mark.browser
def test_an_invalid_settle_selector_is_named(open_page):
    """Review L1."""
    open_page("settle_panel.html")
    r = bt.browser_read(settle={"selector": "###"})
    assert isinstance(r, ToolError) and r.category == "validation", r
    assert str(r) == "settle.selector '###' is not a valid CSS selector"


@pytest.mark.browser
@pytest.mark.parametrize("tool, skipped", [
    ("eval", "the script did not run"), ("read", "nothing was read")])
def test_a_page_that_navigates_while_settling(open_page, fixture_server,
                                              tool, skipped):
    """Review M3: a clean error naming the new address."""
    open_page("settle_navigates.html")
    if tool == "eval":
        r = bt.browser_eval(script="location.pathname", settle=True)
    else:
        r = bt.browser_read(settle=True)
    assert isinstance(r, ToolError) and r.category == "execution", r
    assert str(r) == (f"the page navigated while settling (now at "
                      f"{fixture_server}/page.html); {skipped}")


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
    lines, _ = _read(settle=True)
    assert lines[0] == scrolls_notice(30)
    assert "Row 100" in "\n".join(lines[1:])
    assert _eval("window.scrollY")[0] == ["0"]


@pytest.mark.browser
def test_max_scrolls_raises_the_stop(open_page):
    open_page("settle_infinite.html")
    lines, _ = _eval("window.__batches",
                     settle={"max_scrolls": 50, "idle_ms": 100})
    assert lines[0] == scrolls_notice(50)
    assert int(lines[1]) >= 50


@pytest.mark.browser
def test_no_max_scrolls_notice_at_the_bottom(open_page):
    """Review L2: a static page three screens tall is at its bottom after
    two scrolls; max_scrolls 2 gives no notice, and neither does max_scrolls
    0 on a page that does not scroll."""
    open_page("settle_tall.html")
    lines, _ = _read(settle={"max_scrolls": 2})
    assert lines[0] == "A static page three screens tall."
    lines, _ = _read(settle={"max_scrolls": 1})
    assert lines[0] == scrolls_notice(1)
    open_page("page.html")
    lines, _ = _read(settle={"max_scrolls": 0})
    assert not lines[0].startswith("[Settle")


@pytest.mark.browser
def test_time_limit_returns_content_with_the_notice(open_page):
    """A deadline shorter than a full settle: 3 s of it are kept for the
    evaluation, settling stops, scrolls back and says so."""
    open_page("settle_infinite.html")
    _eval("window.scrollTo(0, 300)")
    lines, _ = _eval("window.scrollY", settle=True, timeout_seconds=6)
    assert lines == [time_notice(6), "300"]


@pytest.mark.browser
def test_a_deadline_with_no_time_to_settle(open_page):
    open_page("settle_lazy.html")
    lines, _ = _read(settle=True, timeout_seconds=3)
    assert lines[0] == time_notice(3)
    assert "Item 0" in "\n".join(lines[1:])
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
def test_a_slow_list_loads_with_a_higher_idle_ms(open_page):
    """Review M2: each batch arrives 2 s after its request. With the
    defaults the feed is taken for finished after its first 6 batches.
    idle_ms 2500 alone raises the per-scroll wait to 2.5 s, and the whole
    feed loads (9 batches)."""
    open_page("settle_slow_feed.html")
    lines, _ = _eval("window.__batches", settle=True)
    assert lines[-1] == "6"
    open_page("settle_slow_feed.html")
    lines, _ = _eval("window.__batches", settle={"idle_ms": 2500},
                     timeout_seconds=90)
    assert lines[-1] == "9"


@pytest.mark.browser
def test_the_skills_slow_list_pair_loads_it_with_no_notice(open_page):
    """Re-check R2: max_wait_per_scroll_seconds at least the slowest batch
    plus idle_ms (2 s + 2.5 s): the whole feed, and no still-loading
    notice."""
    open_page("settle_slow_feed.html")
    lines, _ = _eval("window.__batches",
                     settle={"idle_ms": 2500, "max_wait_per_scroll_seconds": 5},
                     timeout_seconds=90)
    assert lines == ["9"]


@pytest.mark.browser
def test_a_page_that_never_goes_quiet(open_page):
    """Each of the two scrolls at the bottom waits max_wait_per_scroll_seconds
    and says so; settling still finishes."""
    open_page("settle_busy.html")
    lines, _ = _read(settle=True)
    assert lines[0] == (
        "[Settle: the page was still loading after 1 s "
        "(max_wait_per_scroll_seconds) at 2 scrolls. Raise "
        "settle.max_wait_per_scroll_seconds.]")
    assert "never stops loading" in lines[1]
    lines, _ = _read(settle={"max_wait_per_scroll_seconds": 0.5})
    assert lines[0] == (
        "[Settle: the page was still loading after 0.5 s "
        "(max_wait_per_scroll_seconds) at 2 scrolls. Raise "
        "settle.max_wait_per_scroll_seconds.]")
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
    lines, _ = _read(settle=True)
    assert lines[0] == images_notice(2)
    assert "never finishes loading" in lines[1]
    lines, _ = _read(settle={"image_wait_seconds": 0})
    assert lines[0] == images_notice(0)
    lines, took = _read(settle={"image_wait_seconds": 3.5})
    assert lines[0] == images_notice(3.5)
    assert took >= 3.5, took


# -- refusals (before any browser work; no browser needed) -------------------

@pytest.mark.parametrize("value, message", [
    ("yes", "settle must be true, false or an object with any of: "
            "max_scrolls, idle_ms, max_wait_per_scroll_seconds, "
            "image_wait_seconds, selector; got the string \"yes\""),
    ("{max_scrolls: 2}", "settle must be true, false or an object with any "
                         "of: max_scrolls, idle_ms, "
                         "max_wait_per_scroll_seconds, image_wait_seconds, "
                         "selector; got the string \"{max_scrolls: 2}\""),
    ("[]", "settle must be true, false or an object"),
    ([], "settle must be true, false or an object"),
    ('{"scrolls": 5}', "unknown settle option 'scrolls'; settle must be"),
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
