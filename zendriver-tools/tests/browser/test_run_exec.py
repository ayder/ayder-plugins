"""F2 execution (spec §4.3–4.5, D46, D47, M4–M7, AC-3b, AC-3c, AC-4):
browser_run's steps in real Chrome, on the run_list/run_item fixture site
and the existing search and WebMCP fixtures. Each test checks the output
object the agent gets."""
import json
import re
import struct
from pathlib import Path

import pytest

import browser_tools as bt
from ayder_cli.core.context import ProjectContext
from ayder_cli.core.result import ToolError, ToolSuccess
from zendriver_tools_format import RUN_HEADER

pytestmark = pytest.mark.browser


@pytest.fixture
def pctx(tmp_path):
    root = tmp_path / "project"
    scratch = tmp_path / "scratch"
    root.mkdir()
    scratch.mkdir()
    return ProjectContext(str(root), scratch_dir=scratch)


def _ok(result):
    """The output object of a run that succeeded, and its notes."""
    assert isinstance(result, ToolSuccess), result
    lines = str(result).split("\n")
    assert lines[0] == RUN_HEADER
    return json.loads(lines[-1]), lines[1:-1]


def _failed(result):
    """The error text and the partial output saved with it."""
    assert isinstance(result, ToolError), result
    text = str(result)
    assert text.startswith(RUN_HEADER + "\n"), text
    m = re.search(r"\[The partial output \(vars collected so far, errors, "
                  r"error\) is in (.+)\.\]$", text)
    assert m, text
    return text, json.loads(Path(m.group(1)).read_text(encoding="utf-8"))


def _run(pctx, steps, **kw):
    script = {"steps": steps}
    for key in ("result", "max_nesting"):
        if key in kw:
            script[key] = kw.pop(key)
    return bt.browser_run(script=script, project_ctx=pctx, **kw)


def test_reading_steps_store_their_values(fixture_server, pctx):
    base = fixture_server
    out, notes = _ok(_run(pctx, [
        {"as": "start", "goto": f"{base}/run_list.html"},
        {"as": "late", "wait_for": ".late"},
        {"as": "heading", "read": "h1"},
        {"as": "count", "eval": "document.querySelectorAll('a.item').length"},
        {"as": "settled", "settle": True},
        {"as": "after_click", "click": "#next"},
        # The next eval sees the page the click opened (M5).
        {"as": "title", "eval": "document.title"},
        {"as": "slept", "sleep": 0.1},
        {"as": "page", "read": None},
    ]))
    assert notes == ["[No browser was running; started one with "
                     "browser_open's defaults.]"]
    assert out == {
        "result": out["vars"], "errors": [], "notices": [], "error": None,
        "vars": {"start": f"{base}/run_list.html", "late": True,
                 "heading": "Products", "count": 3, "settled": True,
                 "after_click": f"{base}/run_item.html?n=1",
                 "title": "Item 1", "slept": True,
                 "page": "Item 1\n\n10\n\nnext"}}


def test_wait_for_needs_a_rendered_box(fixture_server, pctx):
    text, partial = _failed(_run(pctx, [
        {"goto": f"{fixture_server}/run_list.html"},
        {"name": "hidden", "wait_for": "#hidden", "timeout_seconds": 1},
    ]))
    assert text.split("\n")[2] == (
        f"browser_run stopped at steps[1] (hidden), on "
        f"{fixture_server}/run_list.html: the step exceeded its deadline "
        "(timeout_seconds=1): selector '#hidden' not visible. Raise the "
        "step's timeout_seconds to wait longer.")
    assert partial["error"] == {
        "step": "steps[1]", "name": "hidden", "iteration": None,
        "tab": "t1",
        "url": f"{fixture_server}/run_list.html",
        "message": "the step exceeded its deadline (timeout_seconds=1): "
                   "selector '#hidden' not visible. Raise the step's "
                   "timeout_seconds to wait longer."}
    assert partial["result"] is None


def test_a_form_flow(fixture_server, pctx):
    base = fixture_server
    out, _ = _ok(_run(pctx, [
        {"goto": f"{base}/search.html"},
        {"as": "typed", "type": "#q", "value": "red shoes"},
        {"as": "after_key", "press": "Enter", "selector": "#q"},
        {"wait_for": "#results"},
        {"as": "results", "read": "#results"},
        {"goto": f"{base}/search.html"},
        {"as": "submitted", "type": "#q", "value": "hats", "submit": True},
        {"as": "url", "eval": "location.href"},
    ]))
    assert out["vars"] == {
        "typed": 9,
        "after_key": f"{base}/search_results.html?q=red%20shoes",
        "results": "results", "submitted": 4,
        "url": f"{base}/search_results.html?q=hats"}


def test_webmcp_steps(fixture_server, pctx):
    out, _ = _ok(_run(pctx, [
        {"goto": f"{fixture_server}/webmcp_main.html"},
        {"as": "word", "eval": "'hello'"},
        {"as": "tools", "webmcp_list": True},
        {"as": "echo", "webmcp_call": "echo",
         "arguments": {"text": "${word} world"}},
    ]))
    names = sorted({t["name"] for t in out["vars"]["tools"]})
    assert "echo" in names and "fail" in names
    assert out["vars"]["echo"] == {
        "content": [{"type": "text", "text": "main-echo:hello world"}]}


