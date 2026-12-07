from aivoicecontrol.platform.ptt import KEY_DOWN, KEY_REPEAT, KEY_UP, PttEvent, PushToTalkFilter

HOT, OTHER = 97, 46  # KEY_RIGHTCTRL, KEY_C


def make() -> PushToTalkFilter:
    return PushToTalkFilter(HOT, min_hold_s=0.3)


def test_long_press_starts_then_finishes():
    f = make()
    assert f.feed(HOT, KEY_DOWN, 10.0) is PttEvent.START
    assert f.active
    assert f.feed(HOT, KEY_UP, 11.5) is PttEvent.FINISH
    assert not f.active


def test_short_press_is_cancelled():
    f = make()
    assert f.feed(HOT, KEY_DOWN, 10.0) is PttEvent.START
    assert f.feed(HOT, KEY_UP, 10.1) is PttEvent.CANCEL


def test_min_hold_boundary_finishes():
    f = make()
    f.feed(HOT, KEY_DOWN, 10.0)
    assert f.feed(HOT, KEY_UP, 10.3) is PttEvent.FINISH


def test_autorepeat_is_ignored():
    f = make()
    f.feed(HOT, KEY_DOWN, 10.0)
    assert f.feed(HOT, KEY_REPEAT, 10.5) is None
    assert f.feed(HOT, KEY_REPEAT, 10.6) is None
    assert f.feed(HOT, KEY_UP, 12.0) is PttEvent.FINISH


def test_shortcut_cancels_and_release_is_silent():
    """Right Ctrl + C is a copy shortcut, not a dictation."""
    f = make()
    f.feed(HOT, KEY_DOWN, 10.0)
    assert f.feed(OTHER, KEY_DOWN, 10.4) is PttEvent.CANCEL
    assert f.feed(OTHER, KEY_UP, 10.5) is None
    assert f.feed(HOT, KEY_UP, 11.0) is None
    # The next press works normally again.
    assert f.feed(HOT, KEY_DOWN, 12.0) is PttEvent.START


def test_no_restart_while_aborted_hotkey_still_held():
    f = make()
    f.feed(HOT, KEY_DOWN, 10.0)
    f.feed(OTHER, KEY_DOWN, 10.2)
    assert f.feed(HOT, KEY_DOWN, 10.3) is None


def test_other_keys_ignored_when_idle():
    f = make()
    assert f.feed(OTHER, KEY_DOWN, 10.0) is None
    assert f.feed(OTHER, KEY_UP, 10.1) is None
    assert f.feed(HOT, KEY_UP, 10.2) is None  # stray release (pressed before we started)


def test_double_tap():
    """Two short taps: streaming dictation (the second one opened a capture, discarded too)."""
    f = make()
    assert f.feed(HOT, KEY_DOWN, 10.0) is PttEvent.START
    assert f.feed(HOT, KEY_UP, 10.1) is PttEvent.CANCEL
    assert f.feed(HOT, KEY_DOWN, 10.4) is PttEvent.START
    assert f.feed(HOT, KEY_UP, 10.5) is PttEvent.DOUBLE_TAP
    # a third tap starts a new pair
    f.feed(HOT, KEY_DOWN, 10.7)
    assert f.feed(HOT, KEY_UP, 10.8) is PttEvent.CANCEL


def test_taps_too_far_apart_or_split_are_single():
    f = make()
    f.feed(HOT, KEY_DOWN, 10.0)
    f.feed(HOT, KEY_UP, 10.1)
    f.feed(HOT, KEY_DOWN, 10.6)  # 0.5 s after the first release
    assert f.feed(HOT, KEY_UP, 10.7) is PttEvent.CANCEL
    f.feed(HOT, KEY_DOWN, 11.0)
    f.feed(HOT, KEY_UP, 11.1)
    f.feed(OTHER, KEY_DOWN, 11.2)  # another key between the taps
    f.feed(HOT, KEY_DOWN, 11.3)
    assert f.feed(HOT, KEY_UP, 11.4) is PttEvent.CANCEL


def test_tap_then_hold_is_a_dictation():
    f = make()
    f.feed(HOT, KEY_DOWN, 10.0)
    f.feed(HOT, KEY_UP, 10.1)
    f.feed(HOT, KEY_DOWN, 10.3)
    assert f.feed(HOT, KEY_UP, 11.5) is PttEvent.FINISH
    f.feed(HOT, KEY_DOWN, 11.7)  # (a hold is no first tap)
    assert f.feed(HOT, KEY_UP, 11.8) is PttEvent.CANCEL


def test_shortcut_on_the_second_tap_is_no_double_tap():
    f = make()
    f.feed(HOT, KEY_DOWN, 10.0)
    f.feed(HOT, KEY_UP, 10.1)
    f.feed(HOT, KEY_DOWN, 10.3)
    assert f.feed(OTHER, KEY_DOWN, 10.35) is PttEvent.CANCEL  # Right Ctrl + C
    assert f.feed(HOT, KEY_UP, 10.4) is None
