"""switch_tab in browser_run (phase 5, 5.1; D52, spec §8.1, AC-10b), in
real Chrome."""

import json
import time

import pytest

import browser_tools as bt
import zendriver_tools_state as state
from ayder_cli.core.context import ProjectContext
from ayder_cli.core.result import ToolError, ToolSuccess

pytestmark = pytest.mark.browser


def _ok(r):
    assert isinstance(r, ToolSuccess), r
    return str(r)


def _value(script):
    return json.loads(_ok(bt.browser_eval(script=script)).split("\n")[1])


def _project(tmp_path):
    (tmp_path / "scratch").mkdir()
    return ProjectContext(str(tmp_path), scratch_dir=tmp_path / "scratch")


def _run(script, tmp_path, **kwargs):
    return bt.browser_run(script=script, project_ctx=_project(tmp_path),
                          **kwargs)


def _out(r):
    """A run's output object: the last line of a success."""
    return json.loads(_ok(r).split("\n")[-1])


def _saved(tmp_path, name="run.json"):
    return json.loads(next(tmp_path.rglob(name)).read_text())


def _open(fixture_server, ms=None):
    base = fixture_server
    _ok(bt.browser_open(url=f"{base}/tabs_signin.html"))
    if ms is not None:
        _value(f"document.getElementById('sign-in').dataset.ms = '{ms}'; 1")
    return base


SIGN_IN = [{"click": "#sign-in"},
           {"switch_tab": "newest", "as": "popup"},
           {"type": "#user", "value": "ada", "submit": True},
           {"switch_tab": "opener"}]


@pytest.mark.parametrize("ms", [1500, 0])
def test_a_run_signs_in_through_a_popup_and_goes_on_in_the_opener(
        fixture_server, tmp_path, ms):
    """AC-10b: the popup opens 500 ms after the click and closes 1.5 s
    after its submit (or at once); "opener" straight after the submit
    switches back either way, and the run goes on there after the popup
    has closed."""
    _open(fixture_server, ms)
    script = {"steps": SIGN_IN + [
        {"sleep": 2},
        {"eval": "[location.pathname, document.getElementById('who')"
                 ".textContent]", "as": "seen"}]}
    r = _run(script, tmp_path)
    out = _out(r)
    assert out["error"] is None
    assert out["vars"]["popup"] == "t2"
    assert out["vars"]["seen"] == ["/tabs_signin.html", "ada"]
    assert "The run ended in tab" not in str(r)
    assert _value("location.pathname") == "/tabs_signin.html"


def test_newest_ignores_a_popup_opened_before_the_run(fixture_server,
                                                      tmp_path):
    """And an id stored by as switches back to it."""
    base = _open(fixture_server, -1)
    _ok(bt.browser_click(selector="#old"))          # t2, before the run
    script = {"steps": [
        {"click": "#sign-in"},
        {"switch_tab": "newest", "as": "popup"},
        {"switch_tab": "t1"},
        {"switch_tab": "${popup}"},
        {"eval": "location.pathname", "as": "where"}]}
    r = _run(script, tmp_path)
    out = _out(r)
    assert out["vars"] == {"popup": "t3", "where": "/tabs_signin_popup.html"}
    # The agent's next call acts in t3, so the output says so.
    assert "[The run ended in tab t3; it started in t1.]" in str(r).split(
        "\n")
    assert _value("location.href") == f"{base}/tabs_signin_popup.html?ms=-1"


def test_nested_popups_walk_back_one_level_at_a_time(fixture_server,
                                                     tmp_path):
    _open(fixture_server, -1)
    script = {"steps": [
        {"click": "#sign-in"},
        {"switch_tab": "newest"},
        {"click": "#nested"},
        {"switch_tab": "newest", "as": "inner"},
        {"eval": "document.title", "as": "t_inner"},
        {"switch_tab": "opener", "as": "middle"},
        {"eval": "document.title", "as": "t_middle"},
        {"switch_tab": "opener", "as": "outer"},
        {"eval": "document.title", "as": "t_outer"}]}
    out = _out(_run(script, tmp_path))
    assert out["vars"] == {"inner": "t3", "t_inner": "Sign-in Popup 2",
                           "middle": "t2", "t_middle": "Sign-in Popup 1",
                           "outer": "t1", "t_outer": "Sign-in Opener"}


