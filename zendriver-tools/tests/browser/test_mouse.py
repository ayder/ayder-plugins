"""Trusted input, targeting, and action lifecycle with a real Chrome."""
import time

import pytest

import browser_tools as bt
import zendriver_tools_state as state

pytestmark = pytest.mark.browser


def js(expression):
    async def work(ctx):
        return await state.tab.evaluate(expression)
    return state.run_call(work, timeout_s=5)


def ok(result):
    assert result.is_success, result
    return str(result)


@pytest.fixture
def page(fixture_server):
    ok(bt.browser_open(url=fixture_server + "/mouse.html"))
    return fixture_server


def test_hover_first_rendered_child_and_scroll(page):
    ok(bt.browser_mouse(action="hover", selector=".choice"))
    assert js("events.map(e=>e.slice(0,5))") == [["mousemove", "label", True, 120, 75]]
    assert js("getComputedStyle(target).backgroundColor") == "rgb(0, 255, 0)"
    assert js("scrollY") == 0
    ok(bt.browser_mouse(action="hover", selector="#far"))
    assert js("scrollY > 0 && events.at(-1)[1] === 'far'")


def test_covered_match_never_advances(page):
    js("target.insertAdjacentHTML('afterend','<div id=cover style=position:absolute;inset:0;z-index:1></div>')")
    r = bt.browser_mouse(action="click", selector=".choice", timeout_seconds=1)
    assert r.is_error and "cover" in str(r)
    assert js("events.length") == 0


def test_delay_and_clipping(page):
    js("sheet.innerHTML='<button id=clip style=height:80px;width:100px>clip</button>';panel.scrollTop=60")
    ok(bt.browser_mouse(action="hover", selector="#clip"))
    assert js("[panel.scrollTop,events.at(-1)[1],events.at(-1)[4]]") == [60, "clip", 240]
    js("target.hidden=true;setTimeout(()=>target.hidden=false,150);true")
    ok(bt.browser_mouse(action="hover", selector="#target"))
    assert js("events.at(-1)[1]") == "label"


def test_invalid_or_ambiguous_point_never_moves(page):
    js("target.style.left='121px'")
    for args in (dict(selector="["), dict(x=js("innerWidth"), y=0),
                 dict(x=0, y=js("innerHeight")), dict(x=120.7, y=75.3)):
        r = bt.browser_mouse(action="click", **args)
        assert r.is_error, r
    assert js("events.length") == 0
    text = ok(bt.browser_mouse(action="hover", x=48.7, y=475.2))
    assert "48.7" in text and "(48, 475)" in text
    assert js("events.at(-1).slice(1,5)") == ["canvas", True, 48, 475]
    assert js("scrollY") == 0


def test_click_and_context_menu(page):
    ok(bt.browser_click(selector="#target", navigation_start_seconds=0))
    assert js("events[0].slice(0,3)") == ["click", "target", False]
    js("events.length=0")
    left = ok(bt.browser_mouse(action="click", selector=".choice"))
    assert "t1 | " in left and "left click" in left
    assert js("events.map(e=>[e[0],e[2],e[6]])") == [
        ["mousemove", True, 0], ["mousedown", True, 1],
        ["mouseup", True, 0], ["click", True, 0]]
    js("events.length=0")
    ok(bt.browser_mouse(action="click", x=120, y=75, button="right"))
    assert js("events.filter(e=>e[0]==='contextmenu').map(e=>e[2])") == [True]
    assert js("events.filter(e=>e[0]==='mousedown'||e[0]==='mouseup').map(e=>e[6])") == [2, 0]
    assert not js("events.some(e=>e[0]==='click')")


@pytest.mark.parametrize("mode,change,relation", [
    ("selector", "label.innerHTML='<div id=cover style=position:absolute;inset:0></div>'", "descendant"),
    ("point", "label.replaceWith(label.cloneNode(true))", "unrelated"),
    ("wheel", "label.remove()", "ancestor"),
])
def test_changed_hit_withholds_event(page, mode, change, relation):
    js("target.onmouseenter=()=>{" + change + "};true")
    target = dict(selector="#target") if mode == "selector" else dict(x=120, y=75)
    if mode == "wheel":
        result = bt.browser_mouse(action="wheel", delta_y=40, **target)
    else:
        result = bt.browser_mouse(action="click", **target)
    assert result.is_error and relation in str(result) and "withheld" in str(result), result
    assert js("events.map(e=>e[0])") == ["mousemove"]


def test_disabled_and_aria(page):
    js("target.disabled=true")
    for target in (dict(x=100,y=50), dict(selector=".choice")):
        result = bt.browser_mouse(action="click", **target)
        assert result.is_error and "disabled" in str(result)
    assert js("events.length") == 0
    js("target.disabled=false;target.setAttribute('aria-disabled','true')")
    ok(bt.browser_mouse(action="click", selector="#target"))
    assert js("events.at(-1)[0]") == "click"


