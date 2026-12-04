"""F8 / AC-14: browser_press sends one real key through Chrome (spec §8.3)."""
import sys
import time

import pytest

import browser_tools as bt
import zendriver_tools_state as state
from ayder_cli.core.result import ToolError, ToolSuccess
from zendriver_tools_format import untrusted_line

pytestmark = pytest.mark.browser

# (name, key, code, keyCode, location): the named keys of the first table,
# and a sample of the widened set (spec §8.3, "Key names").
NAMED = [(n, n, n, c, 0) for n, c in [
    ("Enter", 13), ("Escape", 27), ("Tab", 9), ("Backspace", 8),
    ("Delete", 46), ("ArrowUp", 38), ("ArrowDown", 40), ("ArrowLeft", 37),
    ("ArrowRight", 39), ("Home", 36), ("End", 35), ("PageUp", 33),
    ("PageDown", 34), ("Insert", 45), ("CapsLock", 20),
    ("MediaPlayPause", 179)]] + [
    (f"F{n}", f"F{n}", f"F{n}", 111 + n, 0) for n in range(1, 25)] + [
    ("Numpad5", "5", "Numpad5", 101, 3),
    ("NumpadEnter", "Enter", "NumpadEnter", 13, 3),
    # review M4: names outside the US layout
    ("Help", "Help", "Help", 47, 0),
    ("Clear", "Clear", "", 12, 0),
    ("Copy", "Copy", "Copy", 0, 0),
    ("ZoomIn", "ZoomIn", "", 0, 0),
    ("MediaPlay", "MediaPlay", "MediaPlay", 0, 0),
    ("Abort", "Cancel", "Abort", 3, 0),
    ("NumpadEqual", "=", "NumpadEqual", 0, 3),
    ("Sleep", "Standby", "Sleep", 95, 0),
    # phase 2 step 2.0: a key that is also a code, and the codes Chrome
    # does not know replaced by W3C's code for the key, or by none
    ("BrightnessDown", "BrightnessDown", "BrightnessDown", 0, 0),
    ("AltGraph", "AltGraph", "AltRight", 225, 2),
    ("Hiragana", "Hiragana", "Lang4", 242, 0),
    ("Katakana", "Katakana", "Lang3", 241, 0),
    ("NumpadHash", "#", "", 0, 3),
    ("NumpadStar", "*", "", 106, 3),
]


def _js(expr):
    async def work(ctx):
        return await state.tab.evaluate(expr)
    return state.run_call(work, timeout_s=10)


def _open(fixture_server, page):
    url = f"{fixture_server}/{page}"
    assert isinstance(bt.browser_open(url=url), ToolSuccess)
    return url


def test_every_named_key_arrives_trusted(fixture_server):
    """M14: each name in the table reaches the page with its DOM key, code
    and keyCode, as a trusted event."""
    url = _open(fixture_server, "keys.html")
    for name, key, code, key_code, location in NAMED:
        _js("window.__keys = []")
        r = bt.browser_press(key=name, selector="#k")
        assert isinstance(r, ToolSuccess), (name, r)
        assert _js("location.href") == url, name
        got = _js("window.__keys")
        assert got, name
        assert (got[0]["key"], got[0]["code"], got[0]["keyCode"],
                got[0]["location"]) == (key, code, key_code, location), (
                    name, got)
        assert got[0]["trusted"] is True, name


def test_aliases_and_characters_arrive(fixture_server):
    _open(fixture_server, "keys.html")
    _js("window.__keys = []")
    for name in ("Esc", "Up", "Del"):
        assert isinstance(bt.browser_press(key=name, selector="#k"), ToolSuccess)
    assert [k["key"] for k in _js("window.__keys")] == \
        ["Escape", "ArrowUp", "Delete"]
    _js("window.__keys = []; document.getElementById('k').value = ''")
    for ch in ("a", "Z", "7", "Space", "ş"):
        assert isinstance(bt.browser_press(key=ch, selector="#k"), ToolSuccess)
    keys = _js("window.__keys")
    assert [(k["key"], k["code"]) for k in keys] == [
        ("a", "KeyA"), ("Z", "KeyZ"), ("7", "Digit7"), (" ", "Space"),
        ("ş", "")]
    assert _js("document.getElementById('k').value") == "aZ7 ş"