def test_if_takes_then_or_else(fixture_server, pctx):
    out, _ = _ok(_run(pctx, [
        {"goto": f"{fixture_server}/run_list.html"},
        {"as": "has_items", "if": "document.querySelectorAll('a.item').length",
         "then": [{"as": "branch", "eval": "'then'"}],
         "else": [{"as": "branch", "eval": "'else'"}]},
        {"if": ["const missing = document.querySelector('#nope');",
                "missing !== null"],
         "then": [{"as": "other", "eval": "'then'"}],
         "else": [{"as": "other", "eval": "'else'"}]},
    ]))
    assert out["vars"] == {"has_items": 3, "branch": "then", "other": "else"}


def test_repeat_until_collects_per_iteration(fixture_server, pctx):
    """Following the next links item by item: until sees the iteration's
    values, and the names collect one value per iteration."""
    out, _ = _ok(_run(pctx, [
        {"goto": f"{fixture_server}/run_item.html?n=1"},
        {"as": "pages", "repeat": [
            {"as": "name", "read": "#name"},
            {"as": "has_next", "eval": "!!document.querySelector('#next')"},
            {"if": "vars.has_next", "then": [{"click": "#next"}]}],
         "until": "!vars.has_next"},
    ]))
    assert out["vars"] == {"pages": 3,
                           "name": ["Item 1", "Item 2", "Item 3"],
                           "has_next": [True, True, False]}


def test_repeat_fails_at_max_iterations_and_keeps_its_values(fixture_server,
                                                             pctx):
    text, partial = _failed(_run(pctx, [
        {"goto": f"{fixture_server}/run_list.html"},
        {"name": "forever", "repeat": [{"as": "n", "eval": "1"}],
         "until": "false", "max_iterations": 3},
    ]))
    assert partial["error"]["message"] == (
        "repeat stopped at max_iterations (3): until was still not true. "
        "Raise max_iterations to allow more.")
    assert partial["error"]["step"] == "steps[1]"
    assert partial["vars"] == {"n": [1, 1, 1]}


def test_a_failing_until_is_not_swallowed_by_continue(fixture_server, pctx):
    _text, partial = _failed(_run(pctx, [
        {"goto": f"{fixture_server}/run_list.html"},
        {"repeat": [{"as": "n", "eval": "7"}], "on_error": "continue",
         "until": "nope.length"},
    ]))
    assert partial["error"]["message"].split("\n")[0] == (
        "until: eval failed: ReferenceError: nope is not defined")
    assert partial["error"]["iteration"] == [0]
    assert partial["vars"] == {"n": [7]}
    assert partial["errors"] == []


FLAKY = ["const n = Number(sessionStorage.getItem('n') || 0) + 1;",
         "sessionStorage.setItem('n', String(n));",
         "if (n < 3) throw new Error('attempt ' + n);",
         "n"]


def test_retries_run_a_failing_step_again(fixture_server, pctx):
    out, _ = _ok(_run(pctx, [
        {"goto": f"{fixture_server}/run_list.html"},
        {"as": "attempts", "eval": FLAKY, "retries": 2,
         "retry_delay_seconds": 0},
    ]))
    assert out["vars"] == {"attempts": 3}


def test_retries_used_up_say_so(fixture_server, pctx):
    _text, partial = _failed(_run(pctx, [
        {"goto": f"{fixture_server}/run_list.html"},
        {"as": "attempts", "eval": FLAKY, "retries": 1,
         "retry_delay_seconds": 0},
    ]))
    assert partial["error"]["message"].split("\n")[0] == (
        "eval failed: Error: attempt 2 (all 2 attempts of steps[1] failed; "
        "retries=1. Raise retries to try more times.)")


def test_a_retried_container_starts_again_without_its_old_values(
        fixture_server, pctx):
    """D47: retries on a container run it again from the start; the failed
    attempt's values are discarded."""
    out, _ = _ok(_run(pctx, [
        {"goto": f"{fixture_server}/run_list.html"},
        {"if": "true", "retries": 2, "retry_delay_seconds": 0, "then": [
            {"as": "first", "eval": "sessionStorage.getItem('n') || 'none'"},
            {"as": "attempts", "eval": FLAKY}]},
    ]))
    # The third attempt's values: the first two attempts set n to 1 and 2.
    assert out["vars"] == {"first": "2", "attempts": 3}


def _png_size(path):
    data = Path(path).read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", data[16:24])


