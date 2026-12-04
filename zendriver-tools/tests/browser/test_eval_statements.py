"""F5 / AC-9: statements in browser_eval (spec §7). One script parameter:
an expression or statements whose last expression is the result, top-level
await, run exactly once, a fresh block scope every call."""
import json

import pytest

import browser_tools as bt
import zendriver_tools_state as state
from ayder_cli.core.result import ToolError, ToolSuccess
from zendriver_tools_format import untrusted_line

pytestmark = pytest.mark.browser

NO_VALUE = ("[The script's last statement has no value; end it with an "
            "expression to return one.]")


@pytest.fixture(params=[True, False], ids=["capture-on", "capture-off"])
def page(fixture_server, request):
    """Every test runs with console capture on and off: the Runtime domain
    is enabled only while capture is on (D25), and the loopback fixtures
    would otherwise always run with it on (advice 2, F2)."""
    url = fixture_server + "/eval.html"
    assert isinstance(bt.browser_open(url=url, console=request.param),
                      ToolSuccess)
    assert state.console_capture is request.param
    return url


def _js(expr):
    async def work(ctx):
        return await state.tab.evaluate(expr)
    return state.run_call(work, timeout_s=10)


def _ok(script):
    r = bt.browser_eval(script=script)
    assert isinstance(r, ToolSuccess), (script, r)
    return str(r).split("\n", 1)[1]


def _fails(script):
    r = bt.browser_eval(script=script)
    assert isinstance(r, ToolError), (script, r)
    assert r.category == "execution"
    return str(r)


def test_statements_with_const_and_top_level_await(page):
    assert _ok("const a = await Promise.resolve(5);\nconst b = 2;\na * b") == "10"
    assert _ok("const r = await fetch(location.href);\nr.status") == "200"


def test_promise_rejection_and_thenable_as_the_last_value(page):
    assert _ok("Promise.resolve(42)") == "42"
    assert _ok("const p = Promise.resolve({a: [1]});\np") == '{"a":[1]}'
    msg = _fails("const e = new Error('rej-marker');\nPromise.reject(e)")
    assert msg.startswith("eval failed: ") and "rej-marker" in msg
    assert _ok("({then(r) { r(7) }})") == "7"
    assert _ok("Promise.resolve(window)") == '"Window"'


@pytest.mark.parametrize("script, expected", [
    ("42", "42"), ("1.5", "1.5"), ("'ş\\n'", '"ş\\n"'), ("true", "true"),
    ("null", "null"), ("NaN", "null"), ("-Infinity", "null"), ("-0", "0"),
    ("10n", '"10n"'), ("Promise.resolve(10n)", '"10n"'),
])
def test_primitives(page, script, expected):
    assert _ok(script) == expected


def test_fresh_scope_every_call(page):
    assert _ok("const x = 1; x") == "1"
    assert _ok("const x = 1; x") == "1"           # no redeclaration error
    assert _ok("let pageVar = 'block'; pageVar") == '"block"'
    assert _ok("const pageFn = 2; pageFn") == "2"
    assert _js("[pageVar, pageFn()]") == ["page", "page-fn"]   # page intact


def test_leading_brace_is_an_object_literal_when_it_is_one(page):
    assert _ok("{a: 1}") == '{"a":1}'
    assert _ok("{a: await Promise.resolve(1)}") == '{"a":1}'
    assert _ok("{a: 1} // trailing comment") == '{"a":1}'
    assert _ok("{ const a = 3; a }") == "3"         # a block, not an object


def test_runs_exactly_once_even_when_it_throws(page):
    msg = _fails("window.__n++;\nthrow new Error('boom')")
    assert "boom" in msg
    assert _js("window.__n") == 1


def test_no_value_returns_null_with_the_notice(page):
    r = bt.browser_eval(script="const x = 1;")
    assert isinstance(r, ToolSuccess), r
    assert str(r).split("\n") == [untrusted_line(page), NO_VALUE, "null"]
    r = bt.browser_eval(script="void 0")
    assert str(r).split("\n")[1:] == [NO_VALUE, "null"]


@pytest.mark.parametrize("script, expected", [
    ("window", "Window"),
    ("document.body", "HTMLBodyElement body"),
    ("document.getElementById('out')", "HTMLDivElement div#out"),
    ("document.querySelector('iframe').contentDocument.body",
     "HTMLBodyElement body#inner"),               # a node from another realm
    ("document", "HTMLDocument #document"),
    ("() => 1", "() =>"),
    ("(a, {b} = {}) => a", "(a, {b} = {}) =>"),
    ("(function f(a, b) { return a })", "function f(a, b)"),
    ("(async function g() {})", "async function g()"),
    ("Symbol('x')", "Symbol(x)"),
    ("const o = {}; o.self = o; o", "Object"),
])
def test_top_level_values_json_cannot_hold_are_described(page, script, expected):
    assert json.loads(_ok(script)) == expected


def test_long_descriptions_come_back_whole(page):
    """Step 1.11b: no 200-character cut; max_chars, spill and save_to
    bound the whole output."""
    long_fn = "(function " + "f" * 300 + "(a, b) {})"
    assert json.loads(_ok(long_fn)) == "function " + "f" * 300 + "(a, b)"