def test_modifiers_reach_the_event(fixture_server):
    _open(fixture_server, "keys.html")
    _js("window.__keys = []")
    bt.browser_press(key="ArrowDown", selector="#k",
                     modifiers=["Shift", "Alt", "Control", "Meta"])
    k = _js("window.__keys")[0]
    assert (k["shift"], k["alt"], k["ctrl"], k["meta"]) == (True,) * 4


def test_escape_without_selector_closes_a_focus_trapping_modal(fixture_server):
    _open(fixture_server, "press.html")
    _js("window.__openModal()")
    assert _js("document.activeElement.id") == "m1"
    r = bt.browser_press(key="Esc")
    assert isinstance(r, ToolSuccess), r
    assert _js("window.__closed") is True
    assert _js("document.getElementById('modal').hidden") is True


def test_selector_is_focused_not_clicked_and_focus_opens_the_list(
        fixture_server):
    """AC-14, M13: focus() fires focus events (focus emulation), and no
    click is sent."""
    _open(fixture_server, "press.html")
    r = bt.browser_press(key="ArrowDown", selector="#combo")
    assert isinstance(r, ToolSuccess), r
    assert _js("document.activeElement.id") == "combo"
    assert _js("window.__clicks") == 0
    # The list opened on focus, before the key arrived.
    assert _js("window.__focusEvents") == [
        "focus", "focusin", "keydown:ArrowDown:list-open"]
    assert _js("document.getElementById('list').classList.contains('open')")


def test_focus_emulation_from_the_first_page(fixture_server):
    """Spec §8.3 (U7): every tab is set up with focus emulation, so the page
    has focus and focus() fires focus events even in a headless tab."""
    _open(fixture_server, "press.html")
    assert _js("document.hasFocus()") is True
    _js("window.__focusEvents = []; document.getElementById('combo').focus()")
    assert _js("window.__focusEvents") == ["focus", "focusin"]


def test_shift_tab_moves_focus_backwards(fixture_server):
    _open(fixture_server, "press.html")
    assert isinstance(bt.browser_press(key="Tab", selector="#a2"), ToolSuccess)
    assert _js("document.activeElement.id") == "a3"
    r = bt.browser_press(key="Tab", selector="#a2", modifiers=["Shift"])
    assert isinstance(r, ToolSuccess), r
    assert _js("document.activeElement.id") == "a1"


def test_enter_on_a_trusted_enter_box_waits_for_the_results(fixture_server):
    _open(fixture_server, "search.html")
    assert isinstance(bt.browser_type(selector="#q", value="muz"), ToolSuccess)
    r = bt.browser_press(key="Enter")          # the focus contract
    assert isinstance(r, ToolSuccess), r
    results = fixture_server + "/search_results.html?q=muz"
    assert str(r).split("\n") == [untrusted_line(results),
                                  f"t1 | {results} | Search Results"]
    assert _js("document.getElementById('results').textContent") == "results"


def test_enter_submits_a_native_form(fixture_server):
    _open(fixture_server, "press.html")
    r = bt.browser_press(key="Enter", selector="#fq")
    assert isinstance(r, ToolSuccess), r
    assert str(r).split("\n")[1].startswith(
        f"t1 | {fixture_server}/search_results.html?q= | Search Results")


def test_typing_then_tab_moves_on_from_the_typed_field(fixture_server):
    """The focus contract of browser_type (spec §8.3, plan 1.11)."""
    _open(fixture_server, "search.html")
    assert isinstance(bt.browser_type(selector="#q", value="x"), ToolSuccess)
    assert isinstance(bt.browser_press(key="Tab"), ToolSuccess)
    assert _js("document.activeElement.id") == "thief"


def test_a_key_that_starts_no_navigation_returns_quickly(fixture_server):
    url = _open(fixture_server, "press.html")
    t0 = time.monotonic()
    r = bt.browser_press(key="ArrowDown", selector="#a1")
    elapsed = time.monotonic() - t0
    assert isinstance(r, ToolSuccess), r
    assert elapsed < 1.5, elapsed
    assert str(r).split("\n") == [untrusted_line(url), f"t1 | {url} | Press"]


def test_missing_selector_waits_until_the_deadline(fixture_server):
    _open(fixture_server, "press.html")
    t0 = time.monotonic()
    r = bt.browser_press(key="Enter", selector="#never", timeout_seconds=2)
    assert isinstance(r, ToolError), r
    assert time.monotonic() - t0 < 5


