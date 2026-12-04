"""F2 (spec §4.4, M8, U6, AC-5, AC-6): browser_run checks the whole script
before anything runs, and reports every problem in one error, one line per
problem with its step path and name."""
import pytest

import zendriver_tools_runner as zr


def _problems(script):
    with pytest.raises(zr.ScriptInvalid) as e:
        zr.validate(script)
    return str(e.value).split("\n")[1:]


def _ok(script):
    return zr.validate(script)


def test_one_error_lists_every_problem_with_path_and_name():
    lines = _problems({"steps": [
        {"goto": "https://example.com/"},
        {"name": "extract-products", "waitfor": ".product"},
        {"for_each": [1, 2], "as": "n", "steps": [
            {"name": "inner", "clik": "a"},
            {"click": "a", "goto": "https://example.com/"}]},
    ]})
    assert lines == [
        'steps[1] (extract-products): unknown action "waitfor"; did you '
        'mean wait_for?',
        'steps[2].steps[0] (inner): unknown action "clik"; did you mean '
        'click?',
        "steps[2].steps[1]: two or more actions in one step: click, goto",
    ]


def test_the_header_counts_the_problems():
    with pytest.raises(zr.ScriptInvalid) as e:
        zr.validate({"steps": [{"sleep": -1}]})
    assert str(e.value) == ("the script is not valid (1 problem):\n"
                            "steps[0]: sleep must be a number of seconds, 0 "
                            "or more")


@pytest.mark.parametrize("step, message", [
    ({}, "no action; a step needs one of: goto, wait_for, eval, read, click, "
         "type, press, settle, webmcp_call, for_each, if, repeat, sleep, "
         "webmcp_list, screenshot"),
    ({"goto": "https://a.example/", "selector": "x"},
     'unknown key "selector" for goto'),
    ({"click": "a", "colour": 1}, 'unknown key "colour" for click'),
    ({"goto": 5}, "goto must be a non-empty string"),
    ({"goto": "ftp://a.example/"},
     "goto must be an http:// or https:// URL, or about:blank"),
    ({"goto": "javascript:alert(1)"},
     "goto must be an http:// or https:// URL, or about:blank"),
    ({"click": "a", "timeout_seconds": 0.5},
     "timeout_seconds must be a number of 1 or more (default 30, no upper "
     "limit)"),
    ({"click": "a", "retries": -1},
     "retries must be an integer of 0 or more (default 0)"),
    ({"click": "a", "retry_delay_seconds": -1},
     "retry_delay_seconds must be a number of 0 or more (default 1)"),
    ({"click": "a", "navigation_start_seconds": -0.1},
     "navigation_start_seconds must be a number of 0 or more (default 0.3)"),
    ({"eval": "1", "navigation_start_seconds": 1},
     'unknown key "navigation_start_seconds" for eval'),
    ({"sleep": "1"}, "sleep must be a number of seconds, 0 or more"),
    ({"repeat": [{"sleep": 0}], "until": "true", "max_iterations": 0},
     "max_iterations must be an integer of 1 or more (default 100)"),
    ({"for_each": [1], "as": "x", "steps": [{"sleep": 0}],
      "on_error": "skip"}, 'on_error must be "stop" or "continue"'),
    ({"for_each": [1], "steps": [{"sleep": 0}]},
     "for_each needs as, the name of the current item"),
    ({"for_each": [1], "as": "x"}, "for_each needs steps"),
    ({"for_each": {"a": 1}, "as": "x", "steps": [{"sleep": 0}]},
     "for_each must be a variable name or property path, or a list"),
    ({"if": "true"}, "if needs then"),
    ({"repeat": [{"sleep": 0}]}, "repeat needs until"),
    ({"eval": 5}, "eval must be a script: a string, or an array of lines"),
    ({"type": "#q"}, "value is required and must be a string"),
    ({"type": "#q", "value": "x", "submit": "yes"},
     "submit must be true or false"),
    ({"press": "Entr"}, "unknown key 'Entr'; closest: Enter"),
    ({"press": "a", "modifiers": ["Hyper"]}, "unknown modifier 'Hyper'"),
    ({"settle": False}, "settle must be true or an options object"),
    ({"settle": "false"}, "settle must be true or an options object"),
    ({"switch_tab": "newset"}, 'switch_tab must be "newest", "opener" or '
     'a tab id such as "t3"; did you mean "newest"?'),
    ({"switch_tab": "3"}, 'switch_tab must be "newest", "opener" or a tab '
     'id such as "t3"'),
    ({"switch_tab": ""}, "switch_tab must be a non-empty string"),
    ({"switch_tab": "opener", "navigation_start_seconds": 1},
     'unknown key "navigation_start_seconds" for switch_tab'),
    ({"settle": None}, "settle must be true or an options object"),
    ({"settle": "yes"}, "settle must be true, false or an object with any "
     "of: max_scrolls, idle_ms, max_wait_per_scroll_seconds, "
     'image_wait_seconds, selector; got the string "yes"'),
    ({"settle": {"scrolls": 3}}, "unknown settle option 'scrolls'"),
    ({"webmcp_call": "search", "arguments": [1]},
     "arguments must be a JSON object"),
    ({"webmcp_list": "yes"}, "webmcp_list must be true"),
    ({"screenshot": None, "full_page": True, "selector": "#a"},
     "full_page and selector cannot be combined"),
    ({"click": "a", "as": "1st"},
     "as must be a plain identifier (letters, digits and _, not starting "
     "with a digit)"),
    ({"click": "a", "as": "a.b"},
     "as must be a plain identifier (letters, digits and _, not starting "
     "with a digit)"),
    ({"goto": "${item url}"},
     "goto: ${item url} is not a variable name or property path (such as "
     "item.url or plan.selected[0].url)"),
])
def test_step_problems(step, message):
    lines = _problems({"steps": [step]})
    assert len(lines) == 1, lines
    assert lines[0].startswith("steps[0]: " + message), lines


