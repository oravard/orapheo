"""Windows keyboard: hotkey from the low-level hook, typing by SendInput (logic tested anywhere;
the Windows calls themselves are replaced)."""

import sys

import pytest

from aivoicecontrol.platform.base import PlatformError
from aivoicecontrol.platform.ptt import PttEvent
from aivoicecontrol.platform.windows.hotkey import WindowsHotkey
from aivoicecontrol.platform.windows.keys import key_name, vk_code
from aivoicecontrol.platform.windows.sendinput import (
    KEYEVENTF_KEYUP,
    KEYEVENTF_UNICODE,
    UNICODE_GAP_S,
    VK_BACK,
    VK_CAPITAL,
    VK_LCONTROL,
    VK_LMENU,
    VK_LSHIFT,
    VK_RETURN,
    SendInputInjector,
    chunks_for,
)

RCTRL, LCTRL, A = 0xA3, 0xA2, 0x41


def test_key_names_are_those_of_the_configuration():
    assert vk_code("KEY_RIGHTCTRL") == RCTRL and vk_code("key_rightshift") == 0xA1
    assert vk_code("KEY_F12") == 0x7B and vk_code("KEY_A") == A and vk_code("VK_0xff") == 0xFF
    assert vk_code("KEY_NOPE") is None and vk_code("VK_zz") is None
    assert key_name(RCTRL) == "KEY_RIGHTCTRL" and key_name(0x7B) == "KEY_F12" and key_name(0xFF) == "VK_0xff"
    with pytest.raises(PlatformError, match="Unknown key"):
        WindowsHotkey("KEY_NOPE")


@pytest.fixture
def hotkey():
    """The hotkey fed by hand, as the hook's worker thread does."""
    key = WindowsHotkey("KEY_RIGHTCTRL", min_hold_s=0.3)
    calls = []
    names = {PttEvent.START: "start", PttEvent.FINISH: "finish", PttEvent.CANCEL: "cancel"}
    names[PttEvent.DOUBLE_TAP] = "double"
    key._handlers = {event: (lambda n=name: calls.append(n)) for event, name in names.items()}
    key._on_other_key = lambda: calls.append("other")
    return key, calls


def test_held_hotkey_with_windows_repeats(hotkey):
    key, calls = hotkey
    key.feed(RCTRL, True, False, 1000)
    for t in (1300, 1330, 1360):  # Windows repeats the key-down while it is held
        key.feed(RCTRL, True, False, t)
    key.feed(RCTRL, False, False, 1500)
    assert calls == ["start", "finish"]


def test_short_tap_double_tap_and_shortcut(hotkey):
    key, calls = hotkey
    key.feed(RCTRL, True, False, 0)
    key.feed(RCTRL, False, False, 100)
    key.feed(RCTRL, True, False, 300)
    key.feed(RCTRL, False, False, 400)
    assert calls == ["start", "cancel", "start", "double"]
    calls.clear()
    key.feed(RCTRL, True, False, 5000)  # Ctrl+A: a shortcut, not a dictation
    key.feed(A, True, False, 5100)
    key.feed(A, False, False, 5150)
    key.feed(RCTRL, False, False, 5600)
    assert calls == ["start", "other", "cancel"]


def test_typed_by_a_program_is_ignored_modifiers_do_not_move_the_cursor(hotkey):
    key, calls = hotkey
    key.feed(A, True, True, 0)  # our own typing (SendInput)
    key.feed(RCTRL, True, True, 10)
    key.feed(LCTRL, True, False, 20)
    key.feed(LCTRL, False, False, 30)
    assert calls == []
    key.feed(A, True, False, 40)
    key.feed(A, True, False, 70)  # repeated: one « other key » only
    assert calls == ["other"]


# A tiny AZERTY: letters, « é » on its own key, « @ » with AltGr (Ctrl+Alt), « ^ » a dead key.
LAYOUT = {"a": (0x41, 0), "A": (0x41, 1), "é": (0x32, 0), "@": (0x30, 6), " ": (0x20, 0), "6": (0x36, 1)}


def resolve(char):
    return LAYOUT.get(char)


def scan(vk):
    return vk + 1000  # recognizable in the events


