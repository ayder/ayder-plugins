"""Refuse invalid mouse calls before browser lookup."""
import pytest

import browser_tools as bt


@pytest.mark.parametrize("args,field", [
    ({}, "action"),
    (dict(action="drag", selector="a"), "action"),
    (dict(action="click"), "selector"),
    (dict(action="hover", selector="  "), "selector"),
    (dict(action="click", selector="a", x=0), "selector"),
    (dict(action="hover", x=2), "y"),
    (dict(action="hover", x=True, y=0), "x"),
    (dict(action="hover", x=0, y=-1), "y"),
    (dict(action="click", x=float("inf"), y=1), "x"),
    (dict(action="click", x=1, y=0, button="middle"), "button"),
    (dict(action="wheel", selector="a"), "delta"),
    (dict(action="wheel", selector="a", delta_x=0, delta_y=0), "delta"),
    (dict(action="wheel", selector="a", delta_y="30"), "delta_y"),
    (dict(action="wheel", selector="a", delta_y=float("nan")), "delta_y"),
    (dict(action="wheel", selector="a", delta_y=30, button="left"), "button"),
    (dict(action="click", selector="a", delta_x=0), "delta_x"),
    (dict(action="hover", selector="a", button=None), "button"),
    (dict(action="hover", selector="a", navigation_start_seconds=0.3), "navigation"),
    (dict(action="click", selector="a", navigation_start_seconds=-1), "navigation"),
    (dict(action="click", selector="a", timeout_seconds=False), "timeout"),
])
def test_bad_request(args, field):
    result = bt.browser_mouse(**args)
    assert result.is_error and result.category == "validation"
    assert field in str(result), result


def test_no_browser():
    result = bt.browser_mouse(action="wheel", x=0, y=0, delta_x=-1)
    assert result.is_error and "browser_open" in str(result)


@pytest.mark.parametrize("fields", [
    None, {}, {"selector": "x", "button": "left", "delta_y": 1},
    {"x": 1, "delta_x": 1}, {"selector": "x", "x": 0, "y": 2, "delta_x": 3},
    {"selector": "  ", "delta_x": 1}, {"selector": "x", "delta_x": True},
    {"x": -1, "y": 0, "delta_y": 1}, {"selector": "x", "delta_y": 0},
    {"selector": "x", "delta_x": "${missing}"},
    {"selector": "x", "delta_x": "${bad name}"},
    {"selector": "x", "delta_x": "1${n}"},
    {"selector": "${missing}", "delta_y": 1},
])
def test_wheel_script_preflight(fields):
    result = bt.browser_run(script={"steps": [
        {"eval": "10", "as": "n"}, {"wheel": fields}]})
    assert result.is_error and "steps[1]" in str(result), result


@pytest.mark.parametrize("wrapper", [
    lambda w: dict(w, retries=1),
    lambda w: dict(w, retry_delay_seconds=0),
    lambda w: {"if": "false", "then": [w], "retries": 1},
    lambda w: {"repeat": [{"if": "true", "then": [{"sleep": 0}], "else": [w]}],
               "until": "false", "retries": 1},
    lambda w: {"for_each": [1], "as": "item", "steps": [w], "retries": 1},
])
def test_wheel_cannot_replay_in_a_container(wrapper):
    result = bt.browser_run(script={"steps": [wrapper(
        {"wheel": {"selector": "#panel", "delta_y": 1}})]})
    assert result.is_error and "wheel" in str(result) and "retr" in str(result), result