@pytest.mark.parametrize("script, message", [
    ({}, "script: steps is required"),
    ({"steps": []}, "steps: has no steps"),
    ({"steps": [{"sleep": 0}], "max_nesting": 0},
     "max_nesting: must be an integer of 1 or more (default 3)"),
    ({"steps": [{"sleep": 0}], "results": "x"},
     'script: unknown key "results" (the keys are steps, result, '
     'max_nesting)'),
    ({"steps": [{"sleep": 0, "as": "a"}], "result": "b"},
     'result: result "b" names no step\'s as'),
])
def test_script_problems(script, message):
    assert _problems(script) == [message]


def _nest(levels, inner):
    step = inner
    for _ in range(levels):
        step = {"for_each": [1], "as": f"i{_}", "steps": [step]}
    return step


def test_nesting_deeper_than_max_nesting_names_the_limit():
    lines = _problems({"steps": [_nest(4, {"sleep": 0})]})
    assert lines == [
        'steps[0].steps[0].steps[0].steps[0]: nesting is 4 levels; '
        'max_nesting is 3. Set "max_nesting" at the top of the script to '
        'allow more.']
    _ok({"steps": [_nest(3, {"sleep": 0})]})


def test_max_nesting_raises_the_limit():
    _ok({"steps": [_nest(5, {"sleep": 0})], "max_nesting": 5})
    lines = _problems({"steps": [_nest(6, {"sleep": 0})], "max_nesting": 5})
    assert "nesting is 6 levels; max_nesting is 5" in lines[0]


def test_if_and_repeat_count_as_nesting():
    deep = {"if": "true", "then": [
        {"repeat": [{"if": "1", "then": [
            {"for_each": [1], "as": "x", "steps": [{"sleep": 0}]}]}],
         "until": "true"}]}
    lines = _problems({"steps": [deep]})
    assert lines[0].startswith(
        "steps[0].then[0].repeat[0].then[0]: nesting is 4 levels")


