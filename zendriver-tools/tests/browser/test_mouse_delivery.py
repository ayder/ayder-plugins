"""Deadline and close boundaries on real pages in headless Chrome."""
import time

import pytest

import browser_tools as bt
import zendriver_tools_state as state

pytestmark = pytest.mark.browser


def js(expression):
    async def work(ctx):
        return await state.tab.evaluate(expression)
    return state.run_call(work, timeout_s=5)


@pytest.fixture
def page(fixture_server):
    assert bt.browser_open(url=fixture_server + "/mouse.html").is_success


def test_timeout_during_press_releases_on_original_tab(page):
    # The page's mousedown work lasts past the caller's deadline.
    js("""target.onmousedown=()=>{
            const end=performance.now()+1600;
            while(performance.now()<end){}
          };true""")
    result = bt.browser_mouse(action="click", selector="#target", timeout_seconds=1)
    assert result.is_error and "uncertain" in str(result), result
    assert "retrying" in str(result)
    # A subsequent call waits for release before it can move the pointer.
    follow = bt.browser_mouse(action="hover", selector="#other", timeout_seconds=5)
    assert follow.is_success, follow
    assert js("events.filter(e=>e[0]==='mousedown'||e[0]==='mouseup').map(e=>e[6])") == [1, 0]
    assert js("events.at(-1).slice(0,2)") == ["mousemove", "other"]


def test_uncertain_wheel_stops_loop_even_under_continue(page):
    js("""panel.addEventListener('wheel',e=>{
        const end=performance.now()+1600;
        while(performance.now()<end){}
        e.preventDefault()
    },{passive:false});true""")
    result = bt.browser_run(script={"steps": [
        {"for_each": [1, 2], "as": "i", "on_error": "continue",
         "steps": [{"wheel": {"selector": "#panel", "delta_y": 100},
                    "timeout_seconds": 1}]},
        {"eval": "document.title='unexpected'"}]})
    assert result.is_error and "uncertain" in str(result), result
    assert js("events.filter(e=>e[0]==='wheel').length") == 1
    assert js("document.title") == "Mouse"


def test_popup_close_from_wheel_cannot_switch_to_opener(page):
    js("window.open('/mouse.html');true")
    deadline = time.monotonic() + 5
    while "t2" not in str(bt.browser_tabs()) and time.monotonic() < deadline:
        time.sleep(.05)
    assert bt.browser_tabs(switch_to="t2").is_success
    assert bt.browser_read(selector="#panel", timeout_seconds=4).is_success
    js("panel.addEventListener('wheel',()=>{opener.gotWheel=true;window.close()},{passive:false});true")
    result = bt.browser_run(script={"steps": [
        {"wheel": {"selector": "#panel", "delta_y": 60}},
        {"switch_tab": "opener"}, {"eval": "document.title='wrong tab'"}]})
    assert result.is_error and "closed" in str(result), result
    assert state.current_tab_id() == "t1"
    assert js("[gotWheel,document.title]") == [True, "Mouse"]


def test_slow_click_uses_remaining_action_deadline(page):
    js("""target.onclick=()=>{
            const end=performance.now()+1350;
            while(performance.now()<end){}
            document.title='saved'
          };true""")
    result = bt.browser_mouse(action="click", selector="#target", timeout_seconds=5)
    assert result.is_success and "saved" in str(result), result
    assert js("events.filter(e=>e[0]==='click').length") == 1
