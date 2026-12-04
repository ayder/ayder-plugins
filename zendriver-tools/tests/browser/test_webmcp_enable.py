"""zendriver enables the domain of every handler's event class on each send().
The WebMCP handlers use this plugin's event classes, so zendriver looks for
enable() on zendriver_tools_webmcp: it must exist, run once, and log no
traceback (a missing one retried on every command)."""
import logging

import pytest

import browser_tools as bt
import zendriver_tools_webmcp as zwebmcp
from ayder_cli.core.result import ToolSuccess

pytestmark = pytest.mark.browser


def test_webmcp_module_enabled_once_without_traceback(fixture_server, caplog):
    caplog.set_level(logging.DEBUG, logger="uc.connection")
    assert isinstance(bt.browser_open(
        url=fixture_server + "/webmcp_main.html"), ToolSuccess)
    for _ in range(3):
        assert isinstance(bt.browser_eval(script="1 + 1"), ToolSuccess)
    assert isinstance(bt.browser_webmcp_list(), ToolSuccess)

    conn = [r for r in caplog.records
            if r.name == "uc.connection"]
    attempts = [r for r in conn
                if r.msg == "registered %s" and r.args == (zwebmcp,)]
    tracebacks = [r for r in conn if r.exc_info]
    assert len(attempts) == 1
    assert tracebacks == []
