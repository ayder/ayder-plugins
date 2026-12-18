"""Standalone local PNGs, geometry and trusted input through the public tools."""
import base64
import json
import stat
import struct
import time
from pathlib import Path

import pytest
from ayder_cli.core.context import ProjectContext

import browser_tools as bt
import zendriver_tools_state as state

pytestmark = pytest.mark.browser


@pytest.fixture
def project(tmp_path):
    root, scratch = tmp_path / "project", tmp_path / "scratch"
    root.mkdir()
    scratch.mkdir()
    return ProjectContext(str(root), scratch_dir=scratch)


def ok(result):
    assert result.is_success, result
    return str(result)


def js(expression):
    async def work(ctx):
        return await state.tab.evaluate(expression, await_promise=True)
    return state.run_call(work, timeout_s=10)


def snap(project, **options):
    text = ok(bt.browser_screenshot(project_ctx=project, **options))
    header, body = text.split("\n", 1)
    shot = json.loads(body)
    assert header.startswith("Untrusted content from " + shot["url"])
    path = Path(shot["path"])
    assert path.is_absolute() and path.is_relative_to(project.scratch_dir)
    assert stat.S_IMODE(path.stat().st_mode) & 0o077 == 0
    image = path.read_bytes()
    assert image.startswith(b"\x89PNG\r\n\x1a\n")
    width, height = struct.unpack(">II", image[16:24])
    assert shot["png"] == {"width": width, "height": height, "bytes": len(image)}
    return shot


def blue_center(shot):
    # Locate the target only in the saved PNG, independent of the DOM.
    data = base64.b64encode(Path(shot["path"]).read_bytes()).decode()
    return js("""(async()=>{
        const image=new Image();
        image.src="data:image/png;base64,""" + data + """";
        await image.decode();
        const c=document.createElement("canvas"), ctx=c.getContext("2d");
        const w=c.width=image.width, h=c.height=image.height;
        ctx.drawImage(image,0,0);
        const pixels=ctx.getImageData(0,0,w,h).data;
        let l=w,r=-1,t=h,b=-1;
        for(let i=0;i<pixels.length;i+=4){
          if(pixels[i]<10 && pixels[i+1]<10 && pixels[i+2]>245){
            const x=(i/4)%w, y=Math.floor(i/4/w);
            l=Math.min(l,x);r=Math.max(r,x);t=Math.min(t,y);b=Math.max(b,y);
          }
        }
        if (r<0) throw Error("blue target missing");
        return [(l+r+1)/2,(t+b+1)/2]
    })()""")


@pytest.mark.parametrize("device,meta", [("desktop", True), ("mobile", True),
                                          ("mobile", False)])
@pytest.mark.parametrize("mode", ["viewport", "full_page", "element"])
def test_png_to_mouse(project, device, meta, mode):
    ok(bt.browser_open(url="about:blank", device=device))
    if meta:
        js("""document.head.innerHTML='<meta name="viewport" content="width=device-width,initial-scale=1">';true""")
    js("""document.body.innerHTML=`<style>body{margin:0;height:2900px}
        #crop{position:absolute;top:590.5px;left:34.25vw;width:200.5px;height:132.25px}
        #target{position:absolute;top:38px;left:87px;width:60px;height:50px;background:blue}
        </style><div id=crop><div id=target></div></div>`;
        target.onclick=e=>window.hit=[e.isTrusted,e.clientX,e.clientY];
        scrollTo(0,400);true""")
    js("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(true))))")
    options = {"viewport": {}, "full_page": {"full_page": True},
               "element": {"selector": "#crop"}}[mode]
    for limit in (None, 160 if mode == "element" else 1024):
        shot = snap(project, **options, max_dim=limit)
        assert shot["mode"] == mode and shot["tab"] == "t1"
        png = shot["png"]
        if limit:
            assert max(png["width"], png["height"]) == limit
        cap, view = shot["capture_css"], shot["viewport_css"]
        assert shot["scroll_css"]["y"] == js("scrollY")
        assert view["top"] == js("visualViewport.pageTop")
        assert view["width"] == pytest.approx(js("visualViewport.width"))
        assert shot["visual_scale"] == pytest.approx(js("visualViewport.scale"))
        assert shot["device_pixel_ratio"] == js("devicePixelRatio")
        if mode != "element":
            assert view["top"] == 400
        if mode == "viewport":
            assert cap == view
        if mode == "full_page":
            assert cap["top"] == 0 and cap["height"] == 2900
        if mode == "element":
            assert cap["top"] == 590.5 and cap["width"] == 200.5
        col, row = blue_center(shot)
        x = cap["left"] + col * cap["width"] / png["width"] - view["left"]
        y = cap["top"] + row * cap["height"] / png["height"] - view["top"]
        js("window.hit=null")
        ok(bt.browser_mouse(action="click", x=x, y=y, navigation_start_seconds=0))
        assert js("window.hit") == [True, int(x), int(y)]


