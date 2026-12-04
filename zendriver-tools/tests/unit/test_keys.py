"""F8 key names and modifiers (spec §8.3): aliases, validation and the
modifier bitmask. Which keys reach a page is tested in the browser
(test_press.py), not by restating the table here (M14)."""
import pytest

import zendriver_tools_keys as zk


@pytest.mark.parametrize("alias, name", [
    ("Esc", "Escape"), ("Return", "Enter"), ("Del", "Delete"), ("Space", " "),
    ("Up", "ArrowUp"), ("Down", "ArrowDown"), ("Left", "ArrowLeft"),
    ("Right", "ArrowRight"),
])
def test_aliases_map_to_dom_names(alias, name):
    assert zk.resolve_key(alias) == zk.resolve_key(name)
    assert zk.resolve_key(alias).key == name


def test_single_printable_characters():
    assert zk.resolve_key("a").key == "a" and zk.resolve_key("a").text == "a"
    assert zk.resolve_key("ş").text == "ş"
    assert zk.resolve_key(" ").code == "Space"


@pytest.mark.parametrize("bad, closest", [
    ("Escap", "Escape"), ("enter", "Enter"), ("PageDwn", "PageDown"),
    ("numpad5", "Numpad5"), ("Ctrl+A", None), ("ab", None),
])
def test_unknown_names_name_the_closest_valid_ones(bad, closest):
    """Spec §8.3: an unknown name is a validation error naming the closest
    valid names, not the whole list."""
    with pytest.raises(zk.InvalidKey) as e:
        zk.resolve_key(bad)
    msg = str(e.value)
    assert repr(bad) in msg
    if closest:
        assert closest in msg
    assert "printable character" in msg
    assert len(msg) < 400


@pytest.mark.parametrize("bad", ["", "\n", None, 5])
def test_missing_or_non_text_names_are_refused(bad):
    with pytest.raises(zk.InvalidKey):
        zk.resolve_key(bad)


def test_numpad_names_carry_the_numpad_location():
    for name in ("Numpad5", "NumpadEnter", "NumpadAdd", "NumpadDecimal"):
        assert zk.resolve_key(name).location == 3, name
    assert zk.resolve_key("5").location == 0
    assert zk.resolve_key("Enter").location == 0


def test_code_names_and_modifier_keys():
    assert zk.resolve_key("KeyA") == zk.resolve_key("a")
    assert zk.resolve_key("Shift").location == 1
    assert zk.resolve_key("ShiftRight").location == 2


def test_modifier_bitmask():
    assert zk.modifier_mask(None) == 0
    assert zk.modifier_mask([]) == 0
    assert zk.modifier_mask(["Alt"]) == 1
    assert zk.modifier_mask(["Control"]) == 2
    assert zk.modifier_mask(["Meta"]) == 4
    assert zk.modifier_mask(["Shift"]) == 8
    assert zk.modifier_mask(["Shift", "Control", "Shift"]) == 10


@pytest.mark.parametrize("bad", ["Shift", ["Ctrl"], ["shift"], [1], {"Shift": 1}])
def test_bad_modifiers(bad):
    with pytest.raises(zk.InvalidKey, match="Control, Shift, Alt"):
        zk.modifier_mask(bad)


@pytest.mark.parametrize("bad", ["selectAll", [""], [1], {"a": 1}])
def test_bad_commands(bad):
    with pytest.raises(zk.InvalidKey, match="commands"):
        zk.check_commands(bad)


def test_commands_pass_through_unchecked():
    assert zk.check_commands(None) is None
    assert zk.check_commands([]) == []
    assert zk.check_commands(["selectAll", "noSuchCommand"]) == [
        "selectAll", "noSuchCommand"]
