"""Layout-aware text injection through uinput (no real device needed)."""

import ctypes.util
import sys

import pytest

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="uinput is Linux-only")

from evdev import ecodes as e  # noqa: E402

from aivoicecontrol.platform.linux.uinput import UInputInjector  # noqa: E402
from aivoicecontrol.platform.linux.xkb import (  # noqa: E402
    CharMap,
    KeyStroke,
    LayoutName,
    _parse_cosmic,
    _parse_localectl,
    build_char_map,
)

needs_xkb = pytest.mark.skipif(not ctypes.util.find_library("xkbcommon"), reason="libxkbcommon missing")

SHIFT, ALTGR = e.KEY_LEFTSHIFT, e.KEY_RIGHTALT
FRENCH_TEXT = "Où êtes-vous ? À l'école, « Œuvre » : 3 € — c'est déjà l’été…\n"


@pytest.fixture(scope="module")
def fr_oss():
    return build_char_map(LayoutName("fr", "oss"))


@needs_xkb
def test_fr_oss_keys(fr_oss):
    assert fr_oss.strokes_for("a") == [KeyStroke(e.KEY_Q)]  # AZERTY
    assert fr_oss.strokes_for("A") == [KeyStroke(e.KEY_Q, (SHIFT,))]
    assert fr_oss.strokes_for("é") == [KeyStroke(e.KEY_2)]
    assert fr_oss.strokes_for("1") == [KeyStroke(e.KEY_1, (SHIFT,))]
    assert fr_oss.strokes_for("«") == [KeyStroke(e.KEY_Z, (ALTGR,))]
    assert fr_oss.strokes_for("É") == [KeyStroke(e.KEY_2, (SHIFT, ALTGR))]
    assert fr_oss.strokes_for("\n") == [KeyStroke(e.KEY_ENTER)]
    # The layout also defines KEY_EURO and keypad keys; applications may ignore those.
    assert fr_oss.strokes_for("€") == [KeyStroke(e.KEY_E, (ALTGR,))]
    assert fr_oss.strokes_for("+") == [KeyStroke(e.KEY_EQUAL, (SHIFT,))]


@needs_xkb
def test_only_main_block_keys_for_common_text(fr_oss):
    from aivoicecontrol.platform.linux.xkb import MAIN_BLOCK_KEYS

    text = FRENCH_TEXT.replace("\n", "") + "0123456789+-*/=%$#@&()[]{}<>|_~^`"
    for char in text:
        strokes = fr_oss.strokes_for(char)
        assert strokes and all(s.code in MAIN_BLOCK_KEYS for s in strokes), (char, strokes)


@needs_xkb
def test_fr_oss_types_all_french(fr_oss):
    extra = "ÀÂÇÈÊËÎÏÔÙÛÜŸæÆœŒ€«»’…  "
    assert [c for c in FRENCH_TEXT + extra if fr_oss.strokes_for(c) is None] == []


@needs_xkb
def test_missing_accented_letter_uses_dead_key():
    plain_fr = build_char_map(LayoutName("fr"))  # no "ê" key: circumflex dead key, then "e"
    assert plain_fr.strokes_for("ê") == [KeyStroke(e.KEY_LEFTBRACE), KeyStroke(e.KEY_E)]
    assert plain_fr.strokes_for("Ê") == [KeyStroke(e.KEY_LEFTBRACE), KeyStroke(e.KEY_E, (SHIFT,))]


@needs_xkb
def test_us_layout_has_no_accents():
    us = build_char_map(LayoutName("us"))
    assert us.strokes_for("a") == [KeyStroke(e.KEY_A)]
    assert us.strokes_for("é") is None


def test_parse_cosmic_config():
    text = (
        '(\n    rules: "",\n    model: "",\n    layout: "fr,us",\n    variant: "oss,",\n    options: None,\n)'
    )
    assert _parse_cosmic(text) == LayoutName("fr", "oss")
    assert _parse_cosmic('(layout: "", variant: "")') is None
    assert (
        _parse_cosmic('(layout: "de", variant: "", options: Some("compose:ralt"))').options == "compose:ralt"
    )


def test_parse_localectl():
    text = (
        "   System Locale: LANG=fr_FR.UTF-8\n       VC Keymap: fr-oss\n"
        "      X11 Layout: fr\n     X11 Variant: oss\n"
    )
    assert _parse_localectl(text) == LayoutName("fr", "oss")
    assert _parse_localectl("VC Keymap: n/a\n") is None