def test_screenshots(fixture_server, pctx):
    out, _ = _ok(_run(pctx, [
        {"goto": f"{fixture_server}/run_list.html"},
        {"as": "ratio", "eval": "devicePixelRatio"},
        {"as": "view", "eval": "[innerWidth, innerHeight]"},
        {"as": "page", "eval": "[document.documentElement.scrollWidth, "
                               "document.documentElement.scrollHeight]"},
        {"as": "viewport", "screenshot": None},
        {"as": "full", "screenshot": "shots/full.png", "full_page": True},
        {"as": "box", "screenshot": "shots/box-${ratio}.png",
         "selector": "#box"},
    ]))
    v = out["vars"]
    r = v["ratio"]
    scratch = Path(pctx.scratch_dir)
    assert Path(v["viewport"]).parent == scratch / "browser"
    assert Path(v["viewport"]).name.endswith("-screenshot.png")
    assert _png_size(v["viewport"]) == (v["view"][0] * r, v["view"][1] * r)
    assert v["full"] == str((scratch / "shots" / "full.png").resolve())
    assert _png_size(v["full"]) == (v["page"][0] * r, v["page"][1] * r)
    # The element 1500 px down the page, scrolled into view first.
    assert v["box"] == str((scratch / "shots" / f"box-{r}.png").resolve())
    assert _png_size(v["box"]) == (120 * r, 80 * r)


def test_an_existing_screenshot_path_is_refused_before_the_run(
        fixture_server, pctx):
    shots = Path(pctx.scratch_dir) / "shots"
    shots.mkdir()
    (shots / "a.png").write_bytes(b"old")
    r = _run(pctx, [{"goto": f"{fixture_server}/run_list.html"},
                    {"screenshot": "shots/a.png"}])
    assert isinstance(r, ToolError) and r.category == "validation"
    assert str(r) == (
        f"screenshot 'shots/a.png': {(shots / 'a.png').resolve()} already "
        "exists. Give each run of the step its own file with ${…} in the "
        "path, such as \"shots/${n}.png\", or set \"overwrite\": true on "
        "the step.")
    out, _ = _ok(_run(pctx, [{"goto": f"{fixture_server}/run_list.html"},
                             {"screenshot": "shots/a.png",
                              "overwrite": True}]))
    assert _png_size(shots / "a.png")


def test_a_failure_stops_the_run_and_keeps_what_was_collected(
        fixture_server, pctx):
    base = fixture_server
    text, partial = _failed(_run(pctx, [
        {"goto": f"{base}/run_list.html"},
        {"as": "links", "eval": "[...document.querySelectorAll('a.item')]"
                                ".map(a => a.href)"},
        {"for_each": "links", "as": "link", "steps": [
            {"goto": "${link}"},
            {"as": "title", "eval": "document.title"},
            {"name": "price", "as": "price", "wait_for": ".price",
             "timeout_seconds": 1},
            {"as": "after", "eval": "'after'"}]},
    ]))
    url2 = f"{base}/run_item.html?n=2"
    assert partial["error"] == {
        "step": "steps[2].steps[2]", "name": "price", "iteration": [1],
        "tab": "t1",
        "url": url2,
        "message": "the step exceeded its deadline (timeout_seconds=1): "
                   "selector '.price' not visible. Raise the step's "
                   "timeout_seconds to wait longer."}
    # The failing iteration keeps what it stored, null for the rest.
    assert partial["vars"] == {
        "links": [f"{base}/run_item.html?n={n}" for n in (1, 2, 3)],
        "title": ["Item 1", "Item 2"], "price": [True, None],
        "after": ["after", None],
        # The items up to the failing one (D53).
        "link": [f"{base}/run_item.html?n={n}" for n in (1, 2)]}
    assert partial["result"] is None
    assert text.split("\n")[2].startswith(
        f"browser_run stopped at steps[2].steps[2] (price), iteration [1], "
        f"on {url2}: ")


def test_continue_records_the_failure_and_nulls_the_iteration(
        fixture_server, pctx):
    base = fixture_server
    out, notes = _ok(_run(pctx, [
        {"goto": f"{base}/run_list.html"},
        {"for_each": [1, 2, 3], "as": "n", "on_error": "continue", "steps": [
            {"goto": f"{base}/run_item.html?n=" + "${n}"},
            {"as": "title", "eval": "document.title"},
            {"name": "price", "as": "price", "read": ".price",
             "timeout_seconds": 1}]},
        {"as": "summary", "eval": "vars.title.map((t, i) => "
                                  "[t, vars.price[i]])"},
    ], result="summary"))
    assert notes[-1] == "1 of 3 iterations failed; see errors."
    # M7: the failed iteration's title is null too, though it was stored.
    assert out["vars"]["title"] == ["Item 1", None, "Item 3"]
    assert out["vars"]["price"] == ["10", None, "30"]
    assert out["result"] == [["Item 1", "10"], [None, None],
                             ["Item 3", "30"]]
    assert out["errors"] == [{
        "step": "steps[1].steps[2]", "name": "price", "iteration": [1],
        "tab": "t1",
        "url": f"{base}/run_item.html?n=2",
        "message": "the step exceeded its deadline (timeout_seconds=1): "
                   "selector '.price' not found. Raise the step's "
                   "timeout_seconds to wait longer."}]