def test_run_variable_in_eval_text_points_to_vars():
    lines = _problems({"steps": [
        {"as": "plan", "eval": "1"},
        {"name": "uses", "eval": ["const u = '${plan.url}';", "u"]},
    ]})
    assert lines == [
        "steps[1] (uses): eval: ${plan…} is text substitution; use vars.plan "
        "inside eval scripts, or rename the script's own variable"]


def test_template_literals_in_eval_are_left_alone():
    _ok({"steps": [{"eval": "[...document.links].map(a => `${a.href}`)"}]})


def test_eval_lines_are_joined():
    script = _ok({"steps": [
        {"eval": ["const a = 1;", "a + 1"]},
        {"if": ["const b = 2;", "b > 1"], "then": [
            {"repeat": [{"sleep": 0}], "until": ["true"]}]},
    ]})
    assert script["steps"][0]["eval"] == "const a = 1;\na + 1"
    assert script["steps"][1]["if"] == "const b = 2;\nb > 1"
    assert script["steps"][1]["then"][0]["until"] == "true"


def test_the_spec_example_is_valid():
    _ok({"steps": [
        {"goto": "https://www.bim.com.tr/Categories/680/afisler.aspx"},
        {"name": "plan", "as": "plan", "eval": [
            "const links = [...document.querySelectorAll('.campaign a')];",
            "({selected: links.map(a => ({label: a.innerText, url: a.href}))})"
        ]},
        {"for_each": "plan.selected", "as": "campaign", "on_error": "continue",
         "steps": [
             {"goto": "${campaign.url}"},
             {"wait_for": ".product", "timeout_seconds": 15},
             {"settle": True},
             {"name": "extract-products", "as": "products", "eval": [
                 "const items = [...document.querySelectorAll('.product')];",
                 "items.map(p => ({name: p.querySelector('.title')?.innerText, "
                 "img: p.querySelector('img')?.getAttribute('xsrc')}))"]}]},
        {"as": "result", "eval": "({generatedAt: new Date().toISOString(), "
                                 "campaigns: vars.plan.selected, products: "
                                 "vars.products})"}],
        "result": "result"})


def test_every_step_kind_is_accepted():
    _ok({"steps": [
        {"goto": "about:blank"},
        {"wait_for": "#a", "timeout_seconds": 60, "retries": 2,
         "retry_delay_seconds": 0.5},
        {"read": None, "as": "text"},
        {"read": "#a"},
        {"click": "a.next", "navigation_start_seconds": 1},
        {"type": "#q", "value": "${text}", "submit": True},
        {"press": "Enter", "selector": "#q", "modifiers": ["Shift"],
         "commands": []},
        {"settle": {"max_scrolls": 5, "selector": "#panel"}},
        {"webmcp_call": "search", "arguments": {"q": "${text}"},
         "frame_id": "F1"},
        {"webmcp_list": True, "as": "tools"},
        {"sleep": 0.5},
        {"screenshot": None},
        {"screenshot": "shots/a.png", "full_page": True, "overwrite": True},
        {"screenshot": "shots/b.png", "selector": "#a"},
        {"repeat": [{"click": "a.more"}], "until": "!document.querySelector("
         "'a.more')", "max_iterations": 500, "on_error": "continue"},
        {"if": "vars.text.length > 0", "then": [{"sleep": 0}],
         "else": [{"sleep": 0}]},
    ]})


def test_a_loop_item_may_be_the_result():
    """D53: after its loop, the item name is the list of its items."""
    _ok({"steps": [
        {"for_each": [1], "as": "n", "steps": [{"sleep": 0}]}],
        "result": "n"})


def test_a_loop_item_read_after_its_loop_is_allowed_before_is_refused():
    """D53: ${c} and a for_each source may name the item after its loop;
    read before the loop runs, it is refused."""
    _ok({"steps": [
        {"for_each": ["a", "b"], "as": "c", "steps": [{"sleep": 0}]},
        {"goto": "https://a/${c[0]}"},
        {"for_each": "c", "as": "again", "steps": [{"sleep": 0}]}],
        "result": "again"})
    assert _problems({"steps": [
        {"goto": "https://a/${c[0]}"},
        {"for_each": ["a"], "as": "c", "steps": [{"sleep": 0}]}]}) == [
        "steps[0]: goto: ${c[0]}: c is the item of a loop that has not run "
        'yet here; move this step after the for_each with as "c"']


