import pytest
from pynput.keyboard import Key, KeyCode

from voixflash import hotkeys
from voixflash.ptt import Action, PushToTalk


def ptt(target=Key.alt_r, handsfree=False):
    return PushToTalk(target, lambda: handsfree)


def test_hold_and_release():
    p = ptt()
    assert p.press(Key.alt_r, 0.0) is Action.START
    assert p.release(Key.alt_r, 1.0) is Action.STOP
    assert not p.active


def test_brief_tap_on_a_modifier_is_a_brush():
    p = ptt()
    p.press(Key.alt_r, 0.0)
    assert p.release(Key.alt_r, 0.1) is Action.CANCEL


def test_brief_tap_on_an_ordinary_key_is_a_short_word():
    p = ptt(Key.f5)
    p.press(Key.f5, 0.0)
    assert p.release(Key.f5, 0.1) is Action.STOP


def test_shortcut_with_the_modifier_cancels():
    p = ptt()
    p.press(Key.alt_r, 0.0)
    assert p.press(KeyCode.from_char("a"), 0.5) is Action.CANCEL
    assert p.release(Key.alt_r, 0.9) is None


def test_other_keys_do_not_cancel_an_ordinary_hotkey():
    p = ptt(Key.f5)
    p.press(Key.f5, 0.0)
    assert p.press(KeyCode.from_char("a"), 0.5) is None
    assert p.press(Key.esc, 0.6) is Action.CANCEL


def test_keyboard_repeat_is_ignored_but_a_lost_release_is_not():
    p = ptt(Key.f5)
    assert p.press(Key.f5, 0.0) is Action.START
    assert p.press(Key.f5, 0.1) is None
    p.reset()
    p.press(Key.f5, 10.0)
    p.release(Key.f5, 10.5)
    assert p.press(Key.f5, 20.0) is Action.START


def test_cancelled_hold_does_not_restart_on_repeat():
    p = ptt(Key.f5)
    p.press(Key.f5, 0.0)
    p.press(Key.esc, 0.5)
    assert p.press(Key.f5, 0.6) is None


def test_hands_free():
    p = ptt(Key.f5, handsfree=True)
    assert p.press(Key.f5, 0.0) is Action.START
    assert p.release(Key.f5, 0.1) is Action.LOCK
    assert p.locked
    assert p.press(KeyCode.from_char("a"), 1.0) is None
    assert p.press(Key.f5, 5.0) is Action.STOP
    assert p.release(Key.f5, 5.1) is None
    assert not p.active


def test_hands_free_keeps_the_held_behaviour():
    p = ptt(Key.f5, handsfree=True)
    p.press(Key.f5, 0.0)
    assert p.release(Key.f5, 1.0) is Action.STOP


@pytest.mark.parametrize("value", ["alt_r", "f5", "vk:50", "char:²"])
def test_hotkey_round_trip(value):
    assert hotkeys.serialize(hotkeys.parse(value)) == value


@pytest.mark.parametrize("value", ["", "vk:abc", "touche_inconnue", "char:"])
def test_unreadable_hotkey_falls_back(value):
    assert hotkeys.parse(value) == hotkeys.DEFAULT_KEY


def test_physical_code_wins_over_the_character():
    target = hotkeys.parse("vk:50")
    assert hotkeys.matches(KeyCode(vk=50, char="<"), target)
    assert not hotkeys.matches(KeyCode(vk=51, char="<"), target)
    assert not hotkeys.matches(Key.alt_r, target)