def test_loop_names_are_per_iteration_and_lists_after(fixture_server, pctx):
    """D46: inside the loop a name is this iteration's value, in ${…} and
    vars; lists holds the finished iterations; after the loop the name is
    the list. Nested loops give lists of lists."""
    base = fixture_server
    out, _ = _ok(_run(pctx, [
        {"goto": f"{base}/run_list.html"},
        {"for_each": [1, 3], "as": "n", "steps": [
            {"as": "link", "eval": "'run_item.html?n=' + vars.n"},
            {"goto": f"{base}/" + "${link}"},
            {"as": "seen", "eval": "[vars.link, lists.link]"},
            {"as": "words", "eval": "document.title.split(' ')"},
            {"for_each": "words", "as": "w", "steps": [
                {"as": "upper", "eval": "vars.w.toUpperCase()"}]}]},
    ]))
    assert out["vars"] == {
        "link": ["run_item.html?n=1", "run_item.html?n=3"],
        "seen": [["run_item.html?n=1", []],
                 ["run_item.html?n=3", ["run_item.html?n=1"]]],
        "words": [["Item", "1"], ["Item", "3"]],
        "upper": [["ITEM", "1"], ["ITEM", "3"]],
        # The item names after their loops (D53).
        "n": [1, 3], "w": [["Item", "1"], ["Item", "3"]]}


def test_a_name_not_set_in_this_iteration_fails_the_step(fixture_server,
                                                        pctx):
    _text, partial = _failed(_run(pctx, [
        {"goto": f"{fixture_server}/run_list.html"},
        {"for_each": [1, 2], "as": "n", "steps": [
            {"if": "vars.n === 1", "then": [{"as": "link", "eval": "'h1'"}]},
            {"as": "undefined_in_eval", "eval": "typeof vars.link"},
            {"click": "${link}"}]},
    ]))
    assert partial["error"]["message"] == "link is not set in this iteration"
    assert partial["error"]["iteration"] == [1]
    assert partial["vars"]["undefined_in_eval"] == ["string", "undefined"]


def test_a_goto_from_page_data_opens_only_http(fixture_server, pctx):
    base = fixture_server
    for bad in ("javascript:alert(1)", "file:///etc/hosts"):
        _text, partial = _failed(_run(pctx, [
            {"goto": f"{base}/run_list.html"},
            {"as": "link", "eval": json.dumps(bad)},
            {"goto": "${link}"}]))
        assert partial["error"]["message"] == (
            f"goto {bad!r} is not an http:// or https:// URL; it was not "
            "opened")
        assert partial["error"]["url"] == f"{base}/run_list.html"


def test_a_step_deadline_is_the_earlier_of_its_own_and_the_runs(
        fixture_server, pctx):
    _text, partial = _failed(_run(pctx, [
        {"goto": f"{fixture_server}/run_list.html"},
        {"name": "long", "sleep": 30, "timeout_seconds": 600}],
        timeout_seconds=4))
    assert partial["error"]["message"] == (
        "the run exceeded its deadline (timeout_seconds=4): the sleep of 30 "
        "s did not finish. Raise browser_run's timeout_seconds to wait "
        "longer.")
    assert partial["error"]["step"] == "steps[1]"


def test_the_run_deadline_ends_a_continue_loop_and_keeps_vars(
        fixture_server, pctx):
    """M4: the run's deadline is not a step failure a continue loop
    absorbs; the output still comes back, with what was collected."""
    _text, partial = _failed(_run(pctx, [
        {"goto": f"{fixture_server}/run_list.html"},
        {"for_each": [1, 2, 3, 4, 5], "as": "n", "on_error": "continue",
         "steps": [{"as": "got", "eval": "vars.n"},
                   {"name": "wait", "sleep": 1.5}]}],
        timeout_seconds=4))
    err = partial["error"]
    assert err["step"] == "steps[1].steps[1]" and err["name"] == "wait"
    assert err["message"].startswith(
        "the run exceeded its deadline (timeout_seconds=4): ")
    assert partial["errors"] == []
    got = partial["vars"]["got"]
    assert 2 <= len(got) <= 3 and got == list(range(1, len(got) + 1))


def test_a_container_timeout_bounds_its_steps(fixture_server, pctx):
    _text, partial = _failed(_run(pctx, [
        {"goto": f"{fixture_server}/run_list.html"},
        {"for_each": [1, 2, 3], "as": "n", "timeout_seconds": 1.5,
         "steps": [{"sleep": 1}]}]))
    assert partial["error"]["message"] == (
        "the step exceeded the deadline of steps[1] (timeout_seconds=1.5): "
        "the sleep of 1 s did not finish. Raise timeout_seconds on steps[1] "
        "to wait longer.")
    assert partial["error"]["iteration"] == [1]


def test_result_picks_a_variable(fixture_server, pctx):
    out, _ = _ok(_run(pctx, [
        {"goto": f"{fixture_server}/run_list.html"},
        {"as": "heading", "read": "h1"},
        {"for_each": [1, 2], "as": "n", "steps": [
            {"as": "double", "eval": "vars.n * 2"}]}], result="double"))
    assert out == {"result": [2, 4],
                   "vars": {"heading": "Products", "double": [2, 4],
                            "n": [1, 2]},
                   "errors": [], "notices": [], "error": None}


