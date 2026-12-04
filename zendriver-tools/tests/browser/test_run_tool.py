"""F2, the browser_run tool (spec §4.2, §4.5–4.6, M1, M4, M8, M16, AC-3):
scripts inline and from files, the output's header and files, failures,
and the browser it starts."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import browser_tools as bt
import zendriver_tools_state as state
from ayder_cli.core.context import ProjectContext
from ayder_cli.core.result import ToolError, ToolSuccess
from zendriver_tools_format import RUN_HEADER

pytestmark = pytest.mark.browser

HERE = Path(__file__).resolve().parent
STARTED = ("[No browser was running; started one with browser_open's "
           "defaults.]")


@pytest.fixture
def pctx(tmp_path):
    root = tmp_path / "project"
    scratch = tmp_path / "scratch"
    root.mkdir()
    scratch.mkdir()
    return ProjectContext(str(root), scratch_dir=scratch)


def spec_script(base):
    """The spec §4.2 job, on the fixture site: a plan from the list page,
    one iteration per item, continuing past the item with no price."""
    return {
        "steps": [
            {"goto": f"{base}/run_list.html"},
            {"name": "plan", "as": "plan", "eval": [
                "const links = [...document.querySelectorAll('a.item')];",
                "({selected: links.map(a => ({label: a.innerText, "
                "url: a.href}))})"]},
            {"for_each": "plan.selected", "as": "item",
             "on_error": "continue", "steps": [
                 {"goto": "${item.url}"},
                 {"wait_for": ".price", "timeout_seconds": 1},
                 {"settle": True},
                 {"name": "extract-products", "as": "products", "eval": [
                     "const p = document.querySelector('.price');",
                     "({name: document.title, price: Number(p.innerText)})"]}
             ]},
            {"as": "result", "eval": "({items: vars.plan.selected.length, "
                                     "products: vars.products})"}],
        "result": "result"}


def expected_output(base):
    plan = {"selected": [{"label": label,
                          "url": f"{base}/run_item.html?n={n}"}
                         for n, label in ((1, "One"), (2, "Two"),
                                          (3, "Three"))]}
    products = [{"name": "Item 1", "price": 10}, None,
                {"name": "Item 3", "price": 30}]
    result = {"items": 3, "products": products}
    return {
        "result": result,
        "vars": {"plan": plan, "products": products, "result": result,
                 # The loop's items, the failed iteration's included (D53).
                 "item": plan["selected"]},
        "errors": [{
            "step": "steps[2].steps[1]", "name": None, "iteration": [1],
            "tab": "t1",
            "url": f"{base}/run_item.html?n=2",
            "message": "the step exceeded its deadline (timeout_seconds=1): "
                       "selector '.price' not visible. Raise the step's "
                       "timeout_seconds to wait longer."}],
        "notices": [],
        "error": None}


def test_the_spec_script_inline(fixture_server, pctx):
    r = bt.browser_run(script=spec_script(fixture_server), project_ctx=pctx)
    assert isinstance(r, ToolSuccess), r
    # M16: the run's header, then the start notice and the error count.
    header, started, count, payload = str(r).split("\n")
    assert header == RUN_HEADER
    assert started == STARTED
    assert count == "1 of 3 iterations failed; see errors."
    assert json.loads(payload) == expected_output(fixture_server)


def test_the_script_may_come_as_json_text(fixture_server, pctx):
    script = {"steps": [{"goto": f"{fixture_server}/run_list.html"},
                        {"as": "h", "read": "h1"}]}
    r = bt.browser_run(script=json.dumps(script), project_ctx=pctx)
    assert isinstance(r, ToolSuccess), r
    assert json.loads(str(r).split("\n")[-1])["vars"] == {"h": "Products"}


def test_save_to_writes_the_whole_output(fixture_server, pctx):
    r = bt.browser_run(script=spec_script(fixture_server),
                       save_to="runs/out.json", project_ctx=pctx)
    assert isinstance(r, ToolSuccess), r
    path = (pctx.scratch_dir / "runs" / "out.json").resolve()
    saved = path.read_text(encoding="utf-8")
    assert json.loads(saved) == expected_output(fixture_server)
    lines = str(r).split("\n")
    assert lines[:3] == [RUN_HEADER, STARTED,
                         "1 of 3 iterations failed; see errors."]
    assert lines[3] == (f"Saved {len(saved)} characters "
                        f"({len(saved.encode('utf-8'))} bytes) to {path} "
                        "(untrusted page data).")


def test_a_large_output_spills_whole(fixture_server, pctx):
    r = bt.browser_run(script={"steps": [
        {"goto": f"{fixture_server}/run_list.html"},
        {"as": "big", "eval": "'x'.repeat(30000)"}]}, project_ctx=pctx)
    assert isinstance(r, ToolSuccess), r
    [spill] = sorted((pctx.scratch_dir / "browser").iterdir())
    assert spill.name.endswith("-browser_run.json")
    whole = spill.read_text(encoding="utf-8")
    assert json.loads(whole)["vars"]["big"] == "x" * 30000
    assert (f"[Truncated: the JSON result is {len(whole)} characters; "
            f"showing the first 20000 (max_chars). The full result is in "
            f"{spill};") in str(r)


def _partial_path(text):
    m = re.search(r"\[The partial output \(vars collected so far, errors, "
                  r"error\) is in (.+)\.\]$", text)
    assert m, text
    return Path(m.group(1))


def test_a_failure_saves_the_partial_output(fixture_server, pctx):
    base = fixture_server
    script = {"steps": [{"goto": f"{base}/run_list.html"},
                        {"as": "h", "read": "h1"},
                        {"name": "missing", "click": "#nope",
                         "timeout_seconds": 1}]}
    message = ("the step exceeded its deadline (timeout_seconds=1): selector "
               "'#nope' not visible. Raise the step's timeout_seconds to "
               "wait longer.")
    # To a spill file without save_to.
    r = bt.browser_run(script=script, project_ctx=pctx)
    assert isinstance(r, ToolError) and r.category == "execution"
    lines = str(r).split("\n")
    assert lines[:3] == [
        RUN_HEADER, STARTED,
        f"browser_run stopped at steps[2] (missing), on {base}/run_list.html: "
        + message]
    spill = _partial_path(str(r))
    assert spill.parent == pctx.scratch_dir / "browser"
    partial = json.loads(spill.read_text(encoding="utf-8"))
    assert partial["vars"] == {"h": "Products"}
    assert partial["error"]["message"] == message
    # To save_to when given. The browser the run started is still open.
    r = bt.browser_run(script=script, save_to="failed.json",
                       project_ctx=pctx)
    saved = (pctx.scratch_dir / "failed.json").resolve()
    assert _partial_path(str(r)) == saved
    assert str(r).split("\n")[1].startswith("browser_run stopped at steps[2]")
    assert json.loads(saved.read_text(encoding="utf-8"))["vars"] == \
        {"h": "Products"}


def test_a_failing_step_leaves_the_started_browser_open(fixture_server,
                                                        pctx):
    """M4: the agent can look at the page where the run stopped."""
    r = bt.browser_run(script={"steps": [
        {"goto": f"{fixture_server}/run_list.html"},
        {"click": "#nope", "timeout_seconds": 1}]}, project_ctx=pctx)
    assert isinstance(r, ToolError)
    page = bt.browser_read(selector="h1")
    assert isinstance(page, ToolSuccess), page
    assert str(page).split("\n")[1] == "Products"


def test_with_no_browser_the_first_step_must_be_a_goto(pctx):
    r = bt.browser_run(script={"steps": [{"read": None}, {"as": "u",
                                                          "eval": "1"}]},
                       project_ctx=pctx)
    assert isinstance(r, ToolError) and r.category == "validation"
    assert str(r).startswith("no browser is running, so ")
    # A first goto from a variable can never have it set (review L8).
    r = bt.browser_run(script={"steps": [{"goto": "${u}"}, {"as": "u",
                                                           "eval": "1"}]},
                       project_ctx=pctx)
    assert isinstance(r, ToolError) and r.category == "validation"
    assert "u is read before any step sets it" in str(r)
    assert state.browser is None


def test_an_invalid_script_runs_nothing(fixture_server, pctx):
    """M8: the whole script is checked first; the page is left as it was."""
    url = f"{fixture_server}/run_list.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    assert isinstance(bt.browser_eval(script="window.__mark = 7"),
                      ToolSuccess)
    r = bt.browser_run(script={"steps": [
        {"goto": f"{fixture_server}/search.html"},
        {"name": "bad", "waitfor": "#q"}]}, project_ctx=pctx)
    assert isinstance(r, ToolError) and r.category == "validation"
    assert str(r) == ("the script is not valid (1 problem):\n"
                      'steps[1] (bad): unknown action "waitfor"; did you '
                      "mean wait_for?")
    mark = bt.browser_eval(script="[location.href, window.__mark]")
    assert json.loads(str(mark).split("\n")[1]) == [url, 7]


def test_script_and_script_path_problems(pctx, tmp_path):
    both = bt.browser_run(script={"steps": []}, script_path="x.json",
                          project_ctx=pctx)
    neither = bt.browser_run(project_ctx=pctx)
    for r in (both, neither):
        assert isinstance(r, ToolError) and r.category == "validation"
        assert str(r) == ("pass exactly one of script (the steps as a JSON "
                          "object) and script_path (a JSON file of the "
                          "steps)")
    broken = tmp_path / "broken.json"
    broken.write_text('{"steps": [\n  {"goto": }\n]}', encoding="utf-8")
    r = bt.browser_run(script_path=str(broken), project_ctx=pctx)
    assert str(r) == (f"script_path {broken} is not valid JSON: Expecting "
                      "value (line 2, column 12)")
    r = bt.browser_run(script_path=str(tmp_path / "none.json"),
                       project_ctx=pctx)
    assert str(r) == (f"script_path {tmp_path / 'none.json'} could not be "
                      "read: No such file or directory")


def test_timeouts_have_no_upper_limit(fixture_server, pctx):
    r = bt.browser_run(script={"steps": [
        {"goto": f"{fixture_server}/run_list.html"},
        {"as": "h", "read": "h1", "timeout_seconds": 121}]},
        timeout_seconds=601, project_ctx=pctx)
    assert isinstance(r, ToolSuccess), r


def test_script_path_through_ayder(fixture_server, staged_project, tmp_path):
    """M1: through ayder's own tool execution, a relative script_path is
    read from the project root, the same script inline gives the same
    output, and a path outside the project is refused."""
    script = spec_script(fixture_server)
    (staged_project / "scripts").mkdir()
    (staged_project / "scripts" / "run.json").write_text(
        json.dumps(script), encoding="utf-8")
    empty_home = tmp_path / "empty-home"
    empty_home.mkdir()
    scratch = tmp_path / "session-scratch"
    scratch.mkdir()
    env = os.environ.copy()
    env["AYDER_BROWSER_PROFILES_DIR"] = str(tmp_path / "profiles")
    env.pop("AYDER_BROWSER_EXECUTABLE", None)
    r = subprocess.run(
        [sys.executable, "-I", str(HERE / "_run_child.py"),
         str(staged_project), str(empty_home), str(scratch),
         json.dumps(script)],
        cwd=staged_project, env=env, capture_output=True, text=True,
        timeout=180)
    assert r.returncode == 0, r.stderr[-3000:]
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert out["file"]["ok"], out["file"]
    assert out["inline"]["ok"], out["inline"]
    from_file = json.loads(out["file"]["text"].split("\n")[-1])
    inline = json.loads(out["inline"]["text"].split("\n")[-1])
    assert from_file == inline == expected_output(fixture_server)
    assert not out["outside"]["ok"]
    assert "outside project root" in out["outside"]["text"]
    assert out["close"]["ok"], out["close"]