def test_layout_keys_with_their_modifiers():
    (chunk,) = chunks_for("aA@", resolve, scan)
    assert not chunk.unicode
    assert chunk.events == [
        (0x41, 1065, 0),
        (0x41, 1065, KEYEVENTF_KEYUP),
        (VK_LSHIFT, VK_LSHIFT + 1000, 0),
        (0x41, 1065, 0),
        (0x41, 1065, KEYEVENTF_KEYUP),
        (VK_LSHIFT, VK_LSHIFT + 1000, KEYEVENTF_KEYUP),
        (VK_LCONTROL, VK_LCONTROL + 1000, 0),
        (VK_LMENU, VK_LMENU + 1000, 0),
        (0x30, 1048, 0),
        (0x30, 1048, KEYEVENTF_KEYUP),
        (VK_LMENU, VK_LMENU + 1000, KEYEVENTF_KEYUP),
        (VK_LCONTROL, VK_LCONTROL + 1000, KEYEVENTF_KEYUP),
    ]


def test_characters_off_the_layout_go_alone_as_unicode():
    down, up = KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP
    chunks = chunks_for("a« ^\r\né😀", resolve, scan)  # « » and no-break spaces: not on it
    assert [c.unicode for c in chunks] == [False, True, False, True, False, True]
    assert chunks[1].events == [(0, ord("«"), down), (0, ord("«"), up)]
    assert chunks[3].events == [(0, ord("^"), down), (0, ord("^"), up)]  # not a dead key
    enter_then_e = [(VK_RETURN, 1013, 0), (VK_RETURN, 1013, KEYEVENTF_KEYUP), (0x32, 1050, 0)]
    assert chunks[4].events == [*enter_then_e, (0x32, 1050, KEYEVENTF_KEYUP)]
    assert [e[1] for e in chunks[5].events] == [0xD83D, 0xD83D, 0xDE00, 0xDE00]  # surrogates


class Clock:
    def __init__(self):
        self.now, self.slept = 0.0, []

    def sleep(self, s):
        self.slept.append(round(s, 4))
        self.now += s


def injector(sent, clock, caps=False, accepted=None):
    def send(events):
        sent.append(list(events))
        return len(events) if accepted is None else accepted

    return SendInputInjector(
        key_delay_s=0.001,
        send=send,
        layout=lambda: (resolve, scan),
        caps_lock=lambda: caps,
        sleep=clock.sleep,
        clock=lambda: clock.now,
    )


def test_unicode_characters_are_spaced_out_real_keys_are_not():
    sent, clock = [], Clock()
    injector(sent, clock).type_text("«»a«")
    assert [len(b) for b in sent] == [2, 2, 2, 2]
    # « then », 30 ms apart; then « again, 30 ms after », the real key « a » sent meanwhile
    assert clock.slept == pytest.approx([0.002, UNICODE_GAP_S, 0.002, 0.002, UNICODE_GAP_S - 0.002, 0.002])
    sent.clear()
    injector(sent, clock).type_text("a" * 40)  # real keys in batches of 64 events
    assert [len(b) for b in sent] == [64, 16]


def test_caps_lock_is_turned_off_while_typing_and_a_refusal():
    sent, clock = [], Clock()
    injector(sent, clock, caps=True).type_text("a")
    assert sent[0] == sent[-1] == [(VK_CAPITAL, 0, 0), (VK_CAPITAL, 0, KEYEVENTF_KEYUP)]
    sent.clear()
    injector(sent, clock, caps=True).type_text("«")  # Unicode only: Caps Lock does not matter
    assert len(sent) == 1
    sent.clear()
    injector(sent, clock).delete_backward(2)
    assert sent == [[(VK_BACK, 0, 0), (VK_BACK, 0, KEYEVENTF_KEYUP)] * 2]
    with pytest.raises(PlatformError, match="administrateur"):
        injector([], clock, accepted=0).type_text("a")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows structures")
def test_input_structure_has_the_windows_size():
    import ctypes

    from aivoicecontrol.platform.windows.sendinput import _INPUT

    assert ctypes.sizeof(_INPUT) == (40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28)


# --- Pasting through the clipboard ----------------------------------------------------------