def test_literal_placeholders_and_list_substitution(fixture_server, pctx):
    out, _ = _ok(_run(pctx, [
        {"goto": f"{fixture_server}/search.html"},
        {"as": "who", "eval": "'shoes'"},
        {"for_each": ["red ${who}", "$${who}"], "as": "q", "steps": [
            {"type": "#q", "value": "${q}"},
            {"as": "value", "eval": "document.querySelector('#q').value"}]},
    ]))
    assert out["vars"]["value"] == ["red shoes", "${who}"]


def test_settle_notices_come_once_per_step(fixture_server, pctx):
    """§2.1: a settle step's limit is not hit silently; in a loop its
    notice is listed once, with the number of iterations it came in."""
    out, notes = _ok(_run(pctx, [
        {"goto": f"{fixture_server}/settle_infinite.html"},
        {"for_each": [1, 2], "as": "n", "steps": [
            {"settle": {"max_scrolls": 2, "idle_ms": 100}}]}]))
    assert notes == [
        "[No browser was running; started one with browser_open's "
        "defaults.]",
        "steps[1].steps[0]: [Settle stopped after 2 scrolls (max_scrolls) "
        "before reaching the bottom of the page. Raise settle.max_scrolls.] "
        "(in 2 iterations)"]
    # In the output object too, so they survive save_to and spill.
    assert out["notices"] == [{
        "step": "steps[1].steps[0]", "name": None,
        "notice": "[Settle stopped after 2 scrolls (max_scrolls) before "
                  "reaching the bottom of the page. Raise "
                  "settle.max_scrolls.]",
        "iterations": [[0], [1]]}]


# -- vars handover (D48, L2, L9) ----------------------------------------------

def test_the_handover_calls_no_page_function(fixture_server, pctx):
    """D48: vars reach the script as literals in the one evaluate call; a
    page that replaced JSON.parse and the array iterator sees nothing of
    them until the script itself touches the data. (The script runs in the
    page's world, so what it then does may be seen.)"""
    base = fixture_server
    out, _ = _ok(_run(pctx, [
        {"goto": f"{base}/run_list.html"},
        {"as": "secret", "eval": "({word: 'TOP' + '-SECRET', n: [1, 2]})"},
        {"goto": f"{base}/run_handover.html"},
        {"as": "used", "eval": "vars.secret.word.length + vars.secret.n[1]"},
        {"as": "seen", "eval": "window.__seen.filter(s => "
                               "s.includes('TOP' + '-SECRET')).length"},
    ]))
    assert out["vars"]["used"] == 12
    assert out["vars"]["seen"] == 0


def test_a_page_watching_the_global_object_sees_nothing(fixture_server,
                                                        pctx):
    """Review M3: nothing is put on the global object, so the spy page
    (which polls for the old symbol) finds nothing, and a page that holds
    that symbol does not break scripts that name vars."""
    base = fixture_server
    out, _ = _ok(_run(pctx, [
        {"goto": f"{base}/run_list.html"},
        {"as": "secret", "eval": "'TOP' + '-SECRET'"},
        {"goto": f"{base}/run_spy.html"},
        {"as": "first", "eval": "vars.secret.length"},
        {"as": "second", "eval": "vars.secret.length"},
        {"as": "spy", "eval": "[window.__stolen, window.__looks > 0]"},
        {"goto": f"{base}/run_block.html"},
        {"as": "blocked", "eval": "vars.secret"},
    ]))
    v = out["vars"]
    assert (v["first"], v["second"]) == (10, 10)
    assert v["spy"] == [None, True]
    assert v["blocked"] == "TOP-SECRET"


def test_a_proto_key_in_collected_data_stays_an_own_property(fixture_server,
                                                             pctx):
    out, _ = _ok(_run(pctx, [
        {"goto": f"{fixture_server}/run_list.html"},
        {"as": "data", "eval": "JSON.parse('{\"__proto__\": {\"a\": 1}, "
                               "\"b\": \"x\\u2028y\"}')"},
        {"as": "back", "eval": "[Object.keys(vars.data), "
                               "vars.data.__proto__.a, vars.data.b]"},
    ]))
    assert out["vars"]["data"] == {"__proto__": {"a": 1}, "b": "x y"}
    assert out["vars"]["back"] == [["__proto__", "b"], 1, "x y"]


def test_stack_columns_on_line_1_ignore_the_handover(fixture_server, pctx):
    """L2: as browser_eval reports them (one past the agent's column on
    line 1, from the wrapper's bracket), whether or not vars is named."""
    _text, partial = _failed(_run(pctx, [
        {"goto": f"{fixture_server}/run_list.html"},
        {"as": "x", "eval": "1"},
        {"eval": "vars; throw new Error('boom')"}]))
    message = partial["error"]["message"]
    assert message.startswith("eval failed: Error: boom\n"), message
    assert "<anonymous>:1:14" in message, message   # `new` is column 13


