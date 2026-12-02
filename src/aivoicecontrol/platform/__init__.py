"""Platform-specific mechanisms, selected at runtime from the current OS."""

from __future__ import annotations

import sys

from aivoicecontrol.config import Config
from aivoicecontrol.platform.base import HotkeyBackend, PlatformError, TextInjector

__all__ = ["HotkeyBackend", "PlatformError", "TextInjector", "create_hotkey", "create_text_injector"]


def create_hotkey(config: Config) -> HotkeyBackend:
    if sys.platform.startswith("linux"):
        from aivoicecontrol.platform.linux.evdev_hotkey import EvdevHotkey

        return EvdevHotkey(config.hotkey.dictation_key, config.hotkey.min_hold_s)
    raise PlatformError(f"Hotkey not supported yet on {sys.platform}")


def create_text_injector(config: Config) -> TextInjector:
    if sys.platform.startswith("linux"):
        from aivoicecontrol.platform.linux.wtype import WtypeInjector

        return WtypeInjector()
    raise PlatformError(f"Text injection not supported yet on {sys.platform}")