def test_navigation_and_timeout(page):
    js("target.onclick=()=>location.assign('/nav.html');true")
    assert "/nav.html" in ok(bt.browser_mouse(action="click", selector="#target"))
    js("document.querySelector('#to-second').href='/__delay/2200/nav_second.html'")
    result = bt.browser_mouse(action="click", selector="#to-second", timeout_seconds=1)
    assert result.is_error and "click sent" in str(result) and "deadline" in str(result), result


def until(expression):
    end = time.monotonic() + 3
    while time.monotonic() < end:
        if js(expression):
            return
        time.sleep(.03)
    pytest.fail(expression)


def test_wheel_panel_cancel_chain_and_axes(page):
    js("cancelWheel=true")
    ok(bt.browser_mouse(action="wheel", selector="#panel", delta_y=180))
    until("events.some(e=>e[0]==='wheel')")
    assert js("panel.scrollTop") == 0
    js("cancelWheel=false;panel.style.scrollBehavior='smooth'")
    ok(bt.browser_mouse(action="wheel", x=100, y=300, delta_x=100, delta_y=180))
    until("panel.scrollTop===180 && panel.scrollLeft===100")
    ok(bt.browser_mouse(action="wheel", selector="#panel", delta_x=-100, delta_y=-180))
    until("panel.scrollTop===0 && panel.scrollLeft===0")
    js("panel.style.scrollBehavior='auto';panel.scrollTop=panel.scrollHeight")
    ok(bt.browser_mouse(action="wheel", selector="#panel", delta_y=100))
    until("scrollY>0")
    assert js("events.filter(e=>e[0]==='wheel').map(e=>[e[2],e[7],e[8]])") == [
        [True, 0, 180], [True, 100, 180], [True, -100, -180], [True, 0, 100]]


def test_run_rejects_replay_before_first_side_effect(page):
    result = bt.browser_run(script={"steps": [
        {"eval": "document.title='changed'"},
        {"repeat": [{"wheel": {"selector": "#panel", "delta_y": 42}}],
         "until": "true", "retries": 1}]})
    assert result.is_error and result.category == "validation"
    assert js("document.title") == "Mouse"


def test_wheel_script_typed_receipt_and_wait(page):
    import json
    result = bt.browser_run(script={"steps": [
        {"eval": "({distance:60, point:[110.5,311]})", "as": "params"},
        {"wheel": {"x": "${params.point[0]}", "y": "${params.point[1]}",
                   "delta_y": "${params.distance}"}, "as": "sent"},
        {"eval": "if(panel.scrollTop!==60)throw Error('waiting'); true",
         "retries": 4, "retry_delay_seconds": 0.1}], "result": "sent"})
    data = json.loads(ok(result).splitlines()[-1])
    assert data["result"] == dict(action="wheel", tab="t1", x=110, y=311,
                                  requested_x=110.5, requested_y=311,
                                  delta_x=0, delta_y=60)
    assert js("events.filter(e=>e[0]==='wheel').length") == 1


def test_revalidate_resolved_values_before_move(page):
    for expression in ("true", "'50'", "0", "null"):
        result = bt.browser_run(script={"steps": [
            {"eval": expression, "as": "distance"},
            {"wheel": {"selector": "#panel", "delta_y": "${distance}"}}]})
        assert result.is_error and "delta" in str(result), result
    assert js("events.length") == 0


def test_wheel_loader_bounded_repeat(fixture_server):
    ok(bt.browser_open(url=fixture_server + "/mouse_loader.html"))
    # During an animated scroll the next move may land on a different row.
    # Wait for the requested position and, at the bottom, for new content.
    result = bt.browser_run(script={"steps": [
        {"repeat": [
            {"eval": "Math.min(scrollY+900,document.documentElement.scrollHeight-innerHeight)",
             "as": "goal"},
            {"wheel": {"x": 160, "y": 120, "delta_y": 900}, "as": "receipt"},
            {"eval": "if(scrollY < vars.goal || scrollY+innerHeight >= "
                     "document.documentElement.scrollHeight) "
                     "throw Error('waiting for scroll or batch'); true",
             "retries": 20, "retry_delay_seconds": 0.1}],
         "until": "document.title === 'batches 3'", "max_iterations": 16, "as": "count"},
        {"eval": "document.title", "as": "title"}]})
    ok(result)
    assert js("document.title") == "batches 3"


def test_popup_wheel_stops_on_close_even_under_continue(page):
    js("window.open('/mouse.html');true")
    end = time.monotonic() + 4
    while "t2" not in ok(bt.browser_tabs()) and time.monotonic() < end:
        time.sleep(.05)
    ok(bt.browser_tabs(switch_to="t2"))
    until("document.title==='Mouse'")
    js("target.onmouseenter=()=>window.close();true")
    result = bt.browser_run(script={"steps": [
        {"for_each": [1, 2], "as": "i", "on_error": "continue",
         "steps": [{"wheel": {"selector": "#target", "delta_y": 100}}]},
        {"eval": "document.title='wrong tab'"}]})
    assert result.is_error and "closed" in str(result), result
    assert state.current_tab_id() == "t1"
    assert js("[document.title,events.filter(e=>e[0]==='wheel').length]") == ["Mouse", 0]


