"""Real key presses through Chrome (spec §8.3, F8, D38): the key table, the
validation of key names and modifiers, and the dispatch.

A key goes through Input.dispatchKeyEvent, key down then key up, so the page
sees trusted events (isTrusted true). Key names are DOM KeyboardEvent.key
names, a few common aliases, or one printable character. Modifiers are an
array of Control, Shift, Alt and Meta, sent as CDP's bitmask, with no
platform mapping. zendriver's cdp module is passed in, so this module
imports neither zendriver nor ayder_cli.
"""
from dataclasses import dataclass


class InvalidKey(Exception):
    """An unknown key name or a bad modifiers value (a validation error)."""


@dataclass(frozen=True)
class Key:
    key: str            # KeyboardEvent.key
    code: str           # KeyboardEvent.code
    key_code: int       # windowsVirtualKeyCode / keyCode
    text: str = None    # the text the key inserts, if any


_NAMED = {
    "Enter": Key("Enter", "Enter", 13, "\r"),
    "Escape": Key("Escape", "Escape", 27),
    "Tab": Key("Tab", "Tab", 9),
    "Backspace": Key("Backspace", "Backspace", 8),
    "Delete": Key("Delete", "Delete", 46),
    "ArrowUp": Key("ArrowUp", "ArrowUp", 38),
    "ArrowDown": Key("ArrowDown", "ArrowDown", 40),
    "ArrowLeft": Key("ArrowLeft", "ArrowLeft", 37),
    "ArrowRight": Key("ArrowRight", "ArrowRight", 39),
    "Home": Key("Home", "Home", 36),
    "End": Key("End", "End", 35),
    "PageUp": Key("PageUp", "PageUp", 33),
    "PageDown": Key("PageDown", "PageDown", 34),
}
_NAMED.update({f"F{n}": Key(f"F{n}", f"F{n}", 111 + n) for n in range(1, 13)})

ALIASES = {"Esc": "Escape", "Return": "Enter", "Del": "Delete", "Space": " ",
           "Up": "ArrowUp", "Down": "ArrowDown", "Left": "ArrowLeft",
           "Right": "ArrowRight"}

MODIFIERS = {"Alt": 1, "Control": 2, "Meta": 4, "Shift": 8}

VALID_NAMES = (
    "Enter, Escape, Tab, Backspace, Delete, ArrowUp, ArrowDown, ArrowLeft, "
    "ArrowRight, Home, End, PageUp, PageDown, F1-F12, or one printable "
    "character; aliases: Esc, Return, Del, Space, Up, Down, Left, Right")


def _character(ch):
    if ch == " ":
        return Key(" ", "Space", 32, " ")
    if "a" <= ch.lower() <= "z" and ch.isascii():
        return Key(ch, "Key" + ch.upper(), ord(ch.upper()), ch)
    if ch.isdigit() and ch.isascii():
        return Key(ch, "Digit" + ch, ord(ch), ch)
    return Key(ch, "", 0, ch)   # inserted as text, as the probe showed for ş


def resolve_key(name):
    """The Key for a DOM key name, an alias or one printable character.
    Raises InvalidKey listing the valid names."""
    if not isinstance(name, str) or not name:
        raise InvalidKey(f"key is required: {VALID_NAMES}")
    name = ALIASES.get(name, name)
    if name in _NAMED:
        return _NAMED[name]
    if len(name) == 1 and name.isprintable():
        return _character(name)
    raise InvalidKey(f"unknown key {name!r}; valid keys: {VALID_NAMES}")


def modifier_mask(modifiers):
    """CDP's modifier bitmask (Alt 1, Control 2, Meta 4, Shift 8) for an
    array of modifier names. Raises InvalidKey."""
    if modifiers is None:
        return 0
    if not isinstance(modifiers, list) or not all(
            isinstance(m, str) for m in modifiers):
        raise InvalidKey(
            "modifiers must be an array of Control, Shift, Alt and Meta")
    mask = 0
    for m in modifiers:
        if m not in MODIFIERS:
            raise InvalidKey(
                f"unknown modifier {m!r}; valid modifiers: Control, Shift, "
                "Alt, Meta")
        mask |= MODIFIERS[m]
    return mask


async def dispatch(tab, cdp, key, mask=0):
    """Press `key` once: key down, then key up. A key that inserts text
    sends it with the key down (keyDown), unless Control, Alt or Meta is
    held; any other key is a rawKeyDown."""
    text = key.text if not mask & (MODIFIERS["Alt"] | MODIFIERS["Control"]
                                   | MODIFIERS["Meta"]) else None
    await tab.send(cdp.input_.dispatch_key_event(
        type_="keyDown" if text else "rawKeyDown", key=key.key, code=key.code,
        windows_virtual_key_code=key.key_code,
        native_virtual_key_code=key.key_code, text=text, unmodified_text=text,
        modifiers=mask))
    await tab.send(cdp.input_.dispatch_key_event(
        type_="keyUp", key=key.key, code=key.code,
        windows_virtual_key_code=key.key_code,
        native_virtual_key_code=key.key_code, modifiers=mask))
