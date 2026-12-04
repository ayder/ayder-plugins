"""Real key presses through Chrome (spec §8.3, F8, D38): the key table, the
editing table, the validation of key names, modifiers and commands, and the
dispatch.

A key goes through Input.dispatchKeyEvent, key down then key up, so the page
sees trusted events (isTrusted true). Modifiers are an array of Control,
Shift, Alt and Meta, sent as CDP's bitmask, with no platform mapping.
zendriver's cdp module is passed in, so this module imports neither
zendriver nor ayder_cli.

Key names. A DOM KeyboardEvent.key name, a KeyboardEvent.code name (KeyA,
Digit1, ShiftRight, Numpad5 …), one of a few aliases, or any single
printable character. The US layout below follows Puppeteer's
USKeyboardLayout (Copyright Google Inc., Apache License 2.0), as carried in
Playwright's usKeyboardLayout.js (Copyright Microsoft Corporation, Apache
License 2.0). Changes:
- F13–F24, the media keys and the browser keys are added, with their
  Windows virtual-key codes.
- The numpad keys send what they send with NumLock on: Numpad5 is key "5",
  keyCode 101 (the sources send NumLock off: "Clear", 12).
- A modifier key's keyCode is its keyCode without location (Shift 16,
  Control 17, Alt 18).

Editing table. CDP key events alone run no editing shortcut on macOS, so the
key-down event carries `commands`. The table follows Chrome's macOS editing
bindings as listed in Playwright's macEditingCommands.js (Copyright Microsoft
Corporation, Apache License 2.0). As there, "insert…" commands are left out,
because the key's own text does the inserting, and the trailing ":" is
dropped. On top of it, Control and Meta both run the clipboard, undo,
redo and select-all entries, as they do on Windows and Linux.
"""
import difflib
from dataclasses import dataclass


class InvalidKey(Exception):
    """An unknown key name, or a bad modifiers or commands value (a
    validation error)."""


@dataclass(frozen=True)
class Key:
    key: str            # KeyboardEvent.key
    code: str           # KeyboardEvent.code
    key_code: int       # windowsVirtualKeyCode / keyCode
    text: str = None    # the text the key inserts, if any
    location: int = 0   # KeyboardEvent.location: 1 left, 2 right, 3 numpad
    shifted: str = None  # the key (and text) with Shift held


NUMPAD = 3

