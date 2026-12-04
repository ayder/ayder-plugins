"""F4 (spec §6): the settle option is true, false or an options object."""
import math

import pytest

import zendriver_tools_settle as zs
import zendriver_tools_validation as v

DEFAULTS = {"max_scrolls": 30, "idle_ms": 300,
            "max_wait_per_scroll_seconds": 1, "image_wait_seconds": 2,
            "selector": None}


def test_false_and_none_mean_no_settle():
    assert zs.check_settle(False) is None
    assert zs.check_settle(None) is None


def test_true_and_an_empty_object_take_the_defaults():
    assert zs.check_settle(True) == DEFAULTS
    assert zs.check_settle({}) == DEFAULTS


def test_an_object_sets_any_option():
    got = zs.check_settle({"max_scrolls": 50, "idle_ms": 50,
                           "max_wait_per_scroll_seconds": 2.5,
                           "image_wait_seconds": 0, "selector": "#panel"})
    assert got == {"max_scrolls": 50, "idle_ms": 50,
                   "max_wait_per_scroll_seconds": 2.5,
                   "image_wait_seconds": 0, "selector": "#panel"}
    assert zs.check_settle({"max_scrolls": 1000})["max_scrolls"] == 1000


@pytest.mark.parametrize("value, needle", [
    ("true", "settle must be true, false or an object"),
    (1, "settle must be true, false or an object"),
    ([], "settle must be true, false or an object"),
    ({"scrolls": 5}, "unknown settle option 'scrolls'"),
    ({"max_scrolls": -1}, "settle.max_scrolls"),
    ({"max_scrolls": 2.5}, "settle.max_scrolls"),
    ({"max_scrolls": True}, "settle.max_scrolls"),
    ({"idle_ms": -1}, "settle.idle_ms"),
    ({"idle_ms": math.inf}, "settle.idle_ms"),
    ({"max_wait_per_scroll_seconds": math.nan},
     "settle.max_wait_per_scroll_seconds"),
    ({"image_wait_seconds": "2"}, "settle.image_wait_seconds"),
    ({"selector": ""}, "settle.selector"),
    ({"selector": 5}, "settle.selector"),
])
def test_bad_values_are_refused(value, needle):
    with pytest.raises(v.ValidationError) as e:
        zs.check_settle(value)
    assert needle in str(e.value), str(e.value)


def test_unknown_option_names_the_options():
    with pytest.raises(v.ValidationError) as e:
        zs.check_settle({"scrolls": 5})
    for name in DEFAULTS:
        assert name in str(e.value)


def test_notices_name_the_limit_its_value_and_the_parameter():
    assert zs.time_notice(30) == (
        "[Settle stopped at its time limit (timeout_seconds=30); content "
        "further down may not have loaded. Raise timeout_seconds.]")
    assert zs.time_notice(7.5).startswith(
        "[Settle stopped at its time limit (timeout_seconds=7.5);")
    assert zs.scrolls_notice(30) == (
        "[Settle stopped after 30 scrolls (max_scrolls); the page was still "
        "growing. Raise settle.max_scrolls.]")
