"""Typing with several keyboard layouts: the one in use followed, another borrowed for a missing
character; and GNOME's settings and shortcut (tried in a real GNOME: PLAN.md)."""

import ctypes.util
import sys

import pytest

if sys.platform != "linux":
    pytest.skip("Linux only", allow_module_level=True)

from evdev import ecodes as e

from orapheo.platform.base import PlatformError
from orapheo.platform.linux import gnome_keyboard, layouts, xkb
from orapheo.platform.linux.layouts import DesktopLayouts, GnomeLayouts
from orapheo.platform.linux.uinput import UInputInjector
from orapheo.platform.linux.xkb import CharMap, KeyStroke, LayoutName

needs_xkb = pytest.mark.skipif(not ctypes.util.find_library("xkbcommon"), reason="libxkbcommon missing")

FR = CharMap(
    {"a": KeyStroke(e.KEY_Q), "e": KeyStroke(e.KEY_E), "é": KeyStroke(e.KEY_2)}, {}, LayoutName("fr")
)
US = CharMap({"a": KeyStroke(e.KEY_A), "e": KeyStroke(e.KEY_E)}, {}, LayoutName("us"))
OTHER = CharMap({"a": KeyStroke(e.KEY_F)}, {}, LayoutName("other"))
MAPS = {m.layout: m for m in (FR, US, OTHER)}


class Device:
    def __init__(self, codes, log):
        self.codes, self.log, self.closed = codes, log, False

    def write(self, _type, code, value):
        assert code in self.codes and not self.closed
        if value:
            self.log.append(code)

    def syn(self):
        pass

    def close(self):
        self.closed = True


class Desktop(DesktopLayouts):
    def __init__(self, log, *names, works=True):
        super().__init__()
        self.names, self.log, self.works = list(names), log, works
        self.now = self.names[0]

    def in_use(self):
        if isinstance(self.now, Exception):
            raise self.now
        return self.now

    def use(self, name, emit):
        self.log.append(f"use {name}")
        if self.works:
            self.now = name
        return self.now == name


@pytest.fixture
def typing(monkeypatch):
    """``typing(US, FR)``: an injector where US is in use, FR chosen too."""
    monkeypatch.setattr(layouts, "build_char_map", MAPS.__getitem__)

    def start(*maps, **options):
        log, devices = [], []
        desktop = Desktop(log, *(m.layout for m in maps), **options)

        def factory(codes):
            devices.append(Device(set(codes), log))
            return devices[-1]

        injector = UInputInjector(maps[0], layouts=desktop, device_factory=factory, sleep=lambda s: None)
        return injector, desktop, log, devices

    return start


def test_typing_follows_the_layout_in_use(typing):
    injector, desktop, log, devices = typing(FR, US)
    injector.type_text("a")
    desktop.now = US.layout
    injector.type_text("a")
    assert log == [e.KEY_Q, e.KEY_A]
    assert [d.closed for d in devices] == [True, False]  # « A » is a key FR did not need


def test_an_unknown_layout_keeps_the_former_one(typing):
    injector, desktop, log, _ = typing(FR)
    desktop.now = PlatformError("Unknown keyboard layout: zzz")
    injector.type_text("a")
    assert log == [e.KEY_Q]


def test_a_missing_character_borrows_another_layout(typing):
    injector, desktop, log, _ = typing(US, OTHER, FR)
    injector.type_text("aé")
    assert log == ["use fr", e.KEY_Q, e.KEY_2, "use us"]
    assert injector.char_map is US and desktop.now == US.layout
    injector.type_text("a")  # nothing missing: no change
    assert log[4:] == [e.KEY_A]


def test_the_users_layout_comes_back_after_a_failure(typing, monkeypatch):
    injector, desktop, _, _ = typing(US, FR)
    monkeypatch.setattr(injector, "_type", lambda text: (_ for _ in ()).throw(OSError("unplugged")))
    with pytest.raises(OSError):
        injector.type_text("é")
    assert desktop.now == US.layout and injector.char_map is US


def test_no_layout_has_it_plain_letters(typing):
    injector, _, log, _ = typing(US)
    injector.type_text("éa😀")
    assert log == [e.KEY_E, e.KEY_A]