def test_newest_with_no_popup_fails_at_its_timeout(fixture_server,
                                                   tmp_path):
    base = _open(fixture_server)
    r = _run({"steps": [{"switch_tab": "newest", "timeout_seconds": 1}]},
             tmp_path, save_to="run.json")
    assert isinstance(r, ToolError)
    message = ("No tab opened from t1 within 1 s (timeout_seconds). Raise "
               "the step's timeout_seconds. The open tabs: t1 "
               f"{base}/tabs_signin.html (current).")
    assert _saved(tmp_path)["error"]["message"] == message
    assert _saved(tmp_path)["error"]["tab"] == "t1"


def test_newest_after_a_popup_that_came_and_went_fails_at_once(
        fixture_server, tmp_path):
    """Phase 5 review L2: a tab did open from t1 and closed again before
    the step, so waiting longer cannot help; the step says so at once
    instead of waiting its timeout."""
    base = _open(fixture_server)
    t0 = time.monotonic()
    r = _run({"steps": [{"click": "#blink"},
                        {"sleep": 2},
                        {"switch_tab": "newest", "timeout_seconds": 20}]},
             tmp_path, save_to="run.json")
    assert isinstance(r, ToolError)
    assert time.monotonic() - t0 < 10
    assert _saved(tmp_path)["error"]["message"] == (
        'switch_tab "newest": tab t2, opened from t1, closed before the run '
        f"could switch to it. The open tabs: t1 {base}/tabs_signin.html "
        "(current).")


def test_newest_waits_past_a_popup_that_closed_before_the_step_before_it(
        fixture_server, tmp_path):
    """Plan 5.11 R1: an earlier popup of the run came and went before the
    step that opens the one asked for, so "newest" waits for that one
    instead of failing at once on the old one."""
    _open(fixture_server, -1)
    out = _out(_run({"steps": [{"click": "#blink"},
                               {"sleep": 2},
                               {"click": "#sign-in"},
                               {"switch_tab": "newest", "as": "popup"},
                               {"eval": "document.title", "as": "title"}]},
                    tmp_path))
    assert out["vars"] == {"popup": "t3", "title": "Sign-in Popup 1"}


def _tab_from_outside(base):
    """A tab no tab opened, as one the user opens in the window: made
    through CDP below the tools, since no tool opens a tab."""
    async def work(ctx):
        from zendriver import cdp
        await state.browser.connection.send(
            cdp.target.create_target(f"{base}/page.html"))
    state.run_call(work, timeout_s=30, pin=False)


def test_opener_from_a_tab_switched_into_by_id_goes_back(fixture_server,
                                                          tmp_path):
    """Plan 5.11 R2, spec §8.1: t2 was opened by no tab, so "opener" from
    it returns to the tab the run was in before switching to it."""
    base = _open(fixture_server)
    _tab_from_outside(base)
    assert [row.split(" | ")[0] for row in _ok(bt.browser_tabs())
            .split("\n")[1:]] == ["* t1", "t2"]
    out = _out(_run({"steps": [{"switch_tab": "t2"},
                               {"eval": "location.pathname", "as": "there"},
                               {"switch_tab": "opener", "as": "back"},
                               {"eval": "document.title", "as": "title"}]},
                    tmp_path))
    assert out["vars"] == {"there": "/page.html", "back": "t1",
                           "title": "Sign-in Opener"}