def test_nested_values_are_serialised_as_json_stringify_does(page):
    assert _ok("({a: 1, f: () => 1, s: Symbol('q')})") == '{"a":1}'
    assert _ok("[() => 1, document.body]") == "[null,{}]"


def test_a_bare_function_declaration_has_no_value(page):
    """Step 1.1 note 1: a declaration, unlike (function f…), has no value;
    it becomes a page global like var (M3)."""
    r = bt.browser_eval(script="function declared(a, b) { return a }")
    assert str(r).split("\n")[1:] == [NO_VALUE, "null"]
    assert _js("typeof window.declared") == "function"


def test_syntax_errors_name_the_statement_form_line_and_column(page):
    assert _fails("const a = 1;\nconst b = ;\na") == (
        "eval failed: SyntaxError (read as statements, line 2, column 11): "
        "Unexpected token ';'")
    assert _fails("const = 1") == (
        "eval failed: SyntaxError (read as statements, line 1, column 7): "
        "Unexpected token '='")


def test_top_level_return_is_a_syntax_error_and_nothing_runs(page):
    assert _fails("window.__n++;\nreturn 1;") == (
        "eval failed: SyntaxError (read as statements, line 2, column 1): "
        "Illegal return statement")
    assert _js("window.__n") == 0


def test_brackets_that_close_the_script_early_run_nothing(page):
    msg = _fails("}); window.__n++; (() => {")
    assert msg.startswith("eval failed: SyntaxError (read as statements")
    assert _js("window.__n") == 0


def test_statements_work_with_console_capture_off(fixture_server):
    """The compile check needs no Runtime domain, which is enabled only for
    console capture (D25)."""
    assert isinstance(bt.browser_open(url=fixture_server + "/eval.html",
                                      console=False), ToolSuccess)
    assert state.console_capture is False
    assert _ok("const a = await Promise.resolve(2);\na + 1") == "3"
    assert _ok("{a: 1}") == '{"a":1}'
    assert "line 2, column 11" in _fails("const a = 1;\nconst b = ;\na")


@pytest.mark.parametrize("script, start", [
    ("JSON.parse('{')", "eval failed: SyntaxError: "),
    ("throw new SyntaxError('thrown-x')", "eval failed: SyntaxError: thrown-x"),
    ("new RegExp('(')", "eval failed: SyntaxError: Invalid regular expression"),
    ("const r = await fetch(location.href);\nawait r.json()",
     "eval failed: SyntaxError: "),
    ("null.x", "eval failed: TypeError: "),
])
def test_runtime_errors_are_never_read_as_syntax_errors(page, script, start):
    """Advice 2, F1: a SyntaxError raised while the script runs (with or
    without a stack trace) is a runtime error, never "read as …"."""
    _js("window.__n = 0")
    msg = _fails("window.__n++;\n" + script)
    assert "read as" not in msg, msg
    assert msg.startswith(start), msg
    assert _js("window.__n") == 1                  # it ran, once


def test_runtime_error_stack_names_the_agents_line(page):
    """D45: the agent's script starts on the wrapper's first line, so the
    stack's line numbers are the agent's, with no script name."""
    msg = _fails("const a = 1;\nthrow new Error('boom')")
    assert "<anonymous>:2:7" in msg, msg          # column of `new Error`
    # On line 1 the wrapper's opening bracket comes first, so a stack's
    # column there is one higher than in the agent's text (review M1).
    msg = _fails("throw new Error('first')")
    assert "<anonymous>:1:8" in msg, msg
    assert "browser_eval" not in msg


def test_a_page_function_sees_no_plugin_name_in_its_stack(page):
    """Review M1 (D45): a named script is an automation marker that any
    page function the agent calls could read from new Error().stack."""
    _js("window.who = function who() { return new Error().stack; }")
    stack = json.loads(_ok("who()"))
    assert "at who" in stack or "at window.who" in stack, stack
    for marker in ("browser_eval", "sourceURL", "zendriver", "ayder"):
        assert marker not in stack, stack
    stack = json.loads(_ok("const s = who();\ns"))
    assert "browser_eval" not in stack, stack


def test_script_ending_in_a_line_comment(page):
    assert _ok("1 + 1 // done") == "2"
    assert _ok("const a = 2;\na * 3 // six") == "6"


def test_var_and_function_declarations_become_page_globals(page):
    """M3, documented behaviour: only const, let and class are scoped."""
    assert _ok("var leakedVar = 1;\nfunction leakedFn() { return 2 }\n3") == "3"
    assert _js("[typeof window.leakedVar, typeof window.leakedFn]") == \
        ["number", "function"]
    _ok("var pageVar = 'agent';")
    assert _js("pageVar") == "agent"


def test_eval_runs_on_a_csp_page_that_blocks_eval(fixture_server):
    assert isinstance(bt.browser_open(url=fixture_server + "/csp.html"),
                      ToolSuccess)
    assert _js("window.__evalBlocked") == "EvalError"   # the CSP is active
    assert _ok("window.__n++;\n({a: await Promise.resolve(1)})") == '{"a":1}'
    assert _js("window.__n") == 1
