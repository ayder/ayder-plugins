"""device option: desktop default, Android phone emulation, mismatch, reset."""
import pytest

import browser_tools as bt
import zendriver_tools_state as state
from ayder_cli.core.result import ToolError, ToolSuccess

pytestmark = pytest.mark.browser


def _js(expr):
    async def work(ctx):
        return await state.tab.evaluate(expr)
    return state.run_call(work, timeout_s=10)


def test_default_is_desktop(fixture_server):
    assert isinstance(bt.browser_open(url=fixture_server + "/page.html"),
                      ToolSuccess)
    assert state.device_setting == "desktop"
    assert "Mobile" not in _js("navigator.userAgent")
    assert _js("navigator.maxTouchPoints") == 0


def test_mobile_emulates_phone_from_first_load(fixture_server):
    r = bt.browser_open(url=fixture_server + "/page.html", device="mobile")
    assert isinstance(r, ToolSuccess), r
    assert state.device_setting == "mobile"
    # page.html has no viewport meta, so like a real phone it lays out at
    # ~980 px; the device itself is 412x915.
    assert _js("[screen.width, screen.height]") == [412, 915]
    assert _js("window.devicePixelRatio") == 2.625
    ua = _js("navigator.userAgent")
    assert "Android" in ua and "Mobile" in ua and "Headless" not in ua
    assert _js("navigator.userAgentData.mobile") is True
    assert _js("navigator.maxTouchPoints") > 0
    assert _js("matchMedia('(pointer: coarse)').matches") is True
    # the page's own JS ran under emulation
    assert _js("document.getElementById('out').textContent") == "rendered-text"


def test_mobile_viewport_page_gets_phone_width(fixture_server):
    assert isinstance(bt.browser_open(url=fixture_server + "/mobile.html",
                                      device="mobile"), ToolSuccess)
    assert _js("[window.innerWidth, window.innerHeight]") == [412, 915]
    r = bt.browser_type(selector="#desktop-only", value="x", timeout_seconds=1)
    assert isinstance(r, ToolError) and "hidden" in str(r)


def test_desktop_shows_desktop_only_field(fixture_server):
    assert isinstance(bt.browser_open(url=fixture_server + "/mobile.html"),
                      ToolSuccess)
    r = bt.browser_type(selector="#desktop-only", value="x", timeout_seconds=5)
    assert isinstance(r, ToolSuccess), r


def test_mobile_survives_navigation(fixture_server):
    assert isinstance(bt.browser_open(url=fixture_server + "/page.html",
                                      device="mobile"), ToolSuccess)
    assert isinstance(bt.browser_open(url=fixture_server + "/mobile.html"),
                      ToolSuccess)
    assert _js("window.innerWidth") == 412
    assert "Mobile" in _js("navigator.userAgent")


def test_device_mismatch_on_running(fixture_server):
    url = fixture_server + "/page.html"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    first = state.browser
    r = bt.browser_open(url=url, device="mobile")
    assert isinstance(r, ToolError) and "browser_close" in str(r)
    assert state.browser is first and state.device_setting == "desktop"


def test_close_resets_device(fixture_server):
    url = fixture_server + "/page.html"
    assert isinstance(bt.browser_open(url=url, device="mobile"), ToolSuccess)
    assert isinstance(bt.browser_close(), ToolSuccess)
    assert state.device_setting is None
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    assert _js("window.innerWidth") == 1920


def test_invalid_device_rejected():
    r = bt.browser_open(url="about:blank", device="tablet")
    assert isinstance(r, ToolError) and "device" in str(r)
    assert state.browser is None