def test_the_runner_imports_nothing_from_ayder():
    """AC-6, S-2: the runner core stays usable without ayder, so a
    standalone runner remains possible. The import runs with ayder_cli made
    unimportable; it must succeed and validate a script."""
    import subprocess
    import sys
    from pathlib import Path
    plugin = Path(__file__).resolve().parents[2]
    code = ("import sys\n"
            "class Block:\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name == 'ayder_cli' or name.startswith('ayder_cli.'):\n"
            "            raise ImportError('ayder_cli is blocked')\n"
            "sys.meta_path.insert(0, Block())\n"
            "import zendriver_tools_runner as zr\n"
            "zr.validate({'steps': [{'goto': 'https://example.com/'}]})\n"
            "print('ok')\n")
    out = subprocess.run([sys.executable, "-c", code], cwd=plugin,
                         capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "ok", out.stderr


# -- naming rules (D46, D47) ---------------------------------------------------

def test_a_name_set_again_within_its_home_is_allowed():
    """D47: twice at the top level, twice in one loop body, in then and
    else, and in an if and later outside it; the last value counts."""
    _ok({"steps": [
        {"as": "title", "eval": "1"},
        {"as": "title", "eval": "2"},
        {"if": "true",
         "then": [{"as": "price", "read": ".sale"}],
         "else": [{"if": "false",
                   "then": [{"as": "price", "read": ".regular"}],
                   "else": [{"as": "price", "eval": "null"}]}]},
        {"as": "price", "eval": "3"},
        {"for_each": [1, 2], "as": "n", "steps": [
            {"as": "row", "eval": "1"},
            {"if": "true", "then": [{"as": "row", "eval": "2"}]},
            {"as": "row", "eval": "3"}]}],
        "result": "price"})


def test_sibling_loops_may_share_an_item_name():
    _ok({"steps": [
        {"for_each": [1], "as": "n", "steps": [{"sleep": 0}]},
        {"for_each": [2], "as": "n", "steps": [{"goto": "https://a/${n}"}]}]})


def test_a_name_in_two_homes_is_refused():
    lines = _problems({"steps": [
        {"as": "title", "eval": "1"},
        {"for_each": [1], "as": "a", "steps": [
            {"as": "title", "eval": "2"},
            {"as": "row", "eval": "1"},
            {"repeat": [{"as": "row", "eval": "2"}], "until": "true"}]},
        {"for_each": [1], "as": "b", "steps": [{"as": "cell", "eval": "1"}]},
        {"for_each": [1], "as": "c", "steps": [{"as": "cell", "eval": "2"}]},
    ]})
    assert lines == [
        'steps[1].steps[0]: as "title" is used both inside and outside a '
        'loop; use another name',
        'steps[1].steps[2].repeat[0]: as "row" is used in two different '
        'loops; use another name',
        'steps[3].steps[0]: as "cell" is used in two different loops; use '
        'another name']


def test_item_names_may_not_collide():
    lines = _problems({"steps": [
        {"as": "page", "eval": "1"},
        {"for_each": [1], "as": "page", "steps": [{"sleep": 0}]},
        {"for_each": [1], "as": "n", "steps": [
            {"if": "true", "then": [
                {"for_each": [1], "as": "n", "steps": [{"sleep": 0}]}]}]},
    ]})
    assert lines == [
        'steps[1]: as "page" names this loop\'s item and another step\'s '
        'result; use another name',
        'steps[2].steps[0].then[0]: as "n" names the item of a loop inside a '
        'loop with the same item name; use another name']


# -- known names (D47, M1) -----------------------------------------------------

def test_names_read_must_be_set_by_some_step_or_an_enclosing_loop():
    lines = _problems({"steps": [
        {"as": "plan", "eval": "1"},
        {"for_each": "plans.selected", "as": "c", "steps": [
            {"goto": "${c.url}"},
            {"for_each": "c.links", "as": "link", "steps": [
                {"click": "a[href='${link}']"}]},
            {"webmcp_call": "search", "arguments": {"q": ["${querry}"]}}]},
        {"goto": "${c.url}"},       # after its loop: the item list (D53)
        {"screenshot": "shots/${shot}.png"},
        {"settle": {"selector": "#${panel}"}},
        {"for_each": ["${plan.first}", {"u": "${nope}"}], "as": "x",
         "steps": [{"sleep": 0}]},
    ]})
    assert lines == [
        'steps[1]: for_each "plans.selected": plans is not the as name of '
        'any step or loop',
        "steps[1].steps[2]: arguments: ${querry}: querry is not the as name "
        "of any step or loop",
        "steps[3]: screenshot: ${shot}: shot is not the as name of any step "
        "or loop",
        "steps[4]: settle.selector: ${panel}: panel is not the as name of any "
        "step or loop",
        "steps[5]: for_each: ${nope}: nope is not the as name of any step or "
        "loop"]


def test_a_literal_placeholder_is_written_with_two_dollars():
    """D47, L2: $${ is a literal ${, never a variable."""
    _ok({"steps": [{"type": "#q", "value": "echo $${HOME dir} $${x}"}]})


# -- every problem in one error (D47, L3, L4) ----------------------------------

def test_steps_below_too_deep_nesting_are_still_checked():
    lines = _problems({"steps": [_nest(4, {"as": "deep", "clik": "a"})],
                       "result": "deep"})
    assert lines == [
        'steps[0].steps[0].steps[0].steps[0]: nesting is 4 levels; '
        'max_nesting is 3. Set "max_nesting" at the top of the script to '
        'allow more.',
        'steps[0].steps[0].steps[0].steps[0].steps[0]: unknown action '
        '"clik"; did you mean click?']


def test_an_unknown_key_names_the_closest_key():
    assert _problems({"steps": [{"waitfor": ".x", "timeout": 5}]}) == [
        'steps[0]: unknown action "waitfor"; did you mean wait_for?',
        'steps[0]: unknown key "timeout"; did you mean timeout_seconds?']
    assert _problems({"steps": [{"click": "a", "timeout": 5}]}) == [
        'steps[0]: unknown key "timeout" for click; did you mean '
        'timeout_seconds?']


# -- script order (review L8) -------------------------------------------------

def test_a_name_read_before_any_step_sets_it_is_refused():
    assert _problems({"steps": [
        {"goto": "https://example.com/"},
        {"click": "${sel}"},
        {"as": "sel", "eval": "'h1'"},
        {"for_each": [1, 2], "as": "n", "steps": [
            {"name": "early", "type": "${field}", "value": "x"},
            {"as": "field", "eval": "'input'"}]},
        {"as": "own", "goto": "${own}"},
        {"repeat": [{"for_each": "done", "as": "d", "steps": [
            {"sleep": 0}]}], "as": "done", "until": "true"},
    ]}) == [
        'steps[1]: click: ${sel}: sel is read before any step sets it; move '
        'the step with as "sel" before this one',
        'steps[3].steps[0] (early): type: ${field}: field is read before any '
        'step sets it; move the step with as "field" before this one',
        'steps[4]: goto: ${own}: own is read before any step sets it; move '
        'the step with as "own" before this one',
        'steps[5].repeat[0]: for_each "done": done is read before any step '
        'sets it; move the step with as "done" before this one',
    ]


def test_a_name_set_earlier_may_be_read_later():
    _ok({"steps": [
        {"goto": "https://example.com/"},
        {"for_each": [1, 2], "as": "n", "steps": [
            {"if": "vars.n === 1", "then": [
                {"as": "link", "eval": "'a'"}]},
            {"click": "${link}"}]},
        {"for_each": "link", "as": "l", "steps": [{"click": "${l}"}]},
        {"repeat": [{"as": "page", "eval": "1"}], "as": "rounds",
         "until": "true"},
        {"type": "input", "value": "${rounds}"},
    ]})