def test_a_run_whose_popup_closed_does_not_say_it_ended_there(
        fixture_server, tmp_path):
    """Phase 5 review L1: the popup the run switched into closes itself
    after a script step, so the run stops (D50) with t1 current. The output
    names no closed tab as the one the run ended in."""
    _open(fixture_server, -1)
    r = _run({"steps": [{"click": "#sign-in"},
                        {"switch_tab": "newest"},
                        {"eval": "window.close(); 1"},
                        {"eval": "document.title"}]}, tmp_path)
    assert isinstance(r, ToolError)
    # Which step meets the close depends on when Chrome reports it.
    assert "the current tab is now t1" in str(r)
    assert "[The run ended in tab" not in str(r)
    assert _value("document.title") == "Sign-in Opener"


def test_opener_from_where_the_run_came_from_stays_there(fixture_server,
                                                          tmp_path):
    """Phase 5 review L3, D52: already being in the tab the run came from
    is success, the second time too, as a loop whose body ends with
    "opener" needs when an iteration did not switch."""
    _open(fixture_server)
    out = _out(_run({"steps": [{"switch_tab": "opener", "as": "first"},
                               {"switch_tab": "opener", "as": "second"},
                               {"eval": "document.title", "as": "title"}]},
                    tmp_path))
    assert out["vars"] == {"first": "t1", "second": "t1",
                           "title": "Sign-in Opener"}


@pytest.mark.parametrize("target, message", [
    ("newset", 'switch_tab must be "newest", "opener" or a tab id such as '
               '"t3"; did you mean "newest"?'),
    ("t0", 'switch_tab must be "newest", "opener" or a tab id such as '
           '"t3"'),
])
def test_a_typo_is_refused_before_the_run(fixture_server, tmp_path, target,
                                          message):
    _open(fixture_server)
    r = _run({"steps": [{"click": "#sign-in"}, {"switch_tab": target}]},
             tmp_path)
    assert isinstance(r, ToolError) and r.category == "validation", r
    assert f"steps[1]: {message}" in str(r)
    # Nothing ran: no popup opened.
    assert [row.split(" | ")[0] for row in _ok(bt.browser_tabs())
            .split("\n")[1:]] == ["* t1"]


def test_a_tab_id_that_is_not_open_fails_listing_the_tabs(fixture_server,
                                                          tmp_path):
    base = _open(fixture_server)
    r = _run({"steps": [{"switch_tab": "t7"}]}, tmp_path, save_to="run.json")
    assert isinstance(r, ToolError)
    assert _saved(tmp_path)["error"]["message"] == (
        "switch_tab: no open tab has the id 't7'. The open tabs: t1 "
        f"{base}/tabs_signin.html (current).")


def test_a_loop_recovers_with_a_switch_to_t1(fixture_server, tmp_path):
    """advice-4 C: each iteration fails inside its popup; the next starts
    with {"switch_tab": "t1"}, which also moves the mark past that popup.
    errors name the tab each failure happened in."""
    _open(fixture_server, -1)
    script = {"steps": [
        {"for_each": [1, 2], "as": "n", "on_error": "continue", "steps": [
            {"switch_tab": "t1"},
            {"click": "#sign-in"},
            {"switch_tab": "newest", "as": "popup"},
            {"click": "#missing", "timeout_seconds": 1}]},
        {"switch_tab": "t1"},
        {"eval": "location.pathname", "as": "where"}]}
    r = _run(script, tmp_path)
    out = _out(r)
    # The second iteration's "newest" took t3, not the first one's popup.
    assert [e["tab"] for e in out["errors"]] == ["t2", "t3"]
    # A failed iteration keeps no as values (§4.3).
    assert out["vars"]["popup"] == [None, None]
    assert out["vars"]["where"] == "/tabs_signin.html"
    assert "The run ended in tab" not in str(r)


def test_a_run_that_fails_in_a_popup_says_where_it_ended(fixture_server,
                                                         tmp_path):
    _open(fixture_server, -1)
    script = {"steps": [{"click": "#sign-in"},
                        {"switch_tab": "newest"},
                        {"click": "#missing", "timeout_seconds": 1}]}
    r = _run(script, tmp_path, save_to="run.json")
    assert isinstance(r, ToolError)
    assert "[The run ended in tab t2; it started in t1.]" in str(r).split(
        "\n")
    assert _saved(tmp_path)["error"]["tab"] == "t2"