# code: (keyCode, key, shifted key, location). A key whose name is one
# character inserts it as text.
_LAYOUT = {
    "Escape": (27, "Escape", None, 0),
    **{f"F{n}": (111 + n, f"F{n}", None, 0) for n in range(1, 25)},
    "Backquote": (192, "`", "~", 0),
    **{f"Digit{d}": (48 + d, str(d), ")!@#$%^&*("[d], 0) for d in range(10)},
    "Minus": (189, "-", "_", 0),
    "Equal": (187, "=", "+", 0),
    "Backslash": (220, "\\", "|", 0),
    "Backspace": (8, "Backspace", None, 0),
    "Tab": (9, "Tab", None, 0),
    **{f"Key{c}": (ord(c), c.lower(), c, 0) for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"},
    "BracketLeft": (219, "[", "{", 0),
    "BracketRight": (221, "]", "}", 0),
    "CapsLock": (20, "CapsLock", None, 0),
    "Semicolon": (186, ";", ":", 0),
    "Quote": (222, "'", '"', 0),
    "Enter": (13, "Enter", None, 0),
    "ShiftLeft": (16, "Shift", None, 1),
    "Comma": (188, ",", "<", 0),
    "Period": (190, ".", ">", 0),
    "Slash": (191, "/", "?", 0),
    "ShiftRight": (16, "Shift", None, 2),
    "ControlLeft": (17, "Control", None, 1),
    "MetaLeft": (91, "Meta", None, 1),
    "AltLeft": (18, "Alt", None, 1),
    "Space": (32, " ", None, 0),
    "AltRight": (18, "Alt", None, 2),
    "MetaRight": (92, "Meta", None, 2),
    "ContextMenu": (93, "ContextMenu", None, 0),
    "ControlRight": (17, "Control", None, 2),
    "PrintScreen": (44, "PrintScreen", None, 0),
    "ScrollLock": (145, "ScrollLock", None, 0),
    "Pause": (19, "Pause", None, 0),
    "PageUp": (33, "PageUp", None, 0),
    "PageDown": (34, "PageDown", None, 0),
    "Insert": (45, "Insert", None, 0),
    "Delete": (46, "Delete", None, 0),
    "Home": (36, "Home", None, 0),
    "End": (35, "End", None, 0),
    "ArrowLeft": (37, "ArrowLeft", None, 0),
    "ArrowUp": (38, "ArrowUp", None, 0),
    "ArrowRight": (39, "ArrowRight", None, 0),
    "ArrowDown": (40, "ArrowDown", None, 0),
    "NumLock": (144, "NumLock", None, 0),
    "NumpadDivide": (111, "/", None, NUMPAD),
    "NumpadMultiply": (106, "*", None, NUMPAD),
    "NumpadSubtract": (109, "-", None, NUMPAD),
    "NumpadAdd": (107, "+", None, NUMPAD),
    **{f"Numpad{d}": (96 + d, str(d), None, NUMPAD) for d in range(10)},
    "NumpadDecimal": (110, ".", None, NUMPAD),
    "NumpadEnter": (13, "Enter", None, NUMPAD),
    # Media and browser keys (Windows virtual-key codes).
    "AudioVolumeMute": (173, "AudioVolumeMute", None, 0),
    "AudioVolumeDown": (174, "AudioVolumeDown", None, 0),
    "AudioVolumeUp": (175, "AudioVolumeUp", None, 0),
    "MediaTrackNext": (176, "MediaTrackNext", None, 0),
    "MediaTrackPrevious": (177, "MediaTrackPrevious", None, 0),
    "MediaStop": (178, "MediaStop", None, 0),
    "MediaPlayPause": (179, "MediaPlayPause", None, 0),
    "LaunchMail": (180, "LaunchMail", None, 0),
    "MediaSelect": (181, "LaunchMediaPlayer", None, 0),
    "LaunchApp1": (182, "LaunchApplication1", None, 0),
    "LaunchApp2": (183, "LaunchApplication2", None, 0),
    "BrowserBack": (166, "BrowserBack", None, 0),
    "BrowserForward": (167, "BrowserForward", None, 0),
    "BrowserRefresh": (168, "BrowserRefresh", None, 0),
    "BrowserStop": (169, "BrowserStop", None, 0),
    "BrowserSearch": (170, "BrowserSearch", None, 0),
    "BrowserFavorites": (171, "BrowserFavorites", None, 0),
    "BrowserHome": (172, "BrowserHome", None, 0),
}


def _make(code, key_code, key, shifted, location):
    text = "\r" if key == "Enter" else key if len(key) == 1 else None
    return Key(key, code, key_code, text, location, shifted)


_BY_CODE = {code: _make(code, *row) for code, row in _LAYOUT.items()}
# A DOM key name maps to its first (main, left-hand) code: "Shift" is
# ShiftLeft, "Enter" is Enter, "5" is Digit5, and a shifted character such
# as "A" or "!" is its key with that key and text (no Shift modifier added).
_BY_KEY = {}
for _k in _BY_CODE.values():
    if _k.location != NUMPAD:
        _BY_KEY.setdefault(_k.key, _k)
for _k in _BY_CODE.values():
    if _k.shifted and _k.location != NUMPAD:
        _BY_KEY.setdefault(_k.shifted, Key(
            _k.shifted, _k.code, _k.key_code, _k.shifted, 0, _k.shifted))

# The rest of the key and code names Chrome knows (review M4, phase 2 step
# 2.0): every KeyboardEvent.key value of Chromium's
# ui/events/keycodes/dom/dom_key_data.inc and every KeyboardEvent.code value
# of dom_code_data.inc that the layout above does not hold. They hold the
# W3C UI Events lists (https://www.w3.org/TR/uievents-key/,
# https://www.w3.org/TR/uievents-code/) and some more. Chrome turns a key or
# code it does not know into an empty one, so W3C names Chrome lacks are
# left out: the code values Hiragana, Katakana, NumpadHash, NumpadStar and
# Unidentified, and Puppeteer's SoftLeft, SoftRight, VolumeDown and VolumeUp.
# Left out too: Accel, which Chrome never sends in a key event, and the
# internal .AltGraphLatch. A named key types nothing. Its keyCode is the
# Windows virtual-key code where one is defined, else 0.
_W3C_KEYS = """
Unidentified Alt AltGraph CapsLock Control Fn FnLock Hyper Meta NumLock
ScrollLock Shift Super Symbol SymbolLock Enter Tab ArrowDown ArrowLeft
ArrowRight ArrowUp End Home PageDown PageUp Backspace Clear Copy CrSel Cut
Delete EraseEof ExSel Insert Paste Redo Undo Accept Again Attn Cancel
ContextMenu Escape Execute Find Help Pause Play Props Select ZoomIn ZoomOut
BrightnessDown BrightnessUp Eject LogOff Power PowerOff PrintScreen Hibernate
Standby WakeUp AllCandidates Alphanumeric CodeInput Compose Convert Dead
FinalMode GroupFirst GroupLast GroupNext GroupPrevious ModeChange
NextCandidate NonConvert PreviousCandidate Process SingleCandidate HangulMode
HanjaMode JunjaMode Eisu Hankaku Hiragana HiraganaKatakana KanaMode
KanjiMode Katakana Romaji Zenkaku ZenkakuHankaku Soft1 Soft2 Soft3 Soft4
ChannelDown ChannelUp Close MailForward MailReply MailSend MediaClose
MediaFastForward MediaPause MediaPlay MediaPlayPause MediaRecord MediaRewind
MediaStop MediaTrackNext MediaTrackPrevious New Open Print Save SpellCheck
Key11 Key12 AudioBalanceLeft AudioBalanceRight AudioBassBoostDown
AudioBassBoostToggle AudioBassBoostUp AudioFaderFront AudioFaderRear
AudioSurroundModeNext AudioTrebleDown AudioTrebleUp AudioVolumeDown
AudioVolumeUp AudioVolumeMute MicrophoneToggle MicrophoneVolumeDown
MicrophoneVolumeUp MicrophoneVolumeMute SpeechCorrectionList
SpeechInputToggle LaunchApplication1 LaunchApplication2 LaunchCalendar
LaunchContacts LaunchMail LaunchMediaPlayer LaunchMusicPlayer LaunchPhone
LaunchScreenSaver LaunchSpreadsheet LaunchWebBrowser LaunchWebCam
LaunchWordProcessor BrowserBack BrowserFavorites BrowserForward BrowserHome
BrowserRefresh BrowserSearch BrowserStop AppSwitch Call Camera CameraFocus
EndCall GoBack GoHome HeadsetHook LastNumberRedial Notification MannerMode
VoiceDial TV TV3DMode TVAntennaCable TVAudioDescription
TVAudioDescriptionMixDown TVAudioDescriptionMixUp TVContentsMenu
TVDataService TVInput TVInputComponent1 TVInputComponent2 TVInputComposite1
TVInputComposite2 TVInputHDMI1 TVInputHDMI2 TVInputHDMI3 TVInputHDMI4
TVInputVGA1 TVMediaContext TVNetwork TVNumberEntry TVPower TVRadioService
TVSatellite TVSatelliteBS TVSatelliteCS TVSatelliteToggle
TVTerrestrialAnalog TVTerrestrialDigital TVTimer AVRInput AVRPower
ColorF0Red ColorF1Green ColorF2Yellow ColorF3Blue ColorF4Grey ColorF5Brown
ClosedCaptionToggle Dimmer DisplaySwap DVR Exit FavoriteClear0
FavoriteClear1 FavoriteClear2 FavoriteClear3 FavoriteRecall0
FavoriteRecall1 FavoriteRecall2 FavoriteRecall3 FavoriteStore0
FavoriteStore1 FavoriteStore2 FavoriteStore3 Guide GuideNextDay
GuidePreviousDay Info InstantReplay Link ListProgram LiveContent Lock
MediaApps MediaAudioTrack MediaLast MediaSkipBackward MediaSkipForward
MediaStepBackward MediaStepForward MediaTopMenu NavigateIn NavigateNext
NavigateOut NavigatePrevious NextFavoriteChannel NextUserProfile OnDemand
Pairing PinPDown PinPMove PinPToggle PinPUp PlaySpeedDown PlaySpeedReset
PlaySpeedUp RandomToggle RcLowBattery RecordSpeedNext RfBypass
ScanChannelsToggle ScreenModeNext Settings SplitScreenToggle STBInput
STBPower Subtitle Teletext VideoModeNext Wink ZoomToggle
LaunchAssistant LaunchControlPanel MediaSkip ShiftLevel5 Soft5 Soft6 Soft7
Soft8
""".split()
_W3C_CODES = """
Backquote Backslash BracketLeft BracketRight Comma Digit0 Digit1 Digit2
Digit3 Digit4 Digit5 Digit6 Digit7 Digit8 Digit9 Equal IntlBackslash IntlRo
IntlYen KeyA KeyB KeyC KeyD KeyE KeyF KeyG KeyH KeyI KeyJ KeyK KeyL KeyM
KeyN KeyO KeyP KeyQ KeyR KeyS KeyT KeyU KeyV KeyW KeyX KeyY KeyZ Minus
Period Quote Semicolon Slash AltLeft AltRight Backspace CapsLock ContextMenu
ControlLeft ControlRight Enter MetaLeft MetaRight ShiftLeft ShiftRight Space
Tab Convert KanaMode Lang1 Lang2 Lang3 Lang4 Lang5 NonConvert Delete End
Help Home Insert PageDown PageUp ArrowDown ArrowLeft ArrowRight ArrowUp
NumLock Numpad0 Numpad1 Numpad2 Numpad3 Numpad4 Numpad5 Numpad6 Numpad7
Numpad8 Numpad9 NumpadAdd NumpadBackspace NumpadClear NumpadClearEntry
NumpadComma NumpadDecimal NumpadDivide NumpadEnter NumpadEqual
NumpadMemoryAdd NumpadMemoryClear NumpadMemoryRecall NumpadMemoryStore
NumpadMemorySubtract NumpadMultiply NumpadParenLeft NumpadParenRight
NumpadSubtract Escape Fn FnLock PrintScreen ScrollLock Pause
BrowserBack BrowserFavorites BrowserForward BrowserHome BrowserRefresh
BrowserSearch BrowserStop Eject LaunchApp1 LaunchApp2 LaunchMail
MediaPlayPause MediaSelect MediaStop MediaTrackNext MediaTrackPrevious Power
Sleep AudioVolumeDown AudioVolumeMute AudioVolumeUp WakeUp Hyper Super Turbo
Abort Resume Suspend Again Copy Cut Find Open Paste Props Select Undo
BrightnessDown BrightnessUp DisplayToggleIntExt KeyboardLayoutSelect
LaunchAssistant LaunchControlPanel LaunchScreenSaver MailForward MailReply
MailSend MediaFastForward MediaPause MediaPlay MediaRecord MediaRewind
SelectTask ShowAllWindows ZoomToggle
""".split() + [f"F{n}" for n in range(1, 25)]
# A code whose key is not its own name.
_CODE_KEY = {
    "Abort": "Cancel", "Sleep": "Standby", "Lang1": "HangulMode",
    "Lang2": "HanjaMode", "Lang3": "Katakana", "Lang4": "Hiragana",
    "Lang5": "ZenkakuHankaku", "IntlBackslash": "\\",
    "NumpadBackspace": "Backspace", "NumpadClear": "Clear",
    "NumpadClearEntry": "Clear", "NumpadComma": ",", "NumpadEqual": "=",
    "NumpadParenLeft": "(", "NumpadParenRight": ")",
}
# A key whose code is not its own name: W3C's code for that key, where
# Chrome knows it.
_KEY_TO_CODE = {"Cancel": "Abort", "Standby": "Sleep", "Hiragana": "Lang4",
                "Katakana": "Lang3"}
# Windows virtual-key codes (keyCode) where one is defined.
_VIRTUAL_KEY = {
    "Cancel": 3, "Clear": 12, "Help": 47, "Select": 41, "Print": 42,
    "Execute": 43, "Accept": 30, "ModeChange": 31, "Convert": 28,
    "NonConvert": 29, "KanaMode": 21, "HangulMode": 21, "JunjaMode": 23,
    "FinalMode": 24, "HanjaMode": 25, "KanjiMode": 25, "Process": 229,
    "Attn": 246, "CrSel": 247, "ExSel": 248, "EraseEof": 249, "Play": 250,
    "ZoomToggle": 251, "Standby": 95, "Alphanumeric": 240, "Katakana": 241,
    "Hiragana": 242, "AltGraph": 225,
    "IntlBackslash": 226, "IntlRo": 193, "NumpadBackspace": 8,
    "NumpadClear": 12, "NumpadClearEntry": 12, "NumpadStar": 106,
}
# W3C code names Chrome lacks, kept as names: the key and text are sent on
# the numpad, with no code.
_NO_CODE = {"NumpadHash": "#", "NumpadStar": "*"}
_KEY_VALUES = set(_W3C_KEYS)
for _code in _W3C_CODES:
    if _code in _BY_CODE:
        continue
    _key = _CODE_KEY.get(_code, _code if _code in _KEY_VALUES
                         else "Unidentified")
    _BY_CODE[_code] = Key(
        _key, _code, _VIRTUAL_KEY.get(_code) or _VIRTUAL_KEY.get(_key, 0),
        _key if len(_key) == 1 else None,
        NUMPAD if _code.startswith("Numpad") else 0)
for _name in _W3C_KEYS:
    if _name not in _BY_KEY:
        _code = _KEY_TO_CODE.get(
            _name, _name if _name in _BY_CODE and _BY_CODE[_name].key == _name
            else "")
        _BY_KEY[_name] = Key(_name, _code, _VIRTUAL_KEY.get(_name, 0))
for _name, _key in _NO_CODE.items():
    _BY_CODE[_name] = Key(_key, "", _VIRTUAL_KEY.get(_name, 0), _key, NUMPAD)
# AltGr: W3C gives it the AltRight key (Chrome knows no AltGraph code).
_BY_KEY["AltGraph"] = Key("AltGraph", "AltRight", 225, None, 2)

ALIASES = {"Esc": "Escape", "Return": "Enter", "Del": "Delete", "Space": " ",
           "Up": "ArrowUp", "Down": "ArrowDown", "Left": "ArrowLeft",
           "Right": "ArrowRight"}

MODIFIERS = {"Alt": 1, "Control": 2, "Meta": 4, "Shift": 8}

_NAMES = sorted(set(_BY_CODE) | {k for k in _BY_KEY if len(k) > 1}
                | set(ALIASES))
_RULE = ("a key is a DOM KeyboardEvent.key name (Enter, Escape, ArrowDown, "
         "F1-F24 …), a code name (KeyA, Digit1, Numpad5, ShiftRight …), "
         "or one printable character")


def _character(ch):
    """A character outside the layout is inserted as text with no code
    (step 1.1 probe, for ş)."""
    return Key(ch, "", 0, ch)


def resolve_key(name):
    """The Key for a key name, a code name, an alias or one printable
    character. Raises InvalidKey naming the closest valid names."""
    if not isinstance(name, str) or not name:
        raise InvalidKey(f"key is required: {_RULE}")
    name = ALIASES.get(name, name)
    if name in _BY_KEY:
        return _BY_KEY[name]
    if name in _BY_CODE:
        return _BY_CODE[name]
    if len(name) == 1 and name.isprintable():
        return _character(name)
    folded = {n.lower(): n for n in _NAMES}
    close = ([folded[name.lower()]] if name.lower() in folded else
             difflib.get_close_matches(name, _NAMES, n=4, cutoff=0.6))
    hint = f"; closest: {', '.join(close)}" if close else ""
    raise InvalidKey(f"unknown key {name!r}{hint}. {_RULE[0].upper()}"
                     f"{_RULE[1:]}; modifiers go in `modifiers`")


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


def check_commands(commands):
    """None, or an array of editing command names, passed to Chrome
    unchecked (spec §8.3). Raises InvalidKey for any other value."""
    if commands is None:
        return None
    if not isinstance(commands, list) or not all(
            isinstance(c, str) and c for c in commands):
        raise InvalidKey(
            "commands must be an array of Chrome editing command names, "
            "such as [\"selectAll\"]")
    return list(commands)


# Chrome's macOS editing bindings, from Playwright's macEditingCommands
# (see the module docstring), keyed by "Shift+Control+Alt+Meta+<code>" in
# that modifier order, without the insert… commands and the trailing ":".
_MAC_EDITING = {
    "Backspace": "deleteBackward",
    "Escape": "cancelOperation",
    "ArrowUp": "moveUp",
    "ArrowDown": "moveDown",
    "ArrowLeft": "moveLeft",
    "ArrowRight": "moveRight",
    "F5": "complete",
    "Delete": "deleteForward",
    "Home": "scrollToBeginningOfDocument",
    "End": "scrollToEndOfDocument",
    "PageUp": "scrollPageUp",
    "PageDown": "scrollPageDown",
    "Shift+Backspace": "deleteBackward",
    "Shift+Escape": "cancelOperation",
    "Shift+ArrowUp": "moveUpAndModifySelection",
    "Shift+ArrowDown": "moveDownAndModifySelection",
    "Shift+ArrowLeft": "moveLeftAndModifySelection",
    "Shift+ArrowRight": "moveRightAndModifySelection",
    "Shift+F5": "complete",
    "Shift+Delete": "deleteForward",
    "Shift+Home": "moveToBeginningOfDocumentAndModifySelection",
    "Shift+End": "moveToEndOfDocumentAndModifySelection",
    "Shift+PageUp": "pageUpAndModifySelection",
    "Shift+PageDown": "pageDownAndModifySelection",
    "Shift+Numpad5": "delete",
    "Control+Tab": "selectNextKeyView",
    "Control+KeyA": "moveToBeginningOfParagraph",
    "Control+KeyB": "moveBackward",
    "Control+KeyD": "deleteForward",
    "Control+KeyE": "moveToEndOfParagraph",
    "Control+KeyF": "moveForward",
    "Control+KeyH": "deleteBackward",
    "Control+KeyK": "deleteToEndOfParagraph",
    "Control+KeyL": "centerSelectionInVisibleArea",
    "Control+KeyN": "moveDown",
    "Control+KeyO": "moveBackward",
    "Control+KeyP": "moveUp",
    "Control+KeyT": "transpose",
    "Control+KeyV": "pageDown",
    "Control+KeyY": "yank",
    "Control+Backspace": "deleteBackwardByDecomposingPreviousCharacter",
    "Control+ArrowUp": "scrollPageUp",
    "Control+ArrowDown": "scrollPageDown",
    "Control+ArrowLeft": "moveToLeftEndOfLine",
    "Control+ArrowRight": "moveToRightEndOfLine",
    "Shift+Control+Tab": "selectPreviousKeyView",
    "Shift+Control+KeyA": "moveToBeginningOfParagraphAndModifySelection",
    "Shift+Control+KeyB": "moveBackwardAndModifySelection",
    "Shift+Control+KeyE": "moveToEndOfParagraphAndModifySelection",
    "Shift+Control+KeyF": "moveForwardAndModifySelection",
    "Shift+Control+KeyN": "moveDownAndModifySelection",
    "Shift+Control+KeyP": "moveUpAndModifySelection",
    "Shift+Control+KeyV": "pageDownAndModifySelection",
    "Shift+Control+Backspace": "deleteBackwardByDecomposingPreviousCharacter",
    "Shift+Control+ArrowUp": "scrollPageUp",
    "Shift+Control+ArrowDown": "scrollPageDown",
    "Shift+Control+ArrowLeft": "moveToLeftEndOfLineAndModifySelection",
    "Shift+Control+ArrowRight": "moveToRightEndOfLineAndModifySelection",
    "Alt+Backspace": "deleteWordBackward",
    "Alt+Escape": "complete",
    "Alt+ArrowUp": ["moveBackward", "moveToBeginningOfParagraph"],
    "Alt+ArrowDown": ["moveForward", "moveToEndOfParagraph"],
    "Alt+ArrowLeft": "moveWordLeft",
    "Alt+ArrowRight": "moveWordRight",
    "Alt+Delete": "deleteWordForward",
    "Alt+PageUp": "pageUp",
    "Alt+PageDown": "pageDown",
    "Shift+Alt+Backspace": "deleteWordBackward",
    "Shift+Alt+Escape": "complete",
    "Shift+Alt+ArrowUp": "moveParagraphBackwardAndModifySelection",
    "Shift+Alt+ArrowDown": "moveParagraphForwardAndModifySelection",
    "Shift+Alt+ArrowLeft": "moveWordLeftAndModifySelection",
    "Shift+Alt+ArrowRight": "moveWordRightAndModifySelection",
    "Shift+Alt+Delete": "deleteWordForward",
    "Shift+Alt+PageUp": "pageUp",
    "Shift+Alt+PageDown": "pageDown",
    "Control+Alt+KeyB": "moveWordBackward",
    "Control+Alt+KeyF": "moveWordForward",
    "Control+Alt+Backspace": "deleteWordBackward",
    "Shift+Control+Alt+KeyB": "moveWordBackwardAndModifySelection",
    "Shift+Control+Alt+KeyF": "moveWordForwardAndModifySelection",
    "Shift+Control+Alt+Backspace": "deleteWordBackward",
    "Meta+NumpadSubtract": "cancel",
    "Meta+Backspace": "deleteToBeginningOfLine",
    "Meta+ArrowUp": "moveToBeginningOfDocument",
    "Meta+ArrowDown": "moveToEndOfDocument",
    "Meta+ArrowLeft": "moveToLeftEndOfLine",
    "Meta+ArrowRight": "moveToRightEndOfLine",
    "Shift+Meta+NumpadSubtract": "cancel",
    "Shift+Meta+Backspace": "deleteToBeginningOfLine",
    "Shift+Meta+ArrowUp": "moveToBeginningOfDocumentAndModifySelection",
    "Shift+Meta+ArrowDown": "moveToEndOfDocumentAndModifySelection",
    "Shift+Meta+ArrowLeft": "moveToLeftEndOfLineAndModifySelection",
    "Shift+Meta+ArrowRight": "moveToRightEndOfLineAndModifySelection",
}
# Clipboard, undo, redo and select-all, with Control and with Meta (spec
# §8.3). These replace the macOS Control entries for a, v and y.
for _mod in ("Control", "Meta"):
    _MAC_EDITING.update({
        f"{_mod}+KeyA": "selectAll",
        f"{_mod}+KeyC": "copy",
        f"{_mod}+KeyX": "cut",
        f"{_mod}+KeyV": "paste",
        f"{_mod}+KeyZ": "undo",
        f"Shift+{_mod}+KeyZ": "redo",
        f"Shift+{_mod}+KeyV": "pasteAndMatchStyle",
    })
_MAC_EDITING["Control+KeyY"] = "redo"


def editing_commands(key, mask):
    """The editing table's commands for `key` pressed with `mask`."""
    if not key.code:
        return []
    parts = [m for m in ("Shift", "Control", "Alt", "Meta")
             if mask & MODIFIERS[m]]
    entry = _MAC_EDITING.get("+".join(parts + [key.code]), [])
    return [entry] if isinstance(entry, str) else list(entry)


async def dispatch(tab, cdp, key, mask=0, commands=None):
    """Press `key` once: key down, then key up.

    - Shift with a key that has a shifted form sends that form ("KeyA" with
      Shift is "A").
    - A key that inserts text sends it with the key down (keyDown), unless
      Control, Alt or Meta is held; any other key is a rawKeyDown.
    - The key down carries `commands` when given (even []), otherwise the
      editing table's entry. A page that calls preventDefault() on keydown
      stops them, as it stops a real key."""
    name, text = key.key, key.text
    if mask & MODIFIERS["Shift"] and key.shifted:
        name = key.shifted
        text = key.shifted if text else None
    if mask & (MODIFIERS["Alt"] | MODIFIERS["Control"] | MODIFIERS["Meta"]):
        text = None
    if commands is None:
        commands = editing_commands(key, mask)
    common = dict(key=name, code=key.code,
                  windows_virtual_key_code=key.key_code,
                  native_virtual_key_code=key.key_code, modifiers=mask,
                  location=key.location, is_keypad=key.location == NUMPAD)
    await tab.send(cdp.input_.dispatch_key_event(
        type_="keyDown" if text else "rawKeyDown", text=text,
        unmodified_text=text, commands=commands or None, **common))
    await tab.send(cdp.input_.dispatch_key_event(type_="keyUp", **common))