@pytest.mark.parametrize("device,meta", [("desktop", True), ("mobile", True), ("mobile", False)])
def test_screenshot_to_mouse_scrolled_viewport(fixture_server, device, meta):
    import base64

    import zendriver_tools_actions as actions

    path = "/mouse.html" if meta else "/page.html"
    ok(bt.browser_open(url=fixture_server + path, device=device))
    js("""document.body.innerHTML='<div id=box style="position:absolute;top:600px;left:65vw;'
       + 'width:80px;height:60px;background:blue"></div>';
       document.body.style.height='3500px';scrollTo(0,400);
       box.onclick=e=>window.hit=[e.isTrusted,e.clientX,e.clientY]; true""")
    until("scrollY===400")

    async def center(ctx):
        data = await actions.screenshot(ctx.deadline)
        # Locate the fixture by color in the actual captured PNG.
        return await state.tab.evaluate("""
        (async()=>{
          const image = new Image();
          image.src='data:image/png;base64,""" + base64.b64encode(data).decode() + """';
          await image.decode();
          const c=document.createElement('canvas'), ctx=c.getContext('2d');
          const w=c.width=image.width, h=c.height=image.height;
          ctx.drawImage(image,0,0);
          const pixels=ctx.getImageData(0,0,w,h).data;
          let l=w,r=-1,t=h,b=-1;
          for(let i=0; i<pixels.length; i+=4) {
            if(pixels[i]<10 && pixels[i+1]<10 && pixels[i+2]>245){
              let x=i/4%w,y=Math.floor(i/4/w);
              l=Math.min(l,x); r=Math.max(r,x); t=Math.min(t,y); b=Math.max(b,y);
            }
          }
          if(r<0)throw Error('no blue box');
          return [(l+r+1)*visualViewport.width/(2*w),
                  (t+b+1)*visualViewport.height/(2*h)];
        })()""", await_promise=True)
    x, y = state.run_call(center, timeout_s=10)
    ok(bt.browser_mouse(action="click", x=x, y=y))
    assert js("window.hit") == [True, int(x), int(y)]
    assert js("scrollY") == 400


def test_mobile_wheel_delta(fixture_server):
    ok(bt.browser_open(url=fixture_server + "/mouse.html", device="mobile"))
    text = ok(bt.browser_mouse(action="wheel", selector="#panel", delta_y=90))
    until("panel.scrollTop===90")
    assert "delta_y=90" in text
    assert js("events.find(e=>e[0]==='wheel')[8]") == pytest.approx(90 / 2.625)


def test_detached_covered_target_does_not_fall_through(page):
    js("""target.insertAdjacentHTML('afterend',
          '<div id=blocker style="position:absolute;left:30px;top:30px;width:180px;height:90px"></div>');
          setTimeout(()=>target.remove(),400);true""")
    result = bt.browser_mouse(action="click", selector=".choice", timeout_seconds=2)
    assert result.is_error and "detached" in str(result)
    assert js("events.length") == 0


@pytest.mark.parametrize("close_event", ["mousedown", "click"])
def test_mouse_popup_close_no_replay(page, close_event):
    js("target.onclick=()=>window.open('/mouse.html');true")
    ok(bt.browser_mouse(action="click", selector="#target"))
    assert state.current_tab_id() == "t1"
    ok(bt.browser_tabs(switch_to="t2"))
    until("document.title==='Mouse'")
    js(f"target.on{close_event}=()=>{{opener.closedBy='{close_event}';window.close()}};true")
    result = bt.browser_mouse(action="click", selector="#target")
    assert "closed" in str(result), result
    if close_event == "click":
        assert result.is_success and "sent" in str(result), result
    else:
        assert result.is_error and "uncertain" in str(result), result
    assert state.current_tab_id() == "t1"
    assert js("closedBy") == close_event
    assert js("events.filter(e=>e[0]==='click').length") == 1
    ok(bt.browser_mouse(action="hover", selector="#other"))
    assert js("events.at(-1)[6]") == 0


def test_nested_scroll_and_viewport_origin(page):
    js("""sheet.style.position='relative';
          sheet.innerHTML='<button id=inside style="position:absolute;left:800px;top:950px">btn</button>';
          true""")
    ok(bt.browser_mouse(action="hover", selector="#inside"))
    assert js("events.at(-1)[1]") == "inside"
    offsets = js("[scrollY,panel.scrollLeft,panel.scrollTop]")
    assert offsets[0] == 0 and min(offsets[1:]) > 0
    ok(bt.browser_mouse(action="hover", x=0, y=0))
    assert js("events.at(-1).slice(2,5)") == [True, 0, 0]
    assert js("[scrollY,panel.scrollLeft,panel.scrollTop]") == offsets


def test_page_overrides_cannot_redirect_mouse(page):
    js("""document.elementFromPoint=()=>other;
          document.querySelectorAll=()=>[other];
          window.getComputedStyle=()=>{throw new Error("page override")};
          true""")
    ok(bt.browser_mouse(action="click", selector="#target"))
    assert js("events.filter(e=>e[0]==='click').map(e=>e[1])") == ["label"]
