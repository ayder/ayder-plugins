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


# Review M4: the names the review's probe refused, all DOM key or code names.
REVIEW_NAMES = (
    "Clear Help Select Cancel Execute Print Power Eject Abort Convert "
    "NonConvert Open NumpadEqual Props Accept ModeChange Attn CrSel ExSel "
    "EraseEof Play ZoomOut Camera Call EndCall "
    "ZoomIn Copy Paste Cut Undo Redo Find MediaPlay MediaPause Sleep "
    "Fn IntlBackslash").split()

# A sample from each group of the W3C UI Events key and code lists.
W3C_SAMPLE = (
    "Hyper Super Symbol SymbolLock FnLock Again BrightnessDown BrightnessUp "
    "LogOff PowerOff Hibernate Standby WakeUp AllCandidates Alphanumeric "
    "CodeInput Compose Dead FinalMode GroupFirst GroupNext NextCandidate "
    "Process SingleCandidate HangulMode HanjaMode JunjaMode Eisu Hankaku "
    "Hiragana HiraganaKatakana KanaMode KanjiMode Katakana Romaji Zenkaku "
    "ZenkakuHankaku Soft1 Soft4 ChannelDown ChannelUp Close MailForward "
    "MailReply MailSend MediaClose MediaFastForward MediaRecord MediaRewind "
    "New Save SpellCheck Key11 Key12 AudioBalanceLeft AudioBassBoostDown "
    "AudioFaderFront AudioSurroundModeNext AudioTrebleUp MicrophoneToggle "
    "MicrophoneVolumeMute SpeechCorrectionList SpeechInputToggle "
    "LaunchCalendar LaunchContacts LaunchMusicPlayer LaunchPhone "
    "LaunchScreenSaver LaunchSpreadsheet LaunchWebBrowser LaunchWebCam "
    "LaunchWordProcessor LaunchApplication1 LaunchMediaPlayer AppSwitch "
    "CameraFocus GoBack GoHome HeadsetHook LastNumberRedial Notification "
    "MannerMode VoiceDial TV TV3DMode TVInputHDMI1 TVPower TVTimer AVRInput "
    "AVRPower ColorF0Red ColorF5Brown ClosedCaptionToggle Dimmer DisplaySwap "
    "DVR Exit FavoriteClear0 FavoriteRecall3 FavoriteStore2 Guide "
    "GuideNextDay Info InstantReplay Link ListProgram LiveContent Lock "
    "MediaApps MediaAudioTrack MediaLast MediaSkipBackward MediaStepForward "
    "MediaTopMenu NavigateIn NavigateOut NextFavoriteChannel NextUserProfile "
    "OnDemand Pairing PinPDown PinPToggle PlaySpeedDown PlaySpeedReset "
    "RandomToggle RcLowBattery RecordSpeedNext RfBypass ScanChannelsToggle "
    "ScreenModeNext Settings SplitScreenToggle STBInput STBPower Subtitle "
    "Teletext VideoModeNext Wink ZoomToggle Unidentified "
    # code values
    "IntlRo IntlYen Lang1 Lang2 Lang3 Lang4 Lang5 NumpadBackspace "
    "NumpadClear NumpadClearEntry NumpadComma NumpadMemoryAdd "
    "NumpadMemoryClear NumpadMemoryRecall NumpadMemoryStore "
    "NumpadMemorySubtract NumpadParenLeft NumpadParenRight "
    "Resume Suspend Turbo F13 F24").split()


@pytest.mark.parametrize("name", REVIEW_NAMES + W3C_SAMPLE)
def test_every_w3c_key_and_code_name_is_accepted(name):
    k = zk.resolve_key(name)
    assert k.key and (k.key == name or k.code == name), (name, k)


def test_names_with_a_known_code_and_key():
    assert (zk.resolve_key("Abort").key, zk.resolve_key("Abort").code) == (
        "Cancel", "Abort")
    assert zk.resolve_key("Sleep").key == "Standby"
    assert zk.resolve_key("Standby").code == "Sleep"
    eq = zk.resolve_key("NumpadEqual")
    assert (eq.key, eq.text, eq.location) == ("=", "=", 3)
    assert zk.resolve_key("Help").key_code == 47
    assert zk.resolve_key("Clear").key_code == 12
    assert zk.resolve_key("Copy").text is None      # a named key types nothing


# Phase 2 step 2.0 (re-check R1-R3): the table follows Chromium's own lists,
# ui/events/keycodes/dom/dom_key_data.inc and dom_code_data.inc.
CHROME_ONLY = (
    "LaunchAssistant LaunchControlPanel MediaSkip ShiftLevel5 Soft5 Soft6 "
    "Soft7 Soft8 "
    # code values
    "BrightnessDown BrightnessUp DisplayToggleIntExt KeyboardLayoutSelect "
    "LaunchScreenSaver MailForward MailReply MailSend MediaFastForward "
    "MediaPause MediaPlay MediaRecord MediaRewind SelectTask ShowAllWindows "
    "ZoomToggle").split()


@pytest.mark.parametrize("name", CHROME_ONLY)
def test_names_chrome_knows_are_accepted(name):
    k = zk.resolve_key(name)
    assert k.key and (k.key == name or k.code == name), (name, k)


def test_a_key_that_is_also_a_code_is_sent_with_it():
    for name in ("BrightnessDown", "MediaPlay", "MailSend", "LaunchAssistant",
                 "ZoomToggle"):
        k = zk.resolve_key(name)
        assert (k.key, k.code) == (name, name), k


@pytest.mark.parametrize("name, closest", [
    ("SoftLeft", "ShiftLeft"), ("SoftRight", "ShiftRight"),
    ("VolumeDown", "AudioVolumeDown"), ("VolumeUp", "AudioVolumeUp")])
def test_names_chrome_does_not_know_are_refused(name, closest):
    """R1: Chrome sends an empty key for these Android names."""
    with pytest.raises(zk.InvalidKey) as e:
        zk.resolve_key(name)
    assert closest in str(e.value), str(e.value)


@pytest.mark.parametrize("name, key, code, location", [
    ("AltGraph", "AltGraph", "AltRight", 2),
    ("Hiragana", "Hiragana", "Lang4", 0),
    ("Katakana", "Katakana", "Lang3", 0),
    ("NumpadHash", "#", "", 3),
    ("NumpadStar", "*", "", 3),
    ("Unidentified", "Unidentified", "", 0)])
def test_codes_chrome_does_not_know_are_not_sent(name, key, code, location):
    """R3: a code Chrome does not know reaches the page empty. Such a name
    is sent with the code W3C gives that key, or with none."""
    k = zk.resolve_key(name)
    assert (k.key, k.code, k.location) == (key, code, location), k
