"""Draws the numbers over the windows (desktop/badges.py), as a program of its own:

    python -m orapheo.desktop.overlay   # one line of JSON, [[number, x, y, width, height], …]

It writes « shown », then stays until its input closes. The mouse goes through it, the window in
front stays in front.

KDE and COSMIC have a protocol for it (``zwlr_layer_shell_v1``), spoken with Orapheo's own Wayland
client; Qt only paints the picture. GNOME does not: a borderless window through XWayland, that
the window manager leaves alone.
"""

from __future__ import annotations

import contextlib
import json
import os
import select
import socket
import sys
import time
from pathlib import Path
from typing import Any

from orapheo.desktop.wayland import (
    Connection,
    Registry,
    Screen,
    WindowsUnavailable,
    _int,
    _Reader,
    _string,
    _uint,
)

LAYER_SHELL = "zwlr_layer_shell_v1"
OVERLAY_LAYER, ALL_EDGES = 3, 15
AGAIN_S = 0.15  # COSMIC may only show the picture sent a second time
MAX_S = 300.0  # never left on the screen

Label = tuple[int, int, int, int, int]  # number, x, y, width, height


def paint(painter: Any, labels: list[Label], left: int, top: int) -> None:
    """The labels, the screen's corner being at (``left``, ``top``)."""
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor, QFont, QPainter, QPen

    font = QFont("sans-serif")
    font.setPixelSize(11)
    font.setBold(True)
    painter.setFont(font)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    for number, x, y, width, height in labels:
        box = QRectF(x - left + 0.5, y - top + 0.5, width - 1, height - 1)
        painter.setPen(QPen(QColor(60, 50, 0), 1))
        painter.setBrush(QColor(255, 221, 51, 240))
        painter.drawRoundedRect(box, 3, 3)
        painter.setPen(QColor("black"))
        painter.drawText(box, Qt.AlignmentFlag.AlignCenter, str(number))


