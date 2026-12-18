"""Reject invalid standalone screenshot requests before browser lookup."""
import pytest

import browser_tools as bt


@pytest.mark.parametrize("args, field", [
    ({"full_page": 1}, "full_page"),
    ({"full_page": True, "selector": "body"}, "selector"),
    ({"selector": "  "}, "selector"),
    ({"selector": False}, "selector"),
    ({"max_dim": 0}, "max_dim"),
    ({"max_dim": True}, "max_dim"),
    ({"max_dim": 1.5}, "max_dim"),
    ({"max_dim": "800"}, "max_dim"),
    ({"overwrite": 1}, "overwrite"),
    ({"overwrite": True}, "save_to"),
    ({"save_to": ""}, "save_to"),
    ({"save_to": "/tmp/shot.png"}, "relative"),
    ({"save_to": "a.jpg"}, "png"),
    ({"save_to": "a\0.png"}, "save_to"),
    ({"timeout_seconds": 0.5}, "timeout_seconds"),
])
def test_refuse_invalid_request(args, field):
    result = bt.browser_screenshot(**args)
    assert result.is_error and result.category == "validation"
    assert field in str(result), result


def test_screenshot_needs_an_open_browser():
    result = bt.browser_screenshot()
    assert result.is_error and "browser_open" in str(result)
