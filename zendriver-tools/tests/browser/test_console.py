"""S9: console capture before first navigation; bounded buffer; clear."""
import pytest

import browser_tools as bt
import zendriver_tools_state as state
from ayder_cli.core.result import ToolError, ToolSuccess
from zendriver_tools_format import untrusted_line

pytestmark = pytest.mark.browser


def test_first_script_and_exception(fixture_server):
    url = fixture_server + "/page.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)

    async def boom(ctx):
        return await state.tab.evaluate(
            "setTimeout(() => { throw new Error('boom-marker'); }, 0); 1")
    state.run_call(boom, timeout_s=10)

    async def wait_marker(ctx):
        import asyncio
        for _ in range(100):
            if any("boom-marker" in t for _, t, _ in state.console_buffer):
                return True
            await asyncio.sleep(0.05)
        return False
    assert state.run_call(wait_marker, timeout_s=10)

    r = bt.browser_console(clear=False)
    assert isinstance(r, ToolSuccess)
    text = str(r)
    assert text.split("\n")[0] == untrusted_line(url)
    assert "first-script-marker" in text
    assert "boom-marker" in text
    assert text.index("first-script-marker") < text.index("boom-marker")
    n = len(state.console_buffer)
    r2 = bt.browser_console(clear=False)
    assert str(r2) == text  # unchanged
    r3 = bt.browser_console(clear=True)
    assert "first-script-marker" in str(r3)
    assert len(state.console_buffer) == 0
    r4 = bt.browser_console()
    assert str(r4) == untrusted_line(url)  # empty: header alone


def test_buffer_bounded(fixture_server):
    url = fixture_server + "/page.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)

    async def flood(ctx):
        return await state.tab.evaluate(
            "for (let i = 1; i <= 600; i++) console.log('m' + i); 1")
    state.run_call(flood, timeout_s=10)

    async def settled(ctx):
        import asyncio
        for _ in range(100):
            if len(state.console_buffer) == 500:
                return True
            await asyncio.sleep(0.05)
        return False
    assert state.run_call(settled, timeout_s=10)
    entries = list(state.console_buffer)
    assert len(entries) == 500
    assert entries[0][1] == "m101"  # oldest dropped first
    assert entries[-1][1] == "m600"


# -- entries per page (plan 4.7, spec §8.2, AC-11) -----------------------------

def _console_until(needle, seconds=5):
    """Read without clearing until `needle` has arrived; console events are
    delivered asynchronously."""
    import time
    end = time.monotonic() + seconds
    while True:
        text = str(bt.browser_console(clear=False))
        if needle in text or time.monotonic() >= end:
            return text.split("\n")


def test_logs_from_two_pages_come_under_two_markers(fixture_server):
    a = fixture_server + "/console_marker.html?m=a"
    b = fixture_server + "/console_marker.html?m=b"
    assert isinstance(bt.browser_open(url=a, console=True), ToolSuccess)
    assert _console_until("marker-a")[1:] == [f"--- {a}", "[log] marker-a"]
    assert isinstance(bt.browser_navigate(url=b), ToolSuccess)
    assert _console_until("marker-b") == [
        untrusted_line(b), f"--- {a}", "[log] marker-a",
        f"--- {b}", "[log] marker-b"]


def test_a_route_change_starts_a_new_marker(fixture_server):
    url = fixture_server + "/page.html"
    assert isinstance(bt.browser_open(url=url, console=True), ToolSuccess)
    bt.browser_eval(script="console.log('before'); "
                    "history.pushState({}, '', '/route-two'); "
                    "console.log('after'); 1")
    lines = _console_until("after")
    assert lines[-5:] == [f"--- {url}", "[log] first-script-marker",
                          "[log] before",
                          f"--- {fixture_server}/route-two", "[log] after"]


def test_an_iframe_log_carries_the_main_page_url(fixture_server):
    url = fixture_server + "/console_iframe.html"
    assert isinstance(bt.browser_open(url=url, console=True), ToolSuccess)
    lines = _console_until("marker-inner")
    assert lines[1] == f"--- {url}"
    assert sorted(lines[2:]) == ["[log] main-page-log", "[log] marker-inner"]


def test_console_false_then_capture_true_recovers_under_the_marker(
        fixture_server):
    url = fixture_server + "/console_marker.html?m=late"
    assert isinstance(bt.browser_open(url=url, console=False), ToolSuccess)
    assert str(bt.browser_console()).endswith("browser_open(console=true).")
    r = bt.browser_console(capture=True)
    assert str(r).split("\n") == [untrusted_line(url), f"--- {url}",
                                  "[log] marker-late"]


