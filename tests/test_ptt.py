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
