"""Spec §2.1 (step 1.11c): limits are defaults with no upper cap on
timeout_seconds, and every deadline message names the limit, its value and
the parameter that raises it."""
import pytest

import browser_tools as bt
from ayder_cli.core.result import ToolError, ToolSuccess

pytestmark = pytest.mark.browser

RAISE = "Raise timeout_seconds to wait longer."


def _deadline(r, t, what):
    assert isinstance(r, ToolError) and r.category == "execution", r
    assert str(r) == (f"browser call exceeded its deadline "
                      f"(timeout_seconds={t}): {what}. {RAISE}"), str(r)


def test_every_tool_accepts_a_timeout_above_the_old_cap(fixture_server):
    page = fixture_server + "/page.html"
    assert isinstance(bt.browser_open(url=page, timeout_seconds=300),
                      ToolSuccess)
    for r in (bt.browser_navigate(url=page, timeout_seconds=300),
              bt.browser_read(timeout_seconds=300),
              bt.browser_click(selector="#btn", timeout_seconds=300),
              bt.browser_type(selector="#field", value="v",
                              timeout_seconds=300),
              bt.browser_press(key="a", timeout_seconds=300),
              bt.browser_eval(script="1", timeout_seconds=300)):
        assert isinstance(r, ToolSuccess), r
    assert isinstance(bt.browser_console(timeout_seconds=300), ToolSuccess)
    assert isinstance(bt.browser_navigate(
        url=fixture_server + "/webmcp_main.html"), ToolSuccess)
    assert isinstance(bt.browser_webmcp_list(timeout_seconds=300), ToolSuccess)
    assert isinstance(bt.browser_webmcp_call(
        name="echo", arguments={"text": "a"}, timeout_seconds=300),
        ToolSuccess)
    assert isinstance(bt.browser_close(timeout_seconds=300), ToolSuccess)


def test_a_page_that_never_loads(fixture_server):
    assert isinstance(bt.browser_open(url=fixture_server + "/page.html"),
                      ToolSuccess)
    r = bt.browser_navigate(url=fixture_server + "/__hang", timeout_seconds=2)
    _deadline(r, 2, "page did not load")


def test_a_selector_that_never_appears(fixture_server):
    assert isinstance(bt.browser_open(url=fixture_server + "/page.html"),
                      ToolSuccess)
    _deadline(bt.browser_read(selector="#never", timeout_seconds=1), 1,
              "selector '#never' not found")
    _deadline(bt.browser_click(selector="#never", timeout_seconds=1), 1,
              "selector '#never' not visible")
    _deadline(bt.browser_press(key="a", selector="#never", timeout_seconds=1),
              1, "selector '#never' not visible")
    _deadline(bt.browser_type(selector="#never", value="x",
                              timeout_seconds=1), 1,
              "selector '#never' not ready: not found")


def test_a_webmcp_tool_that_never_answers(fixture_server):
    assert isinstance(bt.browser_open(
        url=fixture_server + "/webmcp_main.html"), ToolSuccess)
    _deadline(bt.browser_webmcp_call(name="slow", timeout_seconds=1), 1,
              "WebMCP tool 'slow' did not answer")


def test_a_fractional_timeout_is_named_as_given(fixture_server):
    """Review L1: timeout_seconds is any number of 1 or more."""
    assert isinstance(bt.browser_open(url=fixture_server + "/page.html"),
                      ToolSuccess)
    _deadline(bt.browser_read(selector="#never", timeout_seconds=1.5), 1.5,
              "selector '#never' not found")


def test_max_chars_above_the_old_ceiling(fixture_server):
    """Review M2: a result over 100000 characters comes back whole."""
    assert isinstance(bt.browser_open(url=fixture_server + "/page.html"),
                      ToolSuccess)
    r = bt.browser_eval(script="'x'.repeat(150000)", max_chars=200000)
    assert isinstance(r, ToolSuccess), r
    assert str(r).split("\n")[1] == '"' + "x" * 150000 + '"'


def test_a_script_that_never_finishes(fixture_server):
    """Review L3: the deadline message says what did not finish."""
    assert isinstance(bt.browser_open(url=fixture_server + "/page.html"),
                      ToolSuccess)
    _deadline(bt.browser_eval(script="await new Promise(() => {})",
                              timeout_seconds=1), 1,
              "the script did not finish")