def test_fixed_footer_on_scrolled_viewport(project):
    ok(bt.browser_open(url="about:blank"))
    js("""document.body.style.cssText="margin:0;width:4000px;height:3500px";
        document.body.innerHTML='<div style="position:fixed;right:40px;bottom:10px;width:60px;height:26px;background:blue"></div>';
        scrollTo(300,400);true""")
    shot = snap(project, max_dim=1024)
    view = shot["viewport_css"]
    assert [view["left"], view["top"]] == [300, 400]
    col, row = blue_center(shot)
    assert col * view["width"] / shot["png"]["width"] == pytest.approx(view["width"]-70, abs=2)
    assert row * view["height"] / shot["png"]["height"] == pytest.approx(view["height"]-23, abs=2)
    assert js("[scrollX,scrollY]") == [300, 400]


def test_nested_delayed_element_and_no_upscaling(project):
    ok(bt.browser_open(url="about:blank"))
    js("""document.body.innerHTML=`<button class=choice style="visibility:hidden">first</button>
        <div id=panel style="height:90px;overflow:auto;scroll-behavior:smooth">
        <div style="height:1200px"></div></div>`;
        setTimeout(()=>panel.insertAdjacentHTML('beforeend',
           '<div class=choice style="height:48px;width:64px;background:blue"></div>'),180);
        document.querySelectorAll=()=>[];
        Element.prototype.getBoundingClientRect=()=>({width:1,height:1});
        true""")
    shot = snap(project, selector=".choice", max_dim=2000)
    assert js("panel.scrollTop>0") is True
    assert [shot["png"]["width"],shot["png"]["height"]] == [64,48]
    assert blue_center(shot) == [32,24]


@pytest.mark.parametrize("width,height", [(2000, 24000), (6000, 6000)])
def test_size_limits_and_scaled_full_page(project, width, height):
    ok(bt.browser_open(url="about:blank"))
    js(f'document.body.style.cssText="margin:0;width:{width}px;height:{height}px";true')
    result = bt.browser_screenshot(full_page=True, project_ctx=project)
    assert result.is_error and "max_dim" in str(result), result
    assert not list(project.scratch_dir.iterdir())
    shot = snap(project, full_page=True, max_dim=1000)
    assert shot["png"]["height"] == 1000
    assert shot["capture_css"]["height"] == height