def test_a_script_may_declare_its_own_vars(fixture_server, pctx):
    """L9: the script's own declaration wins."""
    out, _ = _ok(_run(pctx, [
        {"goto": f"{fixture_server}/run_list.html"},
        {"as": "x", "eval": "1"},
        {"as": "with_var", "eval": "var vars = {x: 5}; vars.x"},
        {"as": "with_let", "eval": ["let vars = {x: 6};", "vars.x"]},
        {"as": "lists_too", "eval": "var lists = 7; [vars.x, lists]"},
    ]))
    assert out["vars"]["with_var"] == 5
    assert out["vars"]["with_let"] == 6
    assert out["vars"]["lists_too"] == [1, 7]


# -- container deadlines (review M1, L1) --------------------------------------

WAIT = "await new Promise(r => setTimeout(r, {ms})); {value}"


def _container_deadline(message, owner, seconds):
    assert message.startswith(
        f"the step exceeded the deadline of {owner} (timeout_seconds="
        f"{seconds}): "), message
    assert message.endswith(
        f"Raise timeout_seconds on {owner} to wait longer."), message


@pytest.mark.parametrize("on_error", ["stop", "continue"])
def test_a_container_deadline_ends_the_container(fixture_server, pctx,
                                                 on_error):
    """M1: the deadline of a for_each bounds evals that do not check it
    themselves, and its own on_error: continue does not absorb it."""
    _text, partial = _failed(_run(pctx, [
        {"goto": f"{fixture_server}/run_list.html"},
        {"for_each": list(range(20)), "as": "n", "timeout_seconds": 1,
         "on_error": on_error, "steps": [
             {"as": "got", "eval": WAIT.format(ms=200, value="vars.n")}]}]))
    _container_deadline(partial["error"]["message"], "steps[1]", 1)
    assert partial["errors"] == []
    got = partial["vars"]["got"]
    assert 3 <= len(got) <= 6, got


def test_an_if_deadline_bounds_its_branch(fixture_server, pctx):
    _text, partial = _failed(_run(pctx, [
        {"goto": f"{fixture_server}/run_list.html"},
        {"if": "true", "timeout_seconds": 1, "then": [
            {"eval": WAIT.format(ms=400, value="1")} for _ in range(6)]}]))
    _container_deadline(partial["error"]["message"], "steps[1]", 1)
    assert partial["error"]["step"].startswith("steps[1].then[")


def test_outside_its_container_the_deadline_is_an_ordinary_failure(
        fixture_server, pctx):
    """An outer continue loop records it; the container's own retries run
    it again."""
    flaky = ("const n = Number(sessionStorage.getItem('slow') || 0) + 1;"
             "sessionStorage.setItem('slow', String(n));"
             "if (n === 1) await new Promise(r => setTimeout(r, 1500)); n")
    out, notes = _ok(_run(pctx, [
        {"goto": f"{fixture_server}/run_list.html"},
        {"for_each": [1, 2], "as": "n", "on_error": "continue", "steps": [
            {"if": "true", "timeout_seconds": 1, "then": [
                {"eval": WAIT.format(ms=1500, value="1")}]},
            {"as": "after", "eval": "1"}]},
        {"if": "true", "timeout_seconds": 1, "retries": 1,
         "retry_delay_seconds": 0, "then": [{"as": "second", "eval": flaky}]},
    ]))
    assert notes[-1] == "2 of 2 iterations failed; see errors."
    assert [e["step"] for e in out["errors"]] == ["steps[1].steps[0].then[0]"] * 2
    for e in out["errors"]:
        _container_deadline(e["message"], "steps[1].steps[0]", 1)
    assert out["vars"] == {"after": [None, None], "second": 2, "n": [1, 2]}


def test_an_eval_step_gets_exactly_its_timeout(fixture_server, pctx):
    """L1: no extra second."""
    _text, partial = _failed(_run(pctx, [
        {"goto": f"{fixture_server}/run_list.html"},
        {"eval": WAIT.format(ms=1700, value="1"), "timeout_seconds": 1}]))
    assert partial["error"]["message"] == (
        "the step exceeded its deadline (timeout_seconds=1): the script did "
        "not finish. Raise the step's timeout_seconds to wait longer.")


# -- a browser that stops during a run (D49, review M4) -----------------------

LOST = re.compile(r"Chrome is no longer running \(exit code -?\d+\); the run "
                  r"stopped\. Call browser_open to start a browser again\.")


def _kill_chrome_after(seconds):
    import threading
    import zendriver_tools_state as state
    timer = threading.Timer(seconds, state.handle.kill)
    timer.start()
    return timer


def test_a_lost_browser_ends_a_continue_loop(fixture_server, pctx):
    import time
    assert isinstance(bt.browser_open(url=f"{fixture_server}/run_list.html"),
                      ToolSuccess)
    _kill_chrome_after(1.0)
    started = time.monotonic()
    _text, partial = _failed(_run(pctx, [
        {"for_each": list(range(100)), "as": "n", "on_error": "continue",
         "steps": [{"as": "got", "eval": "vars.n"}, {"sleep": 0.2}]}]))
    assert time.monotonic() - started < 5
    assert LOST.fullmatch(partial["error"]["message"]), partial["error"]
    assert partial["error"]["url"] is None
    # Never counted as failing iterations.
    assert partial["errors"] == [], json.dumps(partial["errors"])
    got = partial["vars"]["got"]
    assert got and got[:3] == [0, 1, 2]