def test_validation(fixture_server):
    r = bt.browser_press(key="Enter")
    assert isinstance(r, ToolError) and r.category == "validation"
    assert "No browser is running" in str(r)
    _open(fixture_server, "press.html")
    for kwargs in ({"key": "Ctrl+A"}, {"key": None},
                   {"key": "a", "modifiers": ["Ctrl"]},
                   {"key": "a", "modifiers": "Shift"},
                   {"key": "a", "selector": ""},
                   {"key": "a", "timeout_seconds": 0}):
        r = bt.browser_press(**kwargs)
        assert isinstance(r, ToolError) and r.category == "validation", kwargs
    r = bt.browser_press(key="Escap")
    assert "closest: Escape" in str(r)


# --- the editing table (spec §8.3, "Editing shortcuts") ---------------------

# The guard compares with the macOS system clipboard (osascript, pbpaste,
# pbcopy); elsewhere the clipboard tests are skipped (review M5).
macos_only = pytest.mark.skipif(
    sys.platform != "darwin",
    reason="the clipboard guard needs the macOS system clipboard")


@pytest.fixture
def clipboard_guard():
    """Headless Chrome keeps its own clipboard (step 1.10 probe), so these
    tests must never change the user's. Fails, after restoring a text-only
    clipboard, if one did."""
    import subprocess
    if sys.platform != "darwin":
        pytest.skip("the clipboard guard needs the macOS system clipboard")

    def snapshot():
        info = subprocess.run(["osascript", "-e", "clipboard info"],
                              capture_output=True, text=True).stdout
        data = subprocess.run(["pbpaste"], capture_output=True).stdout
        return info, data
    before = snapshot()
    yield
    after = snapshot()
    if after != before:
        text_only = all(t in ("«class utf8»", "«class ut16»", "string",
                              "Unicode text")
                        for t in [p.strip() for p in before[0].split(",")[0::2]
                                  if p.strip()])
        if text_only:
            subprocess.run(["pbcopy"], input=before[1])
        pytest.fail("a test changed the system clipboard"
                    + ("; restored" if text_only else "; NOT restored"))


def _value(id_):
    return _js(f"document.getElementById('{id_}').value")


def _caret_at_end(id_):
    _js(f"(() => {{ const e = document.getElementById('{id_}'); e.focus();"
        " e.setSelectionRange(e.value.length, e.value.length) })()")


def _press(key, selector=None, modifiers=None, commands=None):
    kwargs = {"key": key, "selector": selector, "modifiers": modifiers}
    if commands is not None:
        kwargs["commands"] = commands
    r = bt.browser_press(**kwargs)
    assert isinstance(r, ToolSuccess), (key, modifiers, r)


@pytest.mark.parametrize("mod", ["Control", "Meta"])
def test_select_all_then_backspace_empties_the_field(fixture_server, mod):
    _open(fixture_server, "editing.html")
    _press("a", "#e1", [mod])
    _press("Backspace")
    assert _value("e1") == ""
    assert _js("window.__inputs.e1") == 1        # the page saw the edit


def test_select_all_then_a_character_replaces_the_value(fixture_server):
    _open(fixture_server, "editing.html")
    _press("a", "#e1", ["Meta"])
    _press("x")
    assert _value("e1") == "x"


def test_select_all_then_delete_empties_a_contenteditable(fixture_server):
    _open(fixture_server, "editing.html")
    _press("a", "#ce", ["Control"])
    _press("Delete")
    assert _js("document.getElementById('ce').textContent") == ""


def test_plain_backspace_removes_one_character(fixture_server):
    _open(fixture_server, "editing.html")
    _caret_at_end("e1")
    _press("Backspace")
    assert _value("e1") == "hello worl"


def test_alt_backspace_deletes_a_word(fixture_server):
    _open(fixture_server, "editing.html")
    _caret_at_end("e1")
    _press("Backspace", modifiers=["Alt"])
    assert _value("e1") == "hello "


@pytest.mark.parametrize("mod", ["Control", "Meta"])
def test_undo_then_shift_redo(fixture_server, mod):
    _open(fixture_server, "editing.html")
    for ch in "ab":
        _press(ch, "#e2")
    assert _value("e2") == "ab"
    _press("z", modifiers=[mod])
    assert _value("e2") == ""                    # undo reverted the typing
    _press("z", modifiers=["Shift", mod])
    assert _value("e2") == "ab"                  # redo


