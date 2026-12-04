"""The loop's item name after its loop (phase 5, 5.3; D53, spec §4.3), in
real Chrome through browser_run."""

import json
import re
from pathlib import Path

import pytest

import browser_tools as bt
from ayder_cli.core.context import ProjectContext
from ayder_cli.core.result import ToolError, ToolSuccess

pytestmark = pytest.mark.browser

# A step that fails for the item "bad" only.
FAIL_ON_BAD = {"eval": "if (vars.c === 'bad') throw new Error('bad item'); "
                       "vars.c + '!'", "as": "v"}


@pytest.fixture
def pctx(tmp_path):
    root = tmp_path / "project"
    scratch = tmp_path / "scratch"
    root.mkdir()
    scratch.mkdir()
    return ProjectContext(str(root), scratch_dir=scratch)


@pytest.fixture
def page(fixture_server):
    r = bt.browser_open(url=f"{fixture_server}/page.html")
    assert isinstance(r, ToolSuccess), r


def _run(pctx, steps, **script):
    return bt.browser_run(script={"steps": steps, **script},
                          project_ctx=pctx)


def _out(r):
    assert isinstance(r, ToolSuccess), r
    return json.loads(str(r).split("\n")[-1])


def _partial(r):
    assert isinstance(r, ToolError), r
    m = re.search(r"\[The partial output \(vars collected so far, errors, "
                  r"error\) is in (.+)\.\]$", str(r))
    assert m, str(r)
    return json.loads(Path(m.group(1)).read_text(encoding="utf-8"))


def test_after_its_loop_the_item_name_is_the_list_of_items(page, pctx):
    """Inside the loop the current item, as before; after it the list, in
    an eval, in ${…}, as a for_each source and as result; vars has it."""
    out = _out(_run(pctx, [
        {"for_each": ["a", "b", "c"], "as": "c", "steps": [
            {"eval": "vars.c + '!'", "as": "v"},
            {"eval": "lists.c", "as": "so_far"}]},
        {"eval": "vars.c", "as": "after"},
        {"for_each": ["${c[1]}"], "as": "picked", "steps": [{"sleep": 0}]},
        {"for_each": "c", "as": "again", "steps": [
            {"eval": "vars.again", "as": "seen"}]}],
        result="c"))
    assert out["result"] == ["a", "b", "c"]
    assert out["vars"] == {
        "c": ["a", "b", "c"], "v": ["a!", "b!", "c!"],
        "so_far": [[], ["a"], ["a", "b"]], "after": ["a", "b", "c"],
        "picked": ["b"], "again": ["a", "b", "c"],
        "seen": ["a", "b", "c"]}


def test_a_failed_iteration_keeps_its_item(page, pctx):
    """Under on_error continue the as lists get null at that index, and the
    item list keeps the item, so errors map to items."""
    out = _out(_run(pctx, [
        {"for_each": ["ok1", "bad", "ok2"], "as": "c",
         "on_error": "continue", "steps": [FAIL_ON_BAD]}]))
    assert out["vars"] == {"c": ["ok1", "bad", "ok2"],
                           "v": ["ok1!", None, "ok2!"]}
    assert [e["iteration"] for e in out["errors"]] == [[1]]


def test_a_run_ending_failure_keeps_the_items_up_to_it(page, pctx):
    saved = _partial(_run(pctx, [
        {"for_each": ["ok1", "bad", "ok2"], "as": "c", "steps": [
            FAIL_ON_BAD]}]))
    assert saved["vars"] == {"c": ["ok1", "bad"], "v": ["ok1!", None]}
    assert saved["error"]["step"] == "steps[0].steps[0]"


def test_nested_loops_give_lists_of_lists(page, pctx):
    out = _out(_run(pctx, [
        {"for_each": [[1, 2], [3]], "as": "row", "steps": [
            {"for_each": "row", "as": "cell", "steps": [
                {"eval": "vars.cell * 10", "as": "v"}]}]}]))
    assert out["vars"] == {"row": [[1, 2], [3]], "cell": [[1, 2], [3]],
                           "v": [[10, 20], [30]]}


def test_an_empty_source_gives_an_empty_list(page, pctx):
    out = _out(_run(pctx, [
        {"for_each": [], "as": "c", "steps": [{"eval": "1", "as": "v"}]}]))
    assert out["vars"] == {"c": [], "v": []}


def test_a_later_sibling_loop_replaces_the_list(page, pctx):
    out = _out(_run(pctx, [
        {"for_each": [1, 2], "as": "c", "steps": [{"sleep": 0}]},
        {"eval": "vars.c", "as": "first"},
        {"for_each": [3], "as": "c", "steps": [{"sleep": 0}]}]))
    assert out["vars"] == {"c": [3], "first": [1, 2]}