def test_a_layout_that_cannot_be_borrowed_plain_letters(typing):
    injector, _, log, _ = typing(US, FR, works=False)
    injector.type_text("aé")
    assert log == ["use fr", e.KEY_A, e.KEY_E, "use us"]


# --- GNOME ----------------------------------------------------------------------------------------

LISTED = """org.gnome.desktop.input-sources current uint32 0
org.gnome.desktop.input-sources mru-sources {mru}
org.gnome.desktop.input-sources per-window false
org.gnome.desktop.input-sources sources {sources}
org.gnome.desktop.input-sources xkb-options ['eurosign:e', 'caps:none']
"""


class Gnome:
    """GNOME's settings, and its Shell that reads the keys."""

    def __init__(self):
        self.sources = [("xkb", "us"), ("xkb", "de"), ("xkb", "fr+oss")]
        self.mru, self.shortcut, self.keys, self.spaces = [], "['<Super>space', 'XF86Keyboard']", [], 0

    def __call__(self, action, *_):
        if action == "get":
            return self.shortcut
        return LISTED.format(mru=self.mru or "@a(ss) []", sources=self.sources or "@a(ss) []")

    def emit(self, code, value):
        self.keys.append((code, value))
        if code == e.KEY_SPACE and value:
            self.spaces += 1
        elif code == e.KEY_LEFTMETA and not value:
            order = self.mru + [s for s in self.sources if s not in self.mru]
            self.mru = [order.pop(self.spaces), *order]
            self.spaces = 0


@pytest.fixture
def gnome(monkeypatch, tmp_path):
    shell = Gnome()
    monkeypatch.setattr(gnome_keyboard, "_gsettings", shell)
    monkeypatch.setattr(layouts, "CHANGE_TIMEOUT_S", 0.0)
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "ubuntu:GNOME")
    monkeypatch.setenv("XKB_DEFAULT_LAYOUT", "it")
    monkeypatch.delenv("XKB_DEFAULT_VARIANT", raising=False)
    cosmic = tmp_path / "xkb_config"
    cosmic.write_text('(layout: "es", variant: "")', encoding="utf-8")
    monkeypatch.setattr(xkb, "COSMIC_XKB_CONFIG", cosmic)
    return shell


def test_gnome_layout_in_use_is_the_last_used(gnome):
    options = "eurosign:e,caps:none"
    assert layouts.detect_layout() == LayoutName("us", options=options)  # never changed: the first
    gnome.mru = [("xkb", "zz"), ("xkb", "fr+oss"), ("xkb", "us")]  # « zz »: removed since
    assert layouts.detect_layout() == LayoutName("fr", "oss", options=options)


def test_gnome_without_a_choice_is_the_layout_of_the_session(gnome):
    gnome.sources = []
    assert layouts.detect_layout() == LayoutName("it")


def test_gnome_shortcut_goes_to_a_layout_and_back(gnome):
    desktop = GnomeLayouts(sleep=lambda s: None)
    us = desktop.in_use()
    fr = desktop.names[2]
    assert desktop.use(fr, gnome.emit) and desktop.in_use() == fr
    assert [k for k, value in gnome.keys if value] == [e.KEY_LEFTMETA, e.KEY_SPACE, e.KEY_SPACE]
    assert desktop.use(us, gnome.emit) and desktop.in_use() == us
    count = len(gnome.keys)
    assert desktop.use(us, gnome.emit) and len(gnome.keys) == count  # already there


def test_gnome_shortcut_changed_or_without_effect(gnome):
    desktop = GnomeLayouts(sleep=lambda s: None)
    desktop.in_use()
    assert not desktop.use(desktop.names[1], lambda code, value: None)
    gnome.shortcut = "['<Alt>k']"
    assert not desktop.use(desktop.names[1], gnome.emit) and gnome.keys == []


@needs_xkb
def test_french_typed_from_us_has_nothing_missing(gnome):
    desktop = GnomeLayouts()
    current = desktop.current()
    borrowed = desktop.better_for("Où êtes-vous ? « Œuvre », 3 €…", current)
    assert borrowed.layout.layout == "fr"
    assert desktop.better_for("hello", current) is None