def test_control_y_redoes(fixture_server):
    _open(fixture_server, "editing.html")
    _press("a", "#e2")
    _press("z", modifiers=["Control"])
    assert _value("e2") == ""
    _press("y", modifiers=["Control"])
    assert _value("e2") == "a"


@macos_only
def test_cut_then_paste_moves_the_text_once(fixture_server, clipboard_guard):
    _open(fixture_server, "editing.html")
    _press("a", "#e1", ["Meta"])
    _press("x", modifiers=["Meta"])
    assert _value("e1") == ""
    _press("v", "#e2", ["Control"])
    assert _value("e2") == "hello world"         # pasted exactly once
    assert _js("window.__inputs.e2") == 1


@macos_only
def test_shift_paste_pastes_plain_text(fixture_server, clipboard_guard):
    _open(fixture_server, "editing.html")
    _press("a", "#rich", ["Meta"])
    _press("c", modifiers=["Meta"])
    _press("v", "#styled", ["Meta"])
    _press("v", "#plain", ["Shift", "Meta"])
    assert "<b>" in _js("document.getElementById('styled').innerHTML")
    plain = _js("document.getElementById('plain').innerHTML")
    assert "<b>" not in plain and "bold" in plain


@macos_only
def test_a_prevented_shortcut_runs_no_command(fixture_server, clipboard_guard):
    _open(fixture_server, "editing.html")
    for mod in ("Meta", "Control"):
        _press("a", "#guard", [mod])
        _press("x", modifiers=[mod])
    assert _value("guard") == "keep me"
    assert _js("window.__inputs.guard") is None


@pytest.mark.parametrize("mod", ["Control", "Meta"])
def test_a_modified_character_outside_the_table_inserts_nothing(
        fixture_server, mod):
    _open(fixture_server, "editing.html")
    _caret_at_end("e1")
    _press("j", modifiers=[mod])
    assert _value("e1") == "hello world"


def test_commands_run_with_a_key_outside_the_table(fixture_server):
    _open(fixture_server, "editing.html")
    _press("F2", "#e1", commands=["selectAll"])
    assert _js("[document.getElementById('e1').selectionStart,"
               " document.getElementById('e1').selectionEnd]") == [0, 11]


def test_commands_replace_the_table_entry(fixture_server):
    _open(fixture_server, "editing.html")
    _caret_at_end("e1")
    # The table's Meta+Backspace deletes to the start of the line.
    _press("Backspace", modifiers=["Meta"], commands=["deleteBackward"])
    assert _value("e1") == "hello worl"
    _press("Backspace", modifiers=["Meta"])
    assert _value("e1") == ""


def test_commands_validation(fixture_server):
    _open(fixture_server, "editing.html")
    for bad in ("selectAll", [""], [1], {"a": 1}):
        r = bt.browser_press(key="a", commands=bad)
        assert isinstance(r, ToolError) and r.category == "validation", bad


def test_empty_commands_run_no_command(fixture_server):
    """Review L4: commands=[] replaces the table entry with nothing."""
    _open(fixture_server, "editing.html")
    _caret_at_end("e1")
    _press("a", modifiers=["Meta"], commands=[])   # no select-all
    _press("Backspace")
    assert _value("e1") == "hello worl"


def test_every_name_in_the_table_arrives_as_sent(fixture_server):
    """Phase 2 step 2.0 (re-check R1-R3): every name the table accepts is
    pressed once, and the page's keydown carries the key and code the table
    sends. Chrome turns a key or code it does not know into an empty one."""
    import zendriver_tools_keys as zk
    url = _open(fixture_server, "keys.html")
    wrong = []
    for name in zk._NAMES:
        k = zk.resolve_key(name)
        _js("document.getElementById('k').focus(); window.__keys = []")
        r = bt.browser_press(key=name, navigation_start_seconds=0)
        assert isinstance(r, ToolSuccess), (name, r)
        got = _js("window.__keys")
        if [(g["key"], g["code"]) for g in got] != [(k.key, k.code)]:
            wrong.append((name, (k.key, k.code), got))
    assert _js("location.href") == url
    assert not wrong, f"{len(wrong)} of {len(zk._NAMES)}: {wrong}"
