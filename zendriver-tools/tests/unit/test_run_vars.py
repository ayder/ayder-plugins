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


def test_loop_values_per_iteration_then_lists():
    """D46: inside the loop a name is this iteration's value; after it, the
    list. A name not set in an iteration is null at its index."""
    v = _vars([{"for_each": [1, 2, 3], "as": "n", "steps": [
        {"as": "link", "eval": "1"},
        {"if": "x", "then": [{"as": "extra", "eval": "1"}]}]}])
    frame = v.enter_loop("steps[0]")
    for i, item in enumerate([1, 2, 3]):
        v.begin_iteration(frame, i, item)
        assert v.read("n") == item
        assert _error(v.read, "link") == "link is not set in this iteration"
        v.set("link", f"/p{item}")
        assert v.substitute("${link}") == f"/p{item}"
        assert v.vars_object() == {"n": item, "link": f"/p{item}"}
        assert v.lists_object() == {
            "link": [f"/p{k}" for k in range(1, item)],
            "extra": [None, True][:i]}
        if item == 2:
            v.set("extra", True)
        v.end_iteration(frame)
    v.exit_loop(frame)
    assert v.read("link") == ["/p1", "/p2", "/p3"]
    assert v.output() == {"link": ["/p1", "/p2", "/p3"],
                          "extra": [None, True, None]}
    assert _error(v.read, "n") == ("n is a loop's item; it is set only inside "
                                   "its loop")


def test_a_discarded_iteration_is_null_in_every_list():
    """M7: on_error continue nulls the failed iteration, including a value
    it had already stored."""
    v = _vars([{"for_each": [1, 2], "as": "n", "steps": [
        {"as": "a", "eval": "1"}, {"as": "b", "eval": "1"}]}])
    frame = v.enter_loop("steps[0]")
    v.begin_iteration(frame, 0, 1)
    v.set("a", "a0")
    v.end_iteration(frame, discard=True)
    v.begin_iteration(frame, 1, 2)
    v.set("a", "a1")
    v.set("b", "b1")
    v.end_iteration(frame)
    v.exit_loop(frame)
    assert v.output() == {"a": [None, "a1"], "b": [None, "b1"]}


def test_nested_loops_give_lists_of_lists():
    v = _vars([{"for_each": ["x", "y"], "as": "cat", "steps": [
        {"as": "links", "eval": "1"},
        {"for_each": "links", "as": "link", "steps": [
            {"as": "title", "eval": "1"}]}]}])
    outer = v.enter_loop("steps[0]")
    for i, cat in enumerate(["x", "y"]):
        v.begin_iteration(outer, i, cat)
        v.set("links", [f"{cat}1", f"{cat}2"])
        # A nested for_each source reads this iteration's value.
        source = v.read("links")
        inner = v.enter_loop("steps[0].steps[1]")
        for j, link in enumerate(source):
            v.begin_iteration(inner, j, link)
            assert v.iteration() == [i, j]
            assert v.read("cat") == cat
            v.set("title", link.upper())
            v.end_iteration(inner)
        v.exit_loop(inner)
        assert v.read("title") == [f"{cat.upper()}1", f"{cat.upper()}2"]
        v.end_iteration(outer)
    v.exit_loop(outer)
    assert v.iteration() is None
    assert v.output() == {"links": [["x1", "x2"], ["y1", "y2"]],
                          "title": [["X1", "X2"], ["Y1", "Y2"]]}


def test_a_retried_loop_never_sees_its_earlier_attempt():
    v = _vars([{"for_each": [1], "as": "n", "steps": [
        {"as": "row", "eval": "1"}]}])
    for attempt in ("first", "second"):
        frame = v.enter_loop("steps[0]")
        v.begin_iteration(frame, 0, 1)
        assert _error(v.read, "row") == "row is not set in this iteration"
        assert "row" not in v.vars_object()
        v.set("row", attempt)
        v.end_iteration(frame)
        v.exit_loop(frame)
    assert v.output() == {"row": ["second"]}


def test_top_level_names():
    v = _vars([{"as": "a", "eval": "1"},
               {"if": "x", "then": [{"as": "b", "eval": "1"}]}])
    assert _error(v.read, "a") == "a is not set; no step has stored it yet"
    v.set("a", 0)
    assert v.vars_object() == {"a": 0}
    assert v.lists_object() == {}
    # A top-level name never set is null in the output.
    assert v.output() == {"a": 0, "b": None}


def test_repeat_collects_like_for_each():
    v = _vars([{"repeat": [{"as": "page", "eval": "1"}], "until": "true"}])
    frame = v.enter_loop("steps[0]")
    for i in range(3):
        v.begin_iteration(frame, i)
        v.set("page", i)
        v.end_iteration(frame)
    v.exit_loop(frame)
    assert v.output() == {"page": [0, 1, 2]}


def test_two_dollars_write_a_literal_placeholder():
    """D47, L2."""
    v = _vars([{"as": "q", "eval": "1"}])
    v.set("q", "x")
    assert v.substitute("echo $${HOME} ${q} $${q}") == "echo ${HOME} x ${q}"
