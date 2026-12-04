"""Review N1: half of a two-part character, as '😀'.slice(0, 1) gives, is
written to files and answers without an exception. JSON keeps it as its
\\udXXX escape, so it round-trips; page text gets U+FFFD."""
import json

import pytest

import browser_tools as bt
import zendriver_tools_state as state
from ayder_cli.core.context import ProjectContext
from ayder_cli.core.result import ToolError, ToolSuccess

pytestmark = pytest.mark.browser

HALF = "'\\u{1F600}'.slice(0, 1) + 'x'"      # a lone high surrogate, then x
VALUE = "\ud83dx"


@pytest.fixture
def pctx(tmp_path):
    root = tmp_path / "project"
    scratch = tmp_path / "scratch"
    root.mkdir()
    scratch.mkdir()
    return ProjectContext(str(root), scratch_dir=scratch)


@pytest.fixture
def page(fixture_server):
    url = fixture_server + "/page.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    return url


def _spills(pctx):
    return sorted((pctx.scratch_dir / "browser").iterdir())


def _encodable(result):
    str(result).encode("utf-8")


def test_eval_save_to(page, pctx):
    r = bt.browser_eval(script=HALF, save_to="half.json", project_ctx=pctx)
    assert isinstance(r, ToolSuccess), r
    _encodable(r)
    text = (pctx.scratch_dir / "half.json").read_text(encoding="utf-8")
    assert text == '"\\ud83dx"'
    assert json.loads(text) == VALUE


def test_eval_spill(page, pctx):
    r = bt.browser_eval(script=f"({HALF}).repeat(20)", max_chars=10,
                        project_ctx=pctx)
    assert isinstance(r, ToolSuccess), r
    _encodable(r)
    [spill] = _spills(pctx)
    assert json.loads(spill.read_text(encoding="utf-8")) == VALUE * 20


def test_run_save_to(page, pctx):
    r = bt.browser_run(script={"steps": [{"as": "h", "eval": HALF}]},
                       save_to="run.json", project_ctx=pctx)
    assert isinstance(r, ToolSuccess), r
    _encodable(r)
    out = json.loads((pctx.scratch_dir / "run.json").read_text("utf-8"))
    assert out["vars"] == {"h": VALUE}


def test_a_failed_run_keeps_its_partial_output(page, pctx):
    r = bt.browser_run(script={"steps": [
        {"as": "h", "eval": HALF},
        {"name": "boom", "eval": "throw new Error('boom ' + vars.h)"}]},
        project_ctx=pctx)
    assert isinstance(r, ToolError), r
    _encodable(r)
    text = str(r)
    assert "browser_run stopped at steps[1] (boom)" in text
    assert "boom �x" in text
    [spill] = _spills(pctx)
    out = json.loads(spill.read_text(encoding="utf-8"))
    assert out["vars"] == {"h": VALUE}
    assert out["error"]["message"].startswith("eval failed: Error: boom "
                                              + VALUE)


def test_read_text_gets_a_replacement_character(page, pctx):
    async def put(ctx):
        await state.tab.evaluate(
            f"document.getElementById('out').textContent = {HALF}")
    state.run_call(put, timeout_s=10)
    inline = bt.browser_read(selector="#out")
    assert isinstance(inline, ToolSuccess), inline
    _encodable(inline)
    assert str(inline).split("\n")[1] == "�x"
    r = bt.browser_read(selector="#out", save_to="read.txt",
                        project_ctx=pctx)
    assert isinstance(r, ToolSuccess), r
    assert (pctx.scratch_dir / "read.txt").read_text("utf-8") == "�x"
