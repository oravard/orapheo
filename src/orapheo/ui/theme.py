"""Follow the desktop's light/dark preference.

Qt reads it by itself on KDE, GNOME or Windows. On desktops it does not know (COSMIC…), it
reports no preference and stays light: the preference is then read from the freedesktop
portal (``org.freedesktop.appearance color-scheme``) and applied as a Fusion palette, live
when the user switches theme.
"""

from __future__ import annotations

import logging

from PySide6.QtCore import QObject, Qt, Slot
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

try:  # D-Bus is only used on Linux desktops
    from PySide6.QtDBus import QDBusMessage
except ImportError:  # pragma: no cover
    QDBusMessage = None

log = logging.getLogger(__name__)

PORTAL_SERVICE = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
SETTINGS_INTERFACE = "org.freedesktop.portal.Settings"
APPEARANCE = "org.freedesktop.appearance"
COLOR_SCHEME = "color-scheme"
PORTAL_DARK = 1  # 0: no preference, 1: prefer dark, 2: prefer light


def dark_palette() -> QPalette:
    window, base, alt, button = QColor("#242424"), QColor("#1c1c1c"), QColor("#2b2b2b"), QColor("#303030")
    text, dim = QColor("#e8e8e8"), QColor("#7c7c7c")
    highlight = QColor("#3584e4")
    p = QPalette()
    roles = {
        QPalette.ColorRole.Window: window,
        QPalette.ColorRole.WindowText: text,
        QPalette.ColorRole.Base: base,
        QPalette.ColorRole.AlternateBase: alt,
        QPalette.ColorRole.ToolTipBase: button,
        QPalette.ColorRole.ToolTipText: text,
        QPalette.ColorRole.PlaceholderText: dim,
        QPalette.ColorRole.Text: text,
        QPalette.ColorRole.Button: button,
        QPalette.ColorRole.ButtonText: text,
        QPalette.ColorRole.BrightText: QColor("#ff6b6b"),
        QPalette.ColorRole.Highlight: highlight,
        QPalette.ColorRole.HighlightedText: QColor("white"),
        QPalette.ColorRole.Link: QColor("#78aef0"),
        QPalette.ColorRole.LinkVisited: QColor("#b48ef0"),
        QPalette.ColorRole.Light: QColor("#3c3c3c"),
        QPalette.ColorRole.Midlight: QColor("#353535"),
        QPalette.ColorRole.Mid: QColor("#2a2a2a"),
        QPalette.ColorRole.Dark: QColor("#141414"),
        QPalette.ColorRole.Shadow: QColor("#000000"),
    }
    for role, color in roles.items():
        p.setColor(role, color)
    disabled = QPalette.ColorGroup.Disabled
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        p.setColor(disabled, role, dim)
    p.setColor(disabled, QPalette.ColorRole.Highlight, QColor("#4a4a4a"))
    p.setColor(disabled, QPalette.ColorRole.HighlightedText, dim)
    return p


class SystemTheme(QObject):
    """Applies the portal's color scheme to the application and follows its changes."""

    def __init__(self, app: QApplication) -> None:
        super().__init__(app)
        self.app = app
        self.dark: bool | None = None
        if app.styleHints().colorScheme() != Qt.ColorScheme.Unknown:
            return  # Qt follows this desktop natively
        if QDBusMessage is None:
            return
        from PySide6.QtDBus import QDBusConnection

        self._bus = QDBusConnection.sessionBus()
        if not self._bus.isConnected():
            return
        value = self._read()
        if value is not None:
            self.apply(value)
        self._bus.connect(
            PORTAL_SERVICE, PORTAL_PATH, SETTINGS_INTERFACE, "SettingChanged", self, "1_changed(QDBusMessage)"
        )

    def _read(self) -> int | None:
        from PySide6.QtDBus import QDBusInterface

        iface = QDBusInterface(PORTAL_SERVICE, PORTAL_PATH, SETTINGS_INTERFACE, self._bus)
        reply = iface.call("ReadOne", APPEARANCE, COLOR_SCHEME)
        args = reply.arguments()
        if not args:  # portals older than version 2 only have Read (variant within a variant)
            args = iface.call("Read", APPEARANCE, COLOR_SCHEME).arguments()
        return _unwrap(args[0]) if args else None

    @(Slot(QDBusMessage) if QDBusMessage is not None else (lambda f: f))
    def _changed(self, message) -> None:
        args = message.arguments()
        if len(args) == 3 and args[0] == APPEARANCE and args[1] == COLOR_SCHEME:
            value = _unwrap(args[2])
            if value is not None:
                self.apply(value)

    def apply(self, value: int) -> None:
        """Apply a portal color-scheme value (1 = dark, anything else = light)."""
        dark = value == PORTAL_DARK
        if dark == self.dark:
            return
        self.dark = dark
        self.app.setStyle("Fusion")
        self.app.setPalette(dark_palette() if dark else self.app.style().standardPalette())
        log.info("Color scheme: %s", "dark" if dark else "light")


def _unwrap(value: object) -> int | None:
    while hasattr(value, "variant"):  # QDBusVariant, possibly nested
        value = value.variant()
    return value if isinstance(value, int) else None