def test_each_tab_has_its_own_buffer(fixture_server):
    a = fixture_server + "/console_marker.html?m=a"
    b = fixture_server + "/console_marker.html?m=b"
    assert isinstance(bt.browser_open(url=a, console=True), ToolSuccess)
    assert isinstance(bt.browser_open(url=b, new_tab=True), ToolSuccess)
    assert _console_until("marker-b")[1:] == [f"--- {b}", "[log] marker-b"]
    assert isinstance(bt.browser_tabs(switch_to="t1"), ToolSuccess)
    assert _console_until("marker-a")[1:] == [f"--- {a}", "[log] marker-a"]


def _flood(n):
    bt.browser_eval(script=f"for (let i = 1; i <= {n}; i++) "
                    "console.log('m' + i); 1")
    return _console_until(f"m{n}")


def _notice(dropped, kept):
    return (f"[Console: {dropped} older entries were dropped; this tab keeps "
            f"the last {kept} (console_max_entries). Raise "
            f"console_max_entries in browser_open; it applies to tabs opened "
            f"after it is set.]")


def test_console_max_entries_bounds_a_tab_and_says_what_was_dropped(
        fixture_server):
    url = fixture_server + "/page.html"
    assert isinstance(bt.browser_open(url=url, console=True,
                                      console_max_entries=10), ToolSuccess)
    # first-script-marker and m1..m25 are 26 entries; the last 10 stay.
    assert _flood(25) == ([untrusted_line(url), _notice(16, 10), f"--- {url}"]
                          + [f"[log] m{i}" for i in range(16, 26)])
    bt.browser_console(clear=True)
    assert str(bt.browser_console()) == untrusted_line(url)


def test_console_max_entries_applies_to_tabs_opened_after_it(fixture_server):
    url = fixture_server + "/page.html"
    assert isinstance(bt.browser_open(url=url, console=True), ToolSuccess)
    assert isinstance(bt.browser_open(url=url, new_tab=True,
                                      console_max_entries=5), ToolSuccess)
    assert _flood(20)[1] == _notice(16, 5)
    assert isinstance(bt.browser_tabs(switch_to="t1"), ToolSuccess)
    lines = _flood(20)
    assert lines[1] == f"--- {url}" and len(lines) == 2 + 21


@pytest.mark.parametrize("value", [0, -1, 2.5, True, "10"])
def test_console_max_entries_is_an_integer_of_1_or_more(value):
    r = bt.browser_open(url="https://example.com/", console_max_entries=value)
    assert isinstance(r, ToolError) and r.category == "validation"
    assert str(r) == ("console_max_entries must be an integer of 1 or more "
                      "(default 500, no upper limit)")


def test_a_refused_browser_open_leaves_console_max_entries(fixture_server):
    """Phase 4 review L1: every option is checked before any is stored."""
    url = fixture_server + "/page.html"
    assert isinstance(bt.browser_open(url=url, console=True), ToolSuccess)
    r = bt.browser_open(url=url, new_tab=True, device="mobile",
                        console_max_entries=3)
    assert isinstance(r, ToolError)
    assert str(r) == ("a different device setting is in use; call "
                      "browser_close first")
    assert isinstance(bt.browser_open(url=url, new_tab=True), ToolSuccess)
    # first-script-marker and m1..m10: all 11 kept, none dropped.
    lines = _flood(10)
    assert lines[1] == f"--- {url}" and len(lines) == 2 + 11


def test_console_max_entries_on_a_running_browser_says_it_applies_later(
        fixture_server):
    """Phase 4 review L2: the tab already open keeps its limit."""
    url = fixture_server + "/page.html"
    assert isinstance(bt.browser_open(url=url, console=True), ToolSuccess)
    r = bt.browser_open(url=url, console_max_entries=5)
    assert str(r).split("\n") == [
        untrusted_line(url),
        "[console_max_entries=5 applies to tabs opened from now on; this tab "
        "keeps its last 500 entries. Open a tab with new_tab=true to use it "
        "here.]",
        f"t1 | {url} | Fixture Page | throwaway"]
    assert isinstance(bt.browser_open(url=url, new_tab=True), ToolSuccess)
    assert _flood(10)[1] == _notice(6, 5)


def test_one_dropped_entry_is_one_entry(fixture_server):
    """Phase 4 review L4."""
    url = fixture_server + "/page.html"
    assert isinstance(bt.browser_open(url=url, console=True,
                                      console_max_entries=1), ToolSuccess)
    assert _flood(1) == [
        untrusted_line(url),
        "[Console: 1 older entry was dropped; this tab keeps the last 1 "
        "(console_max_entries). Raise console_max_entries in browser_open; "
        "it applies to tabs opened after it is set.]",
        f"--- {url}", "[log] m1"]