def test_a_lost_browser_ends_a_long_sleep_at_once(fixture_server, pctx):
    import time
    assert isinstance(bt.browser_open(url=f"{fixture_server}/run_list.html"),
                      ToolSuccess)
    _kill_chrome_after(1.0)
    started = time.monotonic()
    text, partial = _failed(_run(pctx, [
        {"as": "x", "eval": "1"},
        {"name": "long", "sleep": 20}]))
    assert time.monotonic() - started < 5
    assert LOST.fullmatch(partial["error"]["message"]), partial["error"]
    assert partial["error"]["step"] == "steps[1]"
    assert partial["vars"] == {"x": 1}
    assert "browser_run stopped at steps[1] (long): Chrome is no longer " \
        "running" in text


def test_an_eval_that_stores_no_value_says_so(fixture_server, pctx):
    """Review L3: browser_eval's notice, in the run's notices with the
    step path, instead of a silent null."""
    out, notes = _ok(_run(pctx, [
        {"goto": f"{fixture_server}/run_list.html"},
        {"name": "plan", "as": "plan", "eval": "const x = [1, 2];"},
        {"eval": "const y = 1;"}]))
    notice = ("[The script's last statement has no value; end it with an "
              "expression to return one.]")
    assert out["vars"] == {"plan": None}
    assert out["notices"] == [{"step": "steps[1]", "name": "plan",
                               "notice": notice, "iterations": None}]
    assert notes[-1] == f"steps[1]: {notice}"


def test_a_literal_screenshot_path_in_a_loop_names_the_fix(fixture_server,
                                                          pctx):
    """Review L4: the second iteration finds the first one's file."""
    _text, partial = _failed(_run(pctx, [
        {"goto": f"{fixture_server}/run_list.html"},
        {"for_each": [1, 2], "as": "n", "steps": [
            {"as": "shot", "screenshot": "shots/page.png"}]}]))
    path = (Path(pctx.scratch_dir) / "shots" / "page.png").resolve()
    assert partial["error"]["iteration"] == [1]
    assert partial["error"]["message"] == (
        f"screenshot 'shots/page.png': {path} already exists. Give each run "
        "of the step its own file with ${…} in the path, such as "
        "\"shots/${n}.png\", or set \"overwrite\": true on the step.")
    assert partial["vars"]["shot"] == [str(path), None]


def test_a_relative_goto_from_page_data_follows_the_page(fixture_server,
                                                         pctx):
    """Review L5: an href attribute read off the page is resolved against
    the current page, as the browser would."""
    base = fixture_server
    out, _ = _ok(_run(pctx, [
        {"goto": f"{base}/run_list.html"},
        {"as": "links", "eval": "[...document.querySelectorAll('a.item')]"
                                ".map(a => a.getAttribute('href'))"},
        {"for_each": "links", "as": "link", "steps": [
            {"as": "page", "goto": "${link}"}]}]))
    assert out["vars"]["links"][0] == "run_item.html?n=1"
    assert out["vars"]["page"] == [f"{base}/run_item.html?n={n}"
                                   for n in (1, 2, 3)]


def test_until_sees_the_iteration_that_just_finished(fixture_server, pctx):
    """Review L6: in until, lists include the iteration that just ended,
    a failed one as null."""
    out, notes = _ok(_run(pctx, [
        {"goto": f"{fixture_server}/run_list.html"},
        {"repeat": [
            {"as": "n", "eval": "window.k = (window.k || 0) + 1"},
            {"eval": "if (vars.n === 2) throw new Error('two'); 1"}],
         "on_error": "continue", "until": "lists.n.length === 3"}]))
    assert out["vars"]["n"] == [1, None, 3]
    assert notes[-1] == "1 of 3 iterations failed; see errors."


@pytest.mark.parametrize("script, line", [
    # 2 categories x 3 items, continue on the inner loop: 6.
    ([{"for_each": ["a", "b"], "as": "cat", "steps": [
        {"for_each": [1, 2, 3], "as": "n", "on_error": "continue", "steps": [
            {"eval": "if (vars.n === 2) throw new Error('x'); 1"}]}]}],
     "2 of 6 iterations failed; see errors."),
    # 2 outer continue iterations with 2 inner (stop) each: 2.
    ([{"for_each": [1, 2], "as": "cat", "on_error": "continue", "steps": [
        {"for_each": [1, 2], "as": "n", "steps": [
            {"eval": "if (vars.cat === 2) throw new Error('x'); 1"}]}]}],
     "1 of 2 iterations failed; see errors."),
    # A repeat that ran once after two retried attempts: 1.
    ([{"repeat": [{"eval": "throw new Error('x')"}], "on_error": "continue",
       "retries": 2, "retry_delay_seconds": 0,
       "until": "const k = Number(sessionStorage.getItem('u') || 0) + 1;"
                "sessionStorage.setItem('u', String(k));"
                "if (k < 3) throw new Error('not yet'); true"}],
     "1 of 1 iteration failed; see errors."),
])
def test_the_count_line_counts_continue_iterations(fixture_server, pctx,
                                                   script, line):
    """Review L7: M counts only the iterations of loops under on_error
    continue, and not those of retried attempts."""
    _out, notes = _ok(_run(pctx, [
        {"goto": f"{fixture_server}/run_list.html"},
        {"eval": "sessionStorage.clear()"}] + script))
    assert notes[-1] == line