class FakeLeds:
    def __init__(self):
        self.on: list[int] = []

    def leds(self):
        return self.on


class FakeDevice:
    def __init__(self, codes):
        self.codes = codes
        self.events: list[tuple[int, int]] = []
        self.closed = False
        self.device = FakeLeds()  # the event node of the created device

    def write(self, etype, code, value):
        assert etype == e.EV_KEY
        assert code in self.codes, f"key {code} not declared in capabilities"
        self.events.append((code, value))

    def syn(self):
        pass

    def close(self):
        self.closed = True


class RecordingFallback:
    def __init__(self):
        self.typed: list[str] = []

    def type_text(self, text):
        self.typed.append(text)


def make_injector(char_map, fallback=None):
    devices = []

    def factory(codes):
        devices.append(FakeDevice(codes))
        return devices[0]

    inj = UInputInjector(char_map, fallback=fallback, device_factory=factory, sleep=lambda s: None)
    return inj, devices[0]


TOY = CharMap(
    {"a": KeyStroke(e.KEY_Q), "A": KeyStroke(e.KEY_Q, (SHIFT,)), "«": KeyStroke(e.KEY_Z, (ALTGR,))},
    {"dead_circumflex": KeyStroke(e.KEY_LEFTBRACE)},
    LayoutName("toy"),
)


def test_modifiers_wrap_the_key_in_order():
    inj, dev = make_injector(TOY)
    inj.type_text("aA«")
    assert dev.events == [
        (e.KEY_Q, 1), (e.KEY_Q, 0),
        (SHIFT, 1), (e.KEY_Q, 1), (e.KEY_Q, 0), (SHIFT, 0),
        (ALTGR, 1), (e.KEY_Z, 1), (e.KEY_Z, 0), (ALTGR, 0),
    ]  # fmt: skip


def test_dead_key_composition():
    inj, dev = make_injector(TOY)
    inj.type_text("â")
    assert dev.events == [(e.KEY_LEFTBRACE, 1), (e.KEY_LEFTBRACE, 0), (e.KEY_Q, 1), (e.KEY_Q, 0)]


def test_unmapped_characters_go_to_fallback_in_order():
    fallback = RecordingFallback()
    inj, dev = make_injector(TOY, fallback)
    order = []
    fallback.type_text = lambda t: order.append(("fallback", t, len(dev.events)))
    inj.type_text("a😀✓a")
    assert order == [("fallback", "😀✓", 2)]  # after the first "a", before the second
    assert len(dev.events) == 4


def test_unmapped_characters_skipped_without_fallback():
    inj, dev = make_injector(TOY)
    inj.type_text("😀a")
    assert dev.events == [(e.KEY_Q, 1), (e.KEY_Q, 0)]


def test_waits_for_the_compositor_to_pick_up_the_device():
    slept = []
    inj = UInputInjector(TOY, device_factory=FakeDevice, sleep=slept.append, key_delay_s=0)
    inj.type_text("a")
    assert slept[0] > 0.3


def test_delete_backward_presses_backspace():
    inj, dev = make_injector(TOY)
    inj.delete_backward(2)
    inj.delete_backward(0)
    assert dev.events == [(e.KEY_BACKSPACE, 1), (e.KEY_BACKSPACE, 0)] * 2


def test_caps_lock_switched_off_while_typing():
    inj, dev = make_injector(TOY)
    dev.device.on = [e.LED_CAPSL]
    inj.type_text("a")
    caps = [(e.KEY_CAPSLOCK, 1), (e.KEY_CAPSLOCK, 0)]
    assert dev.events == [*caps, (e.KEY_Q, 1), (e.KEY_Q, 0), *caps]


def test_caps_lock_restored_when_typing_fails():
    fallback = RecordingFallback()
    fallback.type_text = lambda t: (_ for _ in ()).throw(RuntimeError("boom"))
    inj, dev = make_injector(TOY, fallback)
    dev.device.on = [e.LED_CAPSL]
    with pytest.raises(RuntimeError):
        inj.type_text("😀")
    assert dev.events[-2:] == [(e.KEY_CAPSLOCK, 1), (e.KEY_CAPSLOCK, 0)]


def test_caps_lock_untouched_when_off_or_unknown():
    inj, dev = make_injector(TOY)
    inj.type_text("a")
    del dev.device  # LED state not readable
    inj.type_text("a")
    assert dev.events == [(e.KEY_Q, 1), (e.KEY_Q, 0)] * 2