class Layer:
    """The labels of one screen, above everything."""

    def __init__(self, registry: Registry, objects: tuple[int, ...], output: int, screen: Screen) -> None:
        self.conn, self.screen = registry.conn, screen
        self.compositor, self.shm, shell = objects
        self.closed = False
        self.size = (0, 0)
        self._drawn = (0, 0)
        self.buffer = 0
        conn = self.conn
        self.surface = conn.new_id()
        conn.send(self.compositor, 0, _uint(self.surface))
        self.layer = conn.new_id(self._event)
        # the kind of surface, KWin not counting this one among the windows
        name = _string("on-screen-display")
        ids = _uint(self.layer) + _uint(self.surface) + _uint(output) + _uint(OVERLAY_LAYER)
        conn.send(shell, 0, ids + name)
        conn.send(self.layer, 1, _uint(ALL_EDGES))
        conn.send(self.layer, 2, _int(-1))  # over the panels too
        conn.send(self.layer, 4, _uint(0))  # never the keyboard
        region = conn.new_id()  # empty: the mouse goes through
        conn.send(self.compositor, 1, _uint(region))
        conn.send(self.surface, 5, _uint(region))
        conn.send(self.surface, 6)

    def _event(self, opcode: int, args: _Reader) -> None:
        if opcode == 0:  # configure(serial, width, height)
            serial, width, height = args.uint(), args.uint(), args.uint()
            self.conn.send(self.layer, 6, _uint(serial))
            self.size = (width, height)
            if self.buffer and self.size != self._drawn:
                self.closed = True  # the screen changed: the numbers are no longer in place
        elif opcode == 1:
            self.closed = True

    def draw(self, labels: list[Label]) -> None:
        from PySide6.QtGui import QImage, QPainter

        conn, (width, height), scale = self.conn, self.size, max(self.screen.scale, 1)
        image = QImage(width * scale, height * scale, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(0)
        painter = QPainter(image)
        painter.scale(scale, scale)
        paint(painter, labels, self.screen.x, self.screen.y)
        painter.end()
        data = image.constBits()
        fd = os.memfd_create("orapheo-numbers")
        with os.fdopen(fd, "wb") as file:
            file.write(data)
            file.flush()
            pool, self.buffer = conn.new_id(), conn.new_id()
            message = _uint(self.shm) + _uint(16 << 16) + _uint(pool) + _int(image.sizeInBytes())
            socket.send_fds(conn.sock, [message], [fd])
        shape = _int(0) + _int(image.width()) + _int(image.height()) + _int(image.bytesPerLine()) + _uint(0)
        conn.send(pool, 0, _uint(self.buffer) + shape)
        if scale > 1:
            conn.send(self.surface, 8, _int(scale))
        self._drawn = self.size
        self.commit()

    def commit(self) -> None:
        width, height = self.size
        self.conn.send(self.surface, 1, _uint(self.buffer) + _int(0) + _int(0))
        self.conn.send(self.surface, 2, _int(0) + _int(0) + _int(width) + _int(height))  # damage
        self.conn.send(self.surface, 6)


def on_screen(labels: list[Label], screen: Screen) -> list[Label]:
    return [
        label
        for label in labels
        if screen.x <= label[1] + label[3] / 2 < screen.x + screen.width
        and screen.y <= label[2] + label[4] / 2 < screen.y + screen.height
    ]


def by_layers(registry: Registry, labels: list[Label]) -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"  # Qt only paints
    from PySide6.QtGui import QGuiApplication

    application = QGuiApplication([])
    conn = registry.conn
    screens = registry.screens()
    objects = registry.bind("wl_compositor", 4), registry.bind("wl_shm", 1), registry.bind(LAYER_SHELL, 1)
    conn.roundtrip()
    layers = []
    for output, screen in screens.items():
        if len(screens) > 1 and not on_screen(labels, screen):
            continue
        layers.append(Layer(registry, objects, output, screen))
    while any(not layer.size[0] and not layer.closed for layer in layers):
        conn.dispatch_one()
    for layer in layers:
        layer.draw(on_screen(labels, layer.screen) if len(screens) > 1 else labels)
    conn.roundtrip()
    print("shown", flush=True)
    start, again = time.monotonic(), True
    while time.monotonic() - start < MAX_S and not any(layer.closed for layer in layers):
        ready, _, _ = select.select([sys.stdin, conn.sock], [], [], AGAIN_S if again else 5.0)
        if sys.stdin in ready:  # closed: nothing else is ever written
            break
        if conn.sock in ready:
            conn.receive()
            while conn.pending():
                conn.dispatch_one()
        elif again:
            again = False
            for layer in layers:
                layer.commit()
    del application


def by_xwayland(labels: list[Label]) -> None:
    os.environ["QT_QPA_PLATFORM"] = "xcb"
    # GNOME places the X windows in the same coordinates as the others, whatever the scale
    os.environ["QT_ENABLE_HIGHDPI_SCALING"] = "0"
    if not os.environ.get("XAUTHORITY"):  # GNOME's, when the session did not pass it on
        folder = Path(os.environ.get("XDG_RUNTIME_DIR") or "/nowhere")
        for found in folder.glob(".mutter-Xwaylandauth.*"):
            os.environ["XAUTHORITY"] = str(found)
    for name in ("QT_SCALE_FACTOR", "QT_SCREEN_SCALE_FACTORS"):
        os.environ.pop(name, None)
    from PySide6.QtCore import QSocketNotifier, Qt, QTimer
    from PySide6.QtGui import QPainter
    from PySide6.QtWidgets import QApplication, QWidget

    application = QApplication([])

    class Numbers(QWidget):
        def paintEvent(self, event: Any) -> None:
            painter = QPainter(self)
            paint(painter, labels, self.x(), self.y())
            painter.end()

    windows = []
    kind = Qt.WindowType
    for screen in application.screens():
        window = Numbers()
        window.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        window.setWindowFlags(
            kind.BypassWindowManagerHint
            | kind.FramelessWindowHint
            | kind.WindowTransparentForInput
            | kind.WindowStaysOnTopHint
            | kind.WindowDoesNotAcceptFocus
        )
        window.setGeometry(screen.geometry())
        window.show()
        windows.append(window)
    closed = QSocketNotifier(sys.stdin.fileno(), QSocketNotifier.Type.Read)
    closed.activated.connect(application.quit)
    QTimer.singleShot(int(MAX_S * 1000), application.quit)
    QTimer.singleShot(0, lambda: print("shown", flush=True))
    application.exec()


def main() -> int:
    labels = [tuple(label) for label in json.loads(sys.stdin.readline())]
    conn = None
    with contextlib.suppress(WindowsUnavailable):
        conn = Connection()
    if conn is not None:
        with conn:
            registry = Registry(conn)
            if LAYER_SHELL in registry.globals:
                by_layers(registry, labels)
                return 0
    if not os.environ.get("DISPLAY"):
        print("neither zwlr_layer_shell_v1 nor XWayland", file=sys.stderr)
        return 1
    by_xwayland(labels)
    return 0


if __name__ == "__main__":
    sys.exit(main())
