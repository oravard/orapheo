"""Platform-specific mechanisms, selected at runtime from the current OS."""

from __future__ import annotations

import logging
import sys
import threading

from aivoicecontrol.config import Config
from aivoicecontrol.platform.base import HotkeyBackend, PlatformError, TextInjector

__all__ = [
    "HotkeyBackend",
    "PlatformError",
    "TextInjector",
    "capture_hotkey",
    "create_hotkey",
    "create_text_injector",
]

log = logging.getLogger(__name__)


def create_hotkey(config: Config, key: str | None = None) -> HotkeyBackend:
    """Push-to-talk on ``key`` (default: the dictation key)."""
    if sys.platform.startswith("linux"):
        from aivoicecontrol.platform.linux.evdev_hotkey import EvdevHotkey

        return EvdevHotkey(key or config.hotkey.dictation_key, config.hotkey.min_hold_s)
    if sys.platform == "win32":
        from aivoicecontrol.platform.windows.hotkey import WindowsHotkey

        return WindowsHotkey(key or config.hotkey.dictation_key, config.hotkey.min_hold_s)
    raise PlatformError(f"Hotkey not supported yet on {sys.platform}")


def capture_hotkey(timeout_s: float = 10.0, cancel: threading.Event | None = None) -> str | None:
    """Wait for the next key press and return its name in the hotkey backend's naming."""
    if sys.platform.startswith("linux"):
        from aivoicecontrol.platform.linux.evdev_hotkey import capture_key

        return capture_key(timeout_s, cancel)
    if sys.platform == "win32":
        from aivoicecontrol.platform.windows.hotkey import capture_key as capture_windows_key

        return capture_windows_key(timeout_s, cancel)
    raise PlatformError(f"Hotkey capture not supported yet on {sys.platform}")


def create_text_injector(config: Config) -> TextInjector:
    if sys.platform.startswith("linux"):
        return _create_linux_injector(config)
    if sys.platform == "win32":
        from aivoicecontrol.platform.windows.sendinput import SendInputInjector

        keys = SendInputInjector(key_delay_s=config.injection.key_delay_ms / 1000)
        if config.injection.method == "sendinput":
            return keys
        from aivoicecontrol.platform.windows.clipboard import ClipboardInjector

        return ClipboardInjector(keys)
    raise PlatformError(f"Text injection not supported yet on {sys.platform}")


def _create_linux_injector(config: Config) -> TextInjector:
    from aivoicecontrol.platform.linux.wtype import WtypeInjector

    cfg = config.injection
    if cfg.method == "wtype":
        return WtypeInjector()

    from aivoicecontrol.platform.linux.uinput import UInputInjector
    from aivoicecontrol.platform.linux.xkb import LayoutName, build_char_map, detect_layout

    try:
        layout = LayoutName(cfg.xkb_layout, cfg.xkb_variant or "") if cfg.xkb_layout else detect_layout()
        try:
            fallback: TextInjector | None = WtypeInjector()
        except PlatformError:
            fallback = None
        return UInputInjector(build_char_map(layout), key_delay_s=cfg.key_delay_ms / 1000, fallback=fallback)
    except PlatformError as exc:
        if cfg.method == "uinput":
            raise
        log.warning("Virtual keyboard unavailable, falling back to wtype: %s", exc)
        return WtypeInjector()
