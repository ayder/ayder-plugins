"""Review M2: a selector CSS does not accept gets one clear message, from
the tools and from browser_run's steps alike."""
import json

import pytest

import browser_tools as bt
from ayder_cli.core.context import ProjectContext
from ayder_cli.core.result import ToolError, ToolSuccess

pytestmark = pytest.mark.browser

BAD = "div["
MESSAGE = "selector 'div[' is not a valid CSS selector"


@pytest.fixture
def opened(fixture_server):
    r = bt.browser_open(url=f"{fixture_server}/search.html")
    assert isinstance(r, ToolSuccess), r
    return fixture_server


@pytest.mark.parametrize("call", [
    lambda: bt.browser_read(selector=BAD),
    lambda: bt.browser_click(selector=BAD),
    lambda: bt.browser_type(selector=BAD, value="x"),
    lambda: bt.browser_press(key="Enter", selector=BAD),
])
def test_the_tools(opened, call):
    r = call()
    assert isinstance(r, ToolError), r
    assert r.category == "validation"
    assert str(r) == MESSAGE


@pytest.mark.parametrize("step", [
    {"read": BAD}, {"click": BAD}, {"wait_for": BAD},
    {"type": BAD, "value": "x"}, {"press": "Enter", "selector": BAD},
    {"screenshot": None, "selector": BAD},
])
def test_the_steps(opened, tmp_path, step):
    (tmp_path / "root").mkdir()
    (tmp_path / "scratch").mkdir()
    pctx = ProjectContext(str(tmp_path / "root"),
                          scratch_dir=tmp_path / "scratch")
    r = bt.browser_run(script={"steps": [step]}, project_ctx=pctx)
    assert isinstance(r, ToolError), r
    lines = str(r).split("\n")
    assert lines[1] == (f"browser_run stopped at steps[0], on "
                        f"{opened}/search.html: {MESSAGE}")
    path = lines[2][len("[The partial output (vars collected so far, "
                        "errors, error) is in "):-2]
    partial = json.loads(open(path, encoding="utf-8").read())
    assert partial["error"]["message"] == MESSAGE