def test_destination_checks_before_scroll_and_atomic_overwrite(project, tmp_path):
    ok(bt.browser_open(url="about:blank"))
    js("""document.body.innerHTML='<button id=far style="position:absolute;top:2000px">Go</button>';true""")
    original = project.scratch_dir / "shot.png"
    original.write_bytes(b"keep")
    (project.scratch_dir / "outside").symlink_to(tmp_path, target_is_directory=True)
    for opts in [{"save_to": "../bad.png"}, {"save_to": "outside/bad.png"},
                 {"save_to": "shot.png"}, {"save_to": "bad.png", "selector": "["}]:
        opts.setdefault("selector", "#far")
        result = bt.browser_screenshot(project_ctx=project, **opts)
        assert result.is_error and result.category == "validation", result
    assert js("scrollY") == 0
    assert not (tmp_path / "bad.png").exists()
    assert original.read_bytes() == b"keep"
    with original.open("rb") as old:
        changed = snap(project, selector="#far", save_to="shot.png", overwrite=True)
        assert old.read() == b"keep"
    assert Path(changed["path"]) == original and js("scrollY") > 0
    assert not list(project.scratch_dir.glob("*.tmp"))
    first = snap(project)
    second = snap(project)
    assert first["path"] != second["path"]
    assert Path(first["path"]).parent == project.scratch_dir / "browser"


def test_destination_changes_during_capture(project):
    import threading

    ok(bt.browser_open(url="about:blank"))
    js("""setTimeout(()=>document.body.innerHTML='<button id=late>Ready</button>',650);true""")
    target = project.scratch_dir / "new.png"
    writer = threading.Timer(.15, target.write_bytes, args=(b"another writer",))
    writer.start()
    try:
        result = bt.browser_screenshot(selector="#late", save_to="new.png",
                                       project_ctx=project, timeout_seconds=4)
    finally:
        writer.join()
    assert result.is_error and "exists" in str(result), result
    assert target.read_bytes() == b"another writer"


def test_missing_selector_timeout_does_not_replace_file(project):
    ok(bt.browser_open(url="about:blank"))
    original = project.scratch_dir / "known.png"
    original.write_bytes(b"keep")
    result = bt.browser_screenshot(selector="#missing", timeout_seconds=1,
                                   save_to="known.png", overwrite=True, project_ctx=project)
    assert result.is_error and "deadline" in str(result), result
    assert original.read_bytes() == b"keep"
    assert not bt.browser_screenshot().is_success


@pytest.mark.parametrize("change", [
    "far.replaceWith(far.cloneNode(true))",
    "location.replace('/page.html')",
])
def test_document_or_element_replaced_during_scroll(project, fixture_server, change):
    ok(bt.browser_open(url=fixture_server + "/page.html"))
    js("""document.body.innerHTML='<button id=far style="position:absolute;top:2000px">Go</button>';
          window.onscroll=()=>{""" + change + """};true""")
    result = bt.browser_screenshot(selector="#far", project_ctx=project, timeout_seconds=3)
    assert result.is_error, result
    assert not list(project.scratch_dir.iterdir())


def test_moving_element_never_publishes_unstable_geometry(project):
    ok(bt.browser_open(url="about:blank"))
    js("""document.body.innerHTML='<div id=move style="width:100px;height:80px"></div>';
          move.animate([{width:"100px"},{width:"900px"}],{iterations:Infinity,duration:3000});
          true""")
    result = bt.browser_screenshot(selector="#move", timeout_seconds=1, project_ctx=project)
    assert result.is_error, result
    assert not list(project.scratch_dir.iterdir())


def test_close_during_capture_cannot_fall_back_to_opener(project, fixture_server):
    ok(bt.browser_open(url=fixture_server + "/page.html"))
    js("window.open('/page.html');true")
    end = time.monotonic() + 4
    while "t2" not in ok(bt.browser_tabs()) and time.monotonic() < end:
        time.sleep(.05)
    ok(bt.browser_tabs(switch_to="t2"))
    ok(bt.browser_read(selector="#btn"))
    js("""document.body.innerHTML='<button id=far style="position:absolute;top:2000px">Go</button>';
          window.onscroll=()=>window.close();true""")
    result = bt.browser_screenshot(selector="#far", timeout_seconds=3, project_ctx=project)
    assert result.is_error and "closed" in str(result), result
    assert not list(project.scratch_dir.iterdir())
    assert snap(project)["tab"] == "t1"
