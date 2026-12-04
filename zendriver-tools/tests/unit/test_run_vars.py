"""F2 variables (spec §4.3, D46, U7): what a step reads through ${…},
vars, lists and for_each sources, and the vars the output holds. Pure
logic: the executor (tests/browser/test_run_exec.py) drives these same
calls from real steps."""
import pytest

import zendriver_tools_runner as zr


def _vars(steps):
    return zr.Variables(zr.validate({"steps": steps}))


def _error(fn, *args):
    with pytest.raises(zr.VariableError) as e:
        fn(*args)
    return str(e.value)


PLAN = {"selected": [{"label": "A", "url": "https://a.example/"},
                     {"label": "B", "url": "https://b.example/"}],
        "count": 2, "note": None}


def test_property_paths():
    v = _vars([{"as": "plan", "eval": "1"}])
    v.set("plan", PLAN)
    assert v.read("plan.selected[1].url") == "https://b.example/"
    assert v.read(" plan.count ") == 2
    assert v.read("plan") == PLAN


@pytest.mark.parametrize("path, message", [
    ("plan.missing", "plan.missing does not exist: plan has no property "
                     "'missing'"),
    ("plan.selected[2].url", "plan.selected[2] does not exist: "
                             "plan.selected has 2 items"),
    ("plan.count.x", "plan.count.x does not exist: plan.count is a number"),
    ("plan.note.x", "plan.note.x does not exist: plan.note is null"),
    ("plan.selected.url", "plan.selected.url does not exist: plan.selected "
                          "is a list"),
    ("plan[0]", "plan[0] does not exist: plan is an object"),
])
def test_a_missing_path_names_where_it_stops(path, message):
    v = _vars([{"as": "plan", "eval": "1"}])
    v.set("plan", PLAN)
    assert _error(v.read, path) == message


def test_substitution():
    v = _vars([{"as": "plan", "eval": "1"}, {"as": "q", "eval": "1"}])
    v.set("plan", PLAN)
    v.set("q", "shoes")
    assert v.substitute("${plan.selected[0].url}?q=${q}") == \
        "https://a.example/?q=shoes"
    # Not a string: inserted as its JSON.
    assert v.substitute("n=${plan.count} ${plan.note} ${plan.selected[0]}") \
        == 'n=2 null {"label": "A", "url": "https://a.example/"}'
    assert v.substitute("no placeholders") == "no placeholders"


def test_arguments_keep_the_type_of_a_lone_placeholder():
    v = _vars([{"as": "plan", "eval": "1"}])
    v.set("plan", PLAN)
    args = {"count": "${plan.count}", "item": "${plan.selected[0]}",
            "text": "n=${plan.count}", "nested": [{"u": "${ plan.note }"}],
            "plain": 5}
    assert v.substitute_arguments(args) == {
        "count": 2, "item": PLAN["selected"][0], "text": "n=2",
        "nested": [{"u": None}], "plain": 5}










def test_top_level_names():
    v = _vars([{"as": "a", "eval": "1"},
               {"if": "x", "then": [{"as": "b", "eval": "1"}]}])
    assert _error(v.read, "a") == "a is not set; no step has stored it yet"
    v.set("a", 0)
    assert v.vars_object() == {"a": 0}
    assert v.lists_object() == {}
    # A top-level name never set is null in the output.
    assert v.output() == {"a": 0, "b": None}




def test_two_dollars_write_a_literal_placeholder():
    """D47, L2."""
    v = _vars([{"as": "q", "eval": "1"}])
    v.set("q", "x")
    assert v.substitute("echo $${HOME} ${q} $${q}") == "echo ${HOME} x ${q}"
