"""EvdevHotkey with fake input devices (no real keyboard needed)."""

import sys
from typing import ClassVar

import pytest

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="evdev is Linux-only")

from evdev import ecodes  # noqa: E402

from aivoicecontrol.platform.base import PlatformError  # noqa: E402
from aivoicecontrol.platform.linux import evdev_hotkey  # noqa: E402
from aivoicecontrol.platform.linux.uinput import VIRTUAL_KEYBOARD_NAME  # noqa: E402


class FakeDevice:
    instances: ClassVar[list["FakeDevice"]] = []

    def __init__(self, path):
        self.path = path
        self.name = {
            "/dev/input/event1": "Keyboard",
            "/dev/input/event2": "Mouse",
            "/dev/input/event3": VIRTUAL_KEYBOARD_NAME,
        }[path]
        self.closed = False
        FakeDevice.instances.append(self)

    def capabilities(self):
        if self.name in ("Keyboard", VIRTUAL_KEYBOARD_NAME):
            return {ecodes.EV_KEY: [ecodes.KEY_A, ecodes.KEY_ENTER, ecodes.KEY_RIGHTCTRL]}
        return {ecodes.EV_KEY: [ecodes.BTN_LEFT]}

    def close(self):
        self.closed = True


@pytest.fixture
def fake_devices(monkeypatch):
    FakeDevice.instances = []
    monkeypatch.setattr(
        evdev_hotkey.evdev,
        "list_devices",
        lambda: ["/dev/input/event1", "/dev/input/event2", "/dev/input/event3"],
    )
    monkeypatch.setattr(evdev_hotkey.evdev, "InputDevice", FakeDevice)


def test_list_keyboards_ignores_mice_and_our_virtual_keyboard(fake_devices):
    assert evdev_hotkey.list_keyboards() == [("/dev/input/event1", "Keyboard")]
    assert all(d.closed for d in FakeDevice.instances)


def test_no_readable_keyboard_explains_input_group(monkeypatch):
    monkeypatch.setattr(evdev_hotkey.evdev, "list_devices", lambda: [])
    hk = evdev_hotkey.EvdevHotkey()
    with pytest.raises(PlatformError, match="'input' group"):
        hk.start(lambda: None, lambda: None, lambda: None)


def test_unknown_key_name():
    with pytest.raises(PlatformError, match="Unknown key name"):
        evdev_hotkey.EvdevHotkey("KEY_DOES_NOT_EXIST")