class FakeClipboard:
    def __init__(self, contents, takes=True, taken_back=0, read_by=""):
        self.contents, self.takes, self.mine, self.log = contents, takes, False, []
        self.taken_back, self.read_by = taken_back, read_by  # VirtualBox's clipboard sharing

    def snapshot(self):
        self.log.append("snapshot")
        return list(self.contents)

    def offer(self, text, paster_pid):
        self.log.append(f"offer {text!r} to {paster_pid}")
        self.contents, self.mine = [(13, text)], True
        if self.taken_back:
            self.taken_back -= 1
            self.contents, self.mine = [(13, "vieille phrase")], False

    def wait_taken(self, timeout_s):
        self.log.append("wait")
        return self.takes

    def rendered_elsewhere(self):
        return self.read_by

    def owned(self):
        return self.mine

    def owner_name(self):
        return "VBoxTray"

    def restore(self, saved):
        self.log.append("restore")
        self.contents = saved


class FakeTimer:
    def __init__(self, delay, action):
        self.action, self.cancelled = action, False

    def start(self):
        timers.append(self)

    def cancel(self):
        self.cancelled = True


timers: list = []


def paster(clipboard, sent):
    from aivoicecontrol.platform.windows.clipboard import ClipboardInjector

    timers.clear()
    keys = injector(sent, Clock())
    return ClipboardInjector(keys, clipboard, front_pid=lambda: 42, timer=FakeTimer, sleep=lambda s: None)


def test_text_is_pasted_ctrl_held_until_taken_then_the_clipboard_comes_back():
    from aivoicecontrol.platform.windows.clipboard import VK_V

    sent, board = [], FakeClipboard([(1, b"mine")])
    p = paster(board, sent)
    p.type_text("l’an 2026 : « fête »\r\nsuite\tfin")
    assert board.log == [
        "snapshot",
        "offer 'l’an 2026 : « fête »' to 42",
        "wait",
        "offer 'suite' to 42",  # the clipboard is ours meanwhile: no second snapshot
        "wait",
        "offer 'fin' to 42",
        "wait",
    ]
    ctrl_v = [(VK_LCONTROL, 0, 0), (VK_V, 0, 0), (VK_V, 0, KEYEVENTF_KEYUP)]
    ctrl_up = [(VK_LCONTROL, 0, KEYEVENTF_KEYUP)]
    assert sent[:2] == [ctrl_v, ctrl_up]
    assert sent[2] == [(VK_RETURN, 0, 0), (VK_RETURN, 0, KEYEVENTF_KEYUP)]  # « \r\n »: one Enter
    assert [s[0][0] for s in sent[3:]] == [VK_LCONTROL, VK_LCONTROL, 0x09, VK_LCONTROL, VK_LCONTROL]
    p.type_text("encore")  # dictation goes on: the restoring is put off
    assert timers[0].cancelled and not timers[1].cancelled
    timers[1].action()
    assert board.contents == [(1, b"mine")] and board.log[-1] == "restore"


def test_a_copy_in_between_is_kept_and_ctrl_is_released_without_a_paste():
    board = FakeClipboard([(1, b"old")], takes=False)
    sent = []
    p = paster(board, sent)
    p.type_text("a")
    board.contents, board.mine = [(1, b"copied")], False  # the user copied something
    p.type_text("b")
    assert board.log.count("snapshot") == 2
    assert sent[-1] == [(VK_LCONTROL, 0, KEYEVENTF_KEYUP)]  # not pasted in time: Ctrl released
    timers[-1].action()
    assert board.contents == [(1, b"copied")]
    board.contents, board.mine = [(1, b"later")], False
    p.type_text("c")
    board.contents, board.mine = [(1, b"copied again")], False  # before the restoring
    timers[-1].action()
    assert board.contents == [(1, b"copied again")]


def test_clipboard_taken_back_by_virtualbox():
    """VirtualBox's clipboard sharing takes the clipboard back right after us: Ctrl+V would
    paste its contents (an old sentence, every time). Offered again; else typed key by key."""
    from aivoicecontrol.platform.windows.clipboard import OFFER_TRIES, VK_V

    sent, board = [], FakeClipboard([(1, b"x")], taken_back=1)
    paster(board, sent).type_text("bonjour")
    assert board.log.count("offer 'bonjour' to 42") == 2 and sent[0][:2] == [
        (VK_LCONTROL, 0, 0),
        (VK_V, 0, 0),
    ]
    sent, board = [], FakeClipboard([(1, b"x")], taken_back=OFFER_TRIES)
    paster(board, sent).type_text("ok")
    assert "wait" not in board.log and sent and all(e[0] != VK_LCONTROL for b in sent for e in b)  # typed


