"""S12: type replaces the field and never echoes the value."""
import pytest

import browser_tools as bt
import zendriver_tools_state as state
from ayder_cli.core.result import ToolError, ToolSuccess
from zendriver_tools_format import untrusted_line

pytestmark = pytest.mark.browser


def _field_value():
    async def work(ctx):
        return await state.tab.evaluate("document.getElementById('field').value")
    return state.run_call(work, timeout_s=10)


def test_type_replaces_and_never_echoes(fixture_server):
    assert isinstance(bt.browser_open(url=fixture_server + "/page.html"),
                      ToolSuccess)
    assert _field_value() == "abc"
    r = bt.browser_type(selector="#field", value="xyz")
    assert isinstance(r, ToolSuccess), r
    assert _field_value() == "xyz"
    assert "xyz" not in str(r)          # never the value itself
    assert "#field" in str(r) and "3" in str(r)  # selector + char count


def test_type_missing_selector(fixture_server):
    assert isinstance(bt.browser_open(url=fixture_server + "/page.html"),
                      ToolSuccess)
    r = bt.browser_type(selector="#never", value="v", timeout_seconds=2)
    assert isinstance(r, ToolError)


# --- F8: submit (spec §8.3, AC-14) ------------------------------------------

def _js(expr):
    async def work(ctx):
        return await state.tab.evaluate(expr)
    return state.run_call(work, timeout_s=10)


def test_submit_presses_a_trusted_enter_and_waits_for_the_page(fixture_server):
    assert isinstance(bt.browser_open(url=fixture_server + "/search.html"),
                      ToolSuccess)
    r = bt.browser_type(selector="#q", value="muz", submit=True)
    assert isinstance(r, ToolSuccess), r
    results = fixture_server + "/search_results.html?q=muz"
    assert str(r).split("\n") == [untrusted_line(results),
                                  "#q | 3 characters typed",
                                  f"t1 | {results} | Search Results"]
    assert _js("document.getElementById('results').textContent") == "results"


def test_without_submit_the_field_stays_focused_and_output_is_unchanged(
        fixture_server):
    url = fixture_server + "/search.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    r = bt.browser_type(selector="#q", value="muz")
    assert isinstance(r, ToolSuccess), r
    assert str(r) == "#q | 3 characters typed"
    assert _js("document.activeElement.id") == "q"     # focus contract
    assert _js("window.__enters") == 0
    assert _js("location.href") == url


def test_submit_after_a_value_mismatch_presses_nothing(fixture_server):
    url = fixture_server + "/search.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    r = bt.browser_type(selector="#short", value="abcdef", submit=True)
    assert isinstance(r, ToolError), r
    assert "did not retain" in str(r)
    assert _js("window.__enters") == 0


def test_submit_when_focus_moved_away_presses_nothing(fixture_server):
    url = fixture_server + "/search.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    r = bt.browser_type(selector="#thief", value="abc", submit=True)
    assert isinstance(r, ToolError), r
    assert r.category == "execution"
    assert "Enter was not pressed" in str(r)
    assert _js("window.__enters") == 0
    assert _js("document.activeElement.id") == "other"
    assert _js("location.href") == url


def test_submit_must_be_a_boolean(fixture_server):
    assert isinstance(bt.browser_open(url=fixture_server + "/search.html"),
                      ToolSuccess)
    r = bt.browser_type(selector="#q", value="x", submit="yes")
    assert isinstance(r, ToolError) and r.category == "validation"