def test_a_name_set_in_some_iterations_is_null_in_the_others(fixture_server,
                                                             pctx):
    """D46: no carry-over; an iteration that does not set a name reads it
    as unset, and its index in the list is null."""
    out, _ = _ok(_run(pctx, [
        {"goto": f"{fixture_server}/run_list.html"},
        {"for_each": [1, 2, 3], "as": "n", "steps": [
            {"as": "before", "eval": "[typeof vars.extra, lists.extra]"},
            {"if": "vars.n === 2", "then": [{"as": "extra", "eval": "true"}]}]},
    ]))
    assert out["vars"] == {
        "before": [["undefined", []], ["undefined", [None]],
                   ["undefined", [None, True]]],
        "extra": [None, True, None], "n": [1, 2, 3]}


def test_a_retried_loop_starts_again_without_its_old_values(fixture_server,
                                                            pctx):
    """D47: retries on a for_each run every iteration again; nothing of the
    failed attempt is seen or kept."""
    fail_once = ("const k = Number(sessionStorage.getItem('r') || 0) + 1;"
                 "sessionStorage.setItem('r', String(k));"
                 "if (k === 1) throw new Error('first attempt'); k")
    out, notes = _ok(_run(pctx, [
        {"goto": f"{fixture_server}/run_list.html"},
        {"eval": "sessionStorage.clear()"},
        {"for_each": [1, 2], "as": "n", "retries": 1,
         "retry_delay_seconds": 0, "steps": [
             {"as": "seen", "eval": "[typeof vars.row, lists.row.length]"},
             {"as": "row", "eval": "vars.n * 10"},
             {"if": "vars.n === 2", "then": [{"eval": fail_once}]}]},
    ]))
    assert out["vars"] == {"seen": [["undefined", 0], ["undefined", 1]],
                           "row": [10, 20], "n": [1, 2]}
    assert out["errors"] == []
    assert not any("iterations failed" in n for n in notes), notes


def test_an_eval_cut_off_by_a_navigation_gives_a_short_error(fixture_server,
                                                             pctx):
    """Review N2: the driver's message alone, not its command and params,
    which hold the script and every stored value."""
    nav = ("vars.big.length; location.href = 'run_item.html?n=2'; "
           "await new Promise(r => setTimeout(r, 3000)); 1")
    text, partial = _failed(_run(pctx, [
        {"goto": f"{fixture_server}/run_list.html"},
        {"as": "big", "eval": "'x'.repeat(200000)"},
        {"eval": nav}]))
    message = partial["error"]["message"]
    assert message == "eval failed: Inspected target navigated or closed"
    assert len(text) < 2000, len(text)
    r = bt.browser_eval(script="location.href = 'run_item.html?n=3'; "
                               "await new Promise(r => setTimeout(r, 3000))")
    assert isinstance(r, ToolError), r
    assert str(r) == "eval failed: Inspected target navigated or closed"


def test_the_skills_paging_example_reads_every_page(fixture_server, pctx):
    """Review N3: the skill's repeat form, on three linked item pages, reads
    the last page too."""
    out, _ = _ok(_run(pctx, [
        {"goto": f"{fixture_server}/run_item.html?n=1"},
        {"as": "pages", "repeat": [
            {"as": "rows", "eval": "document.querySelector('#name')"
                                   ".textContent"},
            {"as": "more", "eval": "!!document.querySelector('a.next')"},
            {"if": "vars.more", "then": [{"click": "a.next"}]}],
         "until": "!vars.more"}]))
    assert out["vars"] == {"pages": 3,
                           "rows": ["Item 1", "Item 2", "Item 3"],
                           "more": [True, True, False]}


@pytest.mark.parametrize("failing", [
    {"press": "${key}"},                            # not a key name
    {"screenshot": "../${key}.png"},                # leaves its folder
    {"eval": "location.href = 'run_item.html?n=1';"
             "await new Promise(r => setTimeout(r, 3000))"},   # Chrome's answer
])
def test_a_failure_with_chrome_running_does_not_wait(fixture_server, pctx,
                                                     failing):
    """Review N4: only a lost connection waits for Chrome's exit to show."""
    import time
    started = time.monotonic()
    out, notes = _ok(_run(pctx, [
        {"goto": f"{fixture_server}/run_list.html"},
        {"as": "key", "eval": "'NoSuchKey'"},
        {"for_each": [1, 2, 3, 4, 5], "as": "n", "on_error": "continue",
         "steps": [failing]}]))
    assert notes[-1] == "5 of 5 iterations failed; see errors."
    assert time.monotonic() - started < 3, out["errors"]
