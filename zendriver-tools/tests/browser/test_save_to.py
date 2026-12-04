"""F1 save_to (spec §3.1, §3.3, AC-1): results written to a file, checked
before any browser work, never overwriting, never lost."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import browser_tools as bt
import zendriver_tools_state as state
from ayder_cli.core.context import ProjectContext
from ayder_cli.core.result import ToolError, ToolSuccess
from zendriver_tools_format import untrusted_line

pytestmark = pytest.mark.browser

HERE = Path(__file__).resolve().parent


@pytest.fixture
def pctx(tmp_path):
    root = tmp_path / "project"
    scratch = tmp_path / "scratch"
    root.mkdir()
    scratch.mkdir()
    return ProjectContext(str(root), scratch_dir=scratch)


def _js(expr):
    async def work(ctx):
        return await state.tab.evaluate(expr)
    return state.run_call(work, timeout_s=10)


def _payload(result):
    return str(result).split("\n", 1)[1]


def _saved_line(path, payload):
    return (f"Saved {len(payload)} characters "
            f"({len(payload.encode('utf-8'))} bytes) to {path} "
            "(untrusted page data).")


def _check_saved(r, url, path, payload):
    assert isinstance(r, ToolSuccess), r
    head, saved, preview = str(r).split("\n", 2)
    assert head == untrusted_line(url)
    assert saved == _saved_line(path, payload)
    if len(payload) > 500:
        assert preview == (
            f"[Preview: the first 500 of {len(payload)} characters "
            f"(preview_chars).]\n" + payload[:500])
    else:
        assert preview == payload
    assert path.read_text(encoding="utf-8") == payload


# --- each tool writes exactly its inline payload ---------------------------

def test_eval_save_to_writes_the_inline_json(fixture_server, pctx):
    url = fixture_server + "/page.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    script = "({name: 'şeker', n: [1, 2], s: 'x'.repeat(1200)})"
    inline = _payload(bt.browser_eval(script=script))
    r = bt.browser_eval(script=script, save_to="bim/products.json",
                        project_ctx=pctx)
    path = pctx.scratch_dir / "bim" / "products.json"
    _check_saved(r, url, path, inline)
    assert len(inline) > 500       # the preview was cut, with the mark


def test_eval_save_in_project(fixture_server, pctx):
    assert isinstance(bt.browser_open(url=fixture_server + "/page.html"),
                      ToolSuccess)
    r = bt.browser_eval(script="[1, 2]", save_to="out/r.json",
                        save_in_project=True, project_ctx=pctx)
    _check_saved(r, fixture_server + "/page.html",
                 pctx.root / "out" / "r.json", "[1,2]")
    assert not (pctx.scratch_dir / "out").exists()


def test_read_save_to_writes_the_inline_text(fixture_server, pctx):
    url = fixture_server + "/page.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    inline = _payload(bt.browser_read())
    r = bt.browser_read(save_to="page.txt", project_ctx=pctx)
    _check_saved(r, url, pctx.scratch_dir / "page.txt", inline)
    inline = _payload(bt.browser_read(selector="#out"))
    r = bt.browser_read(selector="#out", save_to="out.txt", project_ctx=pctx)
    _check_saved(r, url, pctx.scratch_dir / "out.txt", inline)


def test_webmcp_call_save_to_writes_the_output_json(fixture_server, pctx):
    url = fixture_server + "/webmcp_main.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    inline = _payload(bt.browser_webmcp_call(name="echo",
                                             arguments={"text": "hi"}))
    r = bt.browser_webmcp_call(name="echo", arguments={"text": "hi"},
                               save_to="echo.json", project_ctx=pctx)
    _check_saved(r, url, pctx.scratch_dir / "echo.json", inline)
    r = bt.browser_webmcp_call(name="echo", arguments={"text": "p"},
                               save_to="p/echo.json", save_in_project=True,
                               project_ctx=pctx)
    assert isinstance(r, ToolSuccess), r
    assert "main-echo:p" in (pctx.root / "p" / "echo.json").read_text()


def test_webmcp_list_save_to_writes_the_tool_list(fixture_server, pctx):
    url = fixture_server + "/webmcp_main.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    inline = _payload(bt.browser_webmcp_list())
    r = bt.browser_webmcp_list(save_to="tools.json", project_ctx=pctx)
    _check_saved(r, url, pctx.scratch_dir / "tools.json", inline)


def test_webmcp_list_with_no_tools_saves_an_empty_list(fixture_server, pctx):
    url = fixture_server + "/webmcp_empty.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    r = bt.browser_webmcp_list(save_to="none.json", project_ctx=pctx)
    _check_saved(r, url, pctx.scratch_dir / "none.json", "[]")


# --- refusals: before any browser work --------------------------------------

def _refusals(pctx, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, pctx.scratch_dir / "link")
    (pctx.scratch_dir / "exists.json").write_text("old")
    (pctx.scratch_dir / "dir").mkdir()
    return ["../x.json", str(tmp_path / "abs.json"), "link/x.json",
            "exists.json", "", "dir", "~/x.json"]


def test_every_refusal_is_a_validation_error_and_eval_does_not_run(
        fixture_server, pctx, tmp_path):
    assert isinstance(bt.browser_open(url=fixture_server + "/page.html"),
                      ToolSuccess)
    _js("window.__n = 0")
    for bad in _refusals(pctx, tmp_path):
        r = bt.browser_eval(script="window.__n++", save_to=bad,
                            project_ctx=pctx)
        assert isinstance(r, ToolError) and r.category == "validation", (bad, r)
        assert _js("window.__n") == 0, bad          # the script never ran
    assert (pctx.scratch_dir / "exists.json").read_text() == "old"
    assert list((tmp_path / "outside").iterdir()) == []


def test_refusals_on_the_other_tools(fixture_server, pctx, tmp_path):
    url = fixture_server + "/webmcp_main.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    for bad in _refusals(pctx, tmp_path):
        for r in (bt.browser_read(save_to=bad, project_ctx=pctx),
                  bt.browser_webmcp_list(save_to=bad, project_ctx=pctx),
                  bt.browser_webmcp_call(name="echo", arguments={"text": "x"},
                                         save_to=bad, project_ctx=pctx)):
            assert isinstance(r, ToolError) and r.category == "validation", \
                (bad, r)
    assert (pctx.scratch_dir / "exists.json").read_text() == "old"


def test_save_to_without_project_context_is_refused(fixture_server):
    assert isinstance(bt.browser_open(url=fixture_server + "/page.html"),
                      ToolSuccess)
    _js("window.__n = 0")
    r = bt.browser_eval(script="window.__n++", save_to="r.json")
    assert isinstance(r, ToolError) and r.category == "validation"
    assert _js("window.__n") == 0


def test_save_in_project_must_be_a_boolean(fixture_server, pctx):
    assert isinstance(bt.browser_open(url=fixture_server + "/page.html"),
                      ToolSuccess)
    r = bt.browser_eval(script="1", save_to="r.json", save_in_project="yes",
                        project_ctx=pctx)
    assert isinstance(r, ToolError) and r.category == "validation"


# --- failures ---------------------------------------------------------------

def test_write_failure_after_the_call_returns_the_payload(fixture_server, pctx):
    url = fixture_server + "/page.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    ro = pctx.scratch_dir / "ro"
    ro.mkdir()
    ro.chmod(0o500)              # the path is valid; the write itself fails
    try:
        r = bt.browser_eval(script="'x'.repeat(50)", save_to="ro/r.json",
                            max_chars=20, project_ctx=pctx)
    finally:
        ro.chmod(0o700)
    assert isinstance(r, ToolSuccess), r
    lines = str(r).split("\n")
    assert lines[0] == untrusted_line(url)
    assert lines[1].startswith(f"[Not saved to {ro / 'r.json'}: ")
    assert "Permission denied" in lines[1]
    assert not (ro / "r.json").exists()
    # Review H1 (spec §3.1): the payload is never dropped. Over max_chars it
    # is spilled whole, and the notice names the spill file.
    [spill] = _spills(pctx)
    assert spill.read_text() == '"' + "x" * 50 + '"'
    assert lines[2] == (
        f"[Truncated: the JSON result is 52 characters; showing the first 20 "
        f"(max_chars). The full result is in {spill}; raise max_chars, or "
        f"use save_to to write it to a file.]")
    assert lines[3] == '"' + "x" * 19


def test_write_failure_under_max_chars_returns_it_all(fixture_server, pctx):
    url = fixture_server + "/page.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    ro = pctx.scratch_dir / "ro"
    ro.mkdir()
    ro.chmod(0o500)
    try:
        r = bt.browser_eval(script="'short'", save_to="ro/r.json",
                            project_ctx=pctx)
    finally:
        ro.chmod(0o700)
    lines = str(r).split("\n")
    assert lines[1].startswith("[Not saved to ")
    assert lines[2:] == ['"short"']
    assert _spills(pctx) == []


def test_failed_browser_call_creates_no_file(fixture_server, pctx):
    assert isinstance(bt.browser_open(url=fixture_server + "/webmcp_main.html"),
                      ToolSuccess)
    r = bt.browser_eval(script="throw new Error('nope')", save_to="deep/e.json",
                        project_ctx=pctx)
    assert isinstance(r, ToolError)
    r = bt.browser_read(selector="#never", timeout_seconds=1,
                        save_to="deep/r.txt", project_ctx=pctx)
    assert isinstance(r, ToolError)
    r = bt.browser_webmcp_call(name="fail", save_to="deep/w.json",
                               project_ctx=pctx)
    assert isinstance(r, ToolError)
    assert list(pctx.scratch_dir.iterdir()) == []


# --- through ayder's own tool execution (M1) --------------------------------

def test_relative_save_to_lands_in_scratch_through_ayder(
        fixture_server, staged_project, tmp_path):
    empty_home = tmp_path / "empty-home"
    empty_home.mkdir()
    scratch = tmp_path / "session-scratch"
    scratch.mkdir()
    env = os.environ.copy()
    env["AYDER_BROWSER_PROFILES_DIR"] = str(tmp_path / "profiles")
    env.pop("AYDER_BROWSER_EXECUTABLE", None)
    r = subprocess.run(
        [sys.executable, "-I", str(HERE / "_save_child.py"),
         str(staged_project), str(empty_home), str(scratch),
         fixture_server + "/page.html"],
        cwd=staged_project, env=env, capture_output=True, text=True,
        timeout=120)
    assert r.returncode == 0, r.stderr[-3000:]
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert out["open"]["ok"], out["open"]
    assert out["eval"]["ok"], out["eval"]
    saved = Path(os.path.realpath(scratch)) / "out" / "r.json"
    assert saved.read_text() == '{"a":1}'
    assert str(saved) in out["eval"]["text"]
    assert not (staged_project / "out").exists()
    assert out["close"]["ok"], out["close"]


# --- spill instead of truncation (spec §3.2, AC-2) ---------------------------

def _spills(pctx):
    folder = pctx.scratch_dir / "browser"
    return sorted(folder.iterdir()) if folder.exists() else []


def test_eval_spill_keeps_the_whole_result(fixture_server, pctx):
    url = fixture_server + "/page.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    script = "'x'.repeat(69998)"                 # 70,000 JSON characters
    r = bt.browser_eval(script=script, max_chars=20000, project_ctx=pctx)
    assert isinstance(r, ToolSuccess), r
    [spill] = _spills(pctx)
    assert spill.name.endswith("-browser_eval.json")
    full = spill.read_text()
    assert len(full) == 70000 and full == '"' + "x" * 69998 + '"'
    from zendriver_tools_format import format_eval
    assert str(r) == format_eval(url, full, 20000, spill=spill)
    assert f"The full result is in {spill}; raise max_chars" in str(r)


def test_read_spill(fixture_server, pctx):
    url = fixture_server + "/page.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    _js("document.getElementById('out').textContent = 'y'.repeat(30000)")
    r = bt.browser_read(selector="#out", max_chars=1000, project_ctx=pctx)
    [spill] = _spills(pctx)
    assert spill.name.endswith("-browser_read.txt")
    assert spill.read_text() == "y" * 30000
    assert str(r).split("\n")[-1] == (
        f"[Truncated: the page text is 30000 characters; showing the first "
        f"1000 (max_chars). The full text is in {spill}; raise max_chars, or "
        f"use save_to to write it to a file.]")


def test_webmcp_spills(fixture_server, pctx):
    url = fixture_server + "/webmcp_main.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    inline = _payload(bt.browser_webmcp_call(name="echo",
                                             arguments={"text": "z" * 3000}))
    r = bt.browser_webmcp_call(name="echo", arguments={"text": "z" * 3000},
                               max_chars=100, project_ctx=pctx)
    [spill] = _spills(pctx)
    assert spill.name.endswith("-browser_webmcp_call.json")
    assert spill.read_text() == inline
    assert f"The full result is in {spill}; raise max_chars" in str(r)
    full_list = _payload(bt.browser_webmcp_list())
    r = bt.browser_webmcp_list(max_chars=50, project_ctx=pctx)
    [list_spill] = [p for p in _spills(pctx) if p != spill]
    assert list_spill.name.endswith("-browser_webmcp_list.json")
    assert list_spill.read_text() == full_list
    assert f"The full result is in {list_spill}; raise max_chars" in str(r)


def test_no_spill_under_max_chars(fixture_server, pctx):
    assert isinstance(bt.browser_open(url=fixture_server + "/page.html"),
                      ToolSuccess)
    r = bt.browser_eval(script="'x'.repeat(98)", max_chars=100,
                        project_ctx=pctx)
    assert str(r).endswith('\n"' + "x" * 98 + '"')
    assert _spills(pctx) == []
    assert list(pctx.scratch_dir.iterdir()) == []


def test_no_project_context_truncates_as_today(fixture_server):
    url = fixture_server + "/page.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    from zendriver_tools_format import format_eval
    r = bt.browser_eval(script="'x'.repeat(500)", max_chars=10)
    assert str(r) == format_eval(url, '"' + "x" * 500 + '"', 10)


def test_spill_that_cannot_be_written(fixture_server, pctx):
    url = fixture_server + "/page.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    pctx.scratch_dir.chmod(0o500)
    try:
        r = bt.browser_eval(script="'x'.repeat(500)", max_chars=10,
                            project_ctx=pctx)
    finally:
        pctx.scratch_dir.chmod(0o700)
    assert isinstance(r, ToolSuccess), r
    lines = str(r).split("\n")
    assert lines[0] == untrusted_line(url)
    assert lines[1] == (
        "[Truncated: the JSON result is 502 characters; showing the first 10 "
        "(max_chars). The full result could not be saved: Permission "
        "denied; raise max_chars, or use save_to to write it to a file.]")
    assert lines[2] == '"' + "x" * 9
    assert _spills(pctx) == []


# --- step 1.11b: overwrite and preview_chars ---------------------------------

def test_overwrite_replaces_an_existing_file(fixture_server, pctx):
    url = fixture_server + "/page.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    f = pctx.scratch_dir / "r.json"
    f.write_text("old")
    r = bt.browser_eval(script="({a: 1})", save_to="r.json", project_ctx=pctx)
    assert isinstance(r, ToolError) and r.category == "validation"
    assert "overwrite=true" in str(r) and f.read_text() == "old"
    r = bt.browser_eval(script="({a: 1})", save_to="r.json", overwrite=True,
                        project_ctx=pctx)
    _check_saved(r, url, f.resolve(), '{"a":1}')
    (pctx.scratch_dir / "d").mkdir()
    r = bt.browser_read(save_to="d", overwrite=True, project_ctx=pctx)
    assert isinstance(r, ToolError) and "folder" in str(r)
    r = bt.browser_read(save_to="x", overwrite="yes", project_ctx=pctx)
    assert isinstance(r, ToolError) and r.category == "validation"


@pytest.mark.parametrize("n", [0, 10, 5000])
def test_preview_chars_sets_the_preview(fixture_server, pctx, n):
    assert isinstance(bt.browser_open(url=fixture_server + "/page.html"),
                      ToolSuccess)
    payload = json.dumps("y" * 2000)
    r = bt.browser_eval(script="'y'.repeat(2000)", save_to=f"p{n}.json",
                        preview_chars=n, project_ctx=pctx)
    assert isinstance(r, ToolSuccess), r
    lines = str(r).split("\n")
    if n < len(payload):
        assert lines[2] == (f"[Preview: the first {n} of {len(payload)} "
                            "characters (preview_chars).]")
        assert lines[3:] == ([payload[:n]] if n else [])
    else:
        assert lines[2:] == [payload]


@pytest.mark.parametrize("bad", [-1, 1.5, True, "5"])
def test_preview_chars_validation(fixture_server, pctx, bad):
    assert isinstance(bt.browser_open(url=fixture_server + "/page.html"),
                      ToolSuccess)
    r = bt.browser_eval(script="1", save_to="v.json", preview_chars=bad,
                        project_ctx=pctx)
    assert isinstance(r, ToolError) and r.category == "validation"
    assert "preview_chars" in str(r)


def test_a_path_through_a_file_is_refused_before_the_script(fixture_server,
                                                             pctx):
    """Review M6 (spec §3.1): refused before any browser work."""
    assert isinstance(bt.browser_open(url=fixture_server + "/page.html"),
                      ToolSuccess)
    _js("window.__n = 0")
    (pctx.scratch_dir / "afile").write_text("keep")
    r = bt.browser_eval(script="++window.__n", save_to="afile/x.json",
                        project_ctx=pctx)
    assert isinstance(r, ToolError) and r.category == "validation", r
    assert "not a folder" in str(r)
    assert _js("window.__n") == 0                # the script did not run