def test_text_read_by_another_program_first_ctrl_released_soon():
    """Read by VirtualBox before the window in front: the window pastes without asking us, so
    Ctrl is released after a short wait (held 2 s, the user's keys became shortcuts)."""
    sent, board = [], FakeClipboard([(1, b"x")], takes=False, read_by="VBoxTray")
    paster(board, sent).type_text("a")
    assert board.log.count("wait") == 1 and sent[-1] == [(VK_LCONTROL, 0, KEYEVENTF_KEYUP)]


def test_ctrl_release_is_retried():
    from aivoicecontrol.platform.windows.clipboard import ClipboardInjector

    class Keys:
        def __init__(self):
            self.sent, self.refusals = [], 1

        def send_events(self, events):
            if events == [(VK_LCONTROL, 0, KEYEVENTF_KEYUP)] and self.refusals:
                self.refusals -= 1
                raise PlatformError("refusé")
            self.sent.append(events)

    keys = Keys()
    ClipboardInjector(
        keys, FakeClipboard([]), front_pid=lambda: 1, timer=FakeTimer, sleep=lambda s: None
    ).type_text("a")
    assert keys.sent[-1] == [(VK_LCONTROL, 0, KEYEVENTF_KEYUP)]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows clipboard")
def test_windows_clipboard_hands_the_text_over_when_pasted():
    import ctypes
    import threading

    from aivoicecontrol.platform.windows.clipboard import CF_UNICODETEXT, WindowsClipboard, _dlls

    u, k = _dlls()
    board = WindowsClipboard()
    board.restore([(CF_UNICODETEXT, "avant".encode("utf-16-le") + b"\0\0")])
    saved = board.snapshot()
    board.offer("l’été « 2026 »", paster_pid=0)
    assert board.owned() and not board.wait_taken(0.05)
    pasted = []

    def paste():  # what an application does on Ctrl+V
        assert u.OpenClipboard(None)
        try:
            handle = u.GetClipboardData(CF_UNICODETEXT)
            pasted.append(ctypes.wstring_at(k.GlobalLock(handle)))
            k.GlobalUnlock(handle)
        finally:
            u.CloseClipboard()

    thread = threading.Thread(target=paste)
    thread.start()
    assert board.wait_taken(2)
    thread.join(2)
    assert pasted == ["l’été « 2026 »"]
    board.restore(saved)
    restored = dict(board.snapshot())
    assert restored[CF_UNICODETEXT].decode("utf-16-le").rstrip("\0") == "avant"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows windows")
def test_window_in_front_and_program_names():
    import os

    from aivoicecontrol.desktop import wayland
    from aivoicecontrol.platform.windows.desktop import program_of

    assert program_of(os.getpid()) in ("python", "python3", "pytest")
    window = wayland.front_window()  # none in an SSH session; the window in front at the desk
    assert window is None or (window.active and window.id.isdigit())


@pytest.mark.skipif(sys.platform != "win32", reason="Windows keyboard hook")
def test_keyboard_hook_is_set_again_and_stops(monkeypatch):
    import time

    from aivoicecontrol.platform.windows import hotkey

    monkeypatch.setattr(hotkey, "REHOOK_S", 0.05)
    hook = hotkey.KeyboardHook(lambda *key: None)
    hook.start()
    time.sleep(0.3)  # set again a few times
    assert hook._thread.is_alive()
    hook.stop()
    assert hook._thread is None


def test_without_a_console_warnings_go_to_a_file(tmp_path, monkeypatch):
    import logging

    from aivoicecontrol import __main__ as cli

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    handler = cli._log_file()
    try:
        handler.emit(logging.LogRecord("x", logging.WARNING, "", 0, "presse-papiers repris", None, None))
        handler.flush()
        assert "presse-papiers repris" in next(tmp_path.rglob("aivc.log")).read_text(encoding="utf-8")
    finally:
        handler.close()
