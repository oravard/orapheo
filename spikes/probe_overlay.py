"""Numbers drawn over the windows (« montre les numéros », PLAN 3.41): is it feasible?

    uv run python spikes/probe_overlay.py [seconds]

Draws a few example badges on the screen for some seconds, above the windows and letting the
mouse through, with Orapheo's own Wayland client (zwlr_layer_shell_v1: KDE and COSMIC). GNOME does
not have this protocol: there, a Qt window through XWayland (QT_QPA_PLATFORM=xcb, flags
BypassWindowManagerHint | WindowTransparentForInput | WindowStaysOnTopHint) did the same.
"""

from __future__ import annotations

import os
import socket
import struct
import sys
import time

os.environ["QT_QPA_PLATFORM"] = "offscreen"  # Qt only paints the picture

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter

from orapheo.desktop.wayland import Connection, _string, _uint

OVERLAY_LAYER, ALL_EDGES = 3, 15


def _int(value: int) -> bytes:
    return struct.pack("=i", value)


def paint(width: int, height: int, badges: list[tuple[int, tuple[int, int]]]) -> QImage:
    image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    painter = QPainter(image)
    font = QFont("sans-serif")
    font.setPixelSize(13)
    font.setBold(True)
    painter.setFont(font)
    for number, (x, y) in badges:
        text = str(number)
        box = QRect(x - 4, y - 4, 10 + 8 * len(text), 17)
        painter.setPen(QColor("black"))
        painter.setBrush(QColor(255, 220, 0, 240))
        painter.drawRoundedRect(box, 4, 4)
        painter.drawText(box, Qt.AlignmentFlag.AlignCenter, text)
    painter.end()
    return image


class Overlay:
    def __init__(self) -> None:
        self.conn = conn = Connection()
        self.globals: dict[str, tuple[int, int]] = {}
        self.registry = conn.new_id(self._global)
        conn.send(1, 1, _uint(self.registry))
        conn.roundtrip()

    def _global(self, opcode: int, args) -> None:
        if opcode == 0:
            name, interface, version = args.uint(), args.string(), args.uint()
            self.globals.setdefault(interface, (name, version))

    def _bind(self, interface: str, version: int) -> int:
        name, offered = self.globals[interface]
        oid, version = self.conn.new_id(), min(version, offered)
        payload = _uint(name) + _string(interface) + _uint(version) + _uint(oid)
        self.conn.send(self.registry, 0, payload)
        return oid

    def show(self, badges: list[tuple[int, tuple[int, int]]]) -> tuple[int, int]:
        conn, size = self.conn, []
        compositor, shm = self._bind("wl_compositor", 4), self._bind("wl_shm", 1)
        shell = self._bind("zwlr_layer_shell_v1", 1)
        surface = conn.new_id()
        conn.send(compositor, 0, _uint(surface))

        def configured(opcode: int, args) -> None:
            if opcode == 0:
                size[:] = [args.uint(), args.uint(), args.uint()]

        layer = conn.new_id(configured)
        namespace = _string("orapheo-numbers")
        conn.send(shell, 0, _uint(layer) + _uint(surface) + _uint(0) + _uint(OVERLAY_LAYER) + namespace)
        conn.send(layer, 1, _uint(ALL_EDGES))
        conn.send(layer, 2, _int(-1))  # over the panels too
        conn.send(layer, 4, _uint(0))  # never the keyboard
        region = conn.new_id()  # empty: the mouse goes through
        conn.send(compositor, 1, _uint(region))
        conn.send(surface, 5, _uint(region))
        conn.send(surface, 6)
        while not size:
            conn.dispatch_one()
        serial, width, height = size
        conn.send(layer, 6, _uint(serial))
        image = paint(width, height, badges)
        data = bytes(image.constBits())
        fd = os.memfd_create("orapheo-numbers")
        with os.fdopen(fd, "wb") as file:
            file.write(data)
            file.flush()
            pool, buffer = conn.new_id(), conn.new_id()
            message = _uint(shm) + _uint(16 << 16) + _uint(pool) + _int(len(data))
            socket.send_fds(conn.sock, [message], [fd])
        shape = _int(0) + _int(width) + _int(height) + _int(image.bytesPerLine()) + _uint(0)
        conn.send(pool, 0, _uint(buffer) + shape)
        conn.send(surface, 1, _uint(buffer) + _int(0) + _int(0))
        conn.send(surface, 9, _int(0) + _int(0) + _int(width) + _int(height))
        conn.send(surface, 6)
        conn.roundtrip()
        return width, height


if __name__ == "__main__":
    app = QGuiApplication([])
    overlay = Overlay()
    print("overlay:", overlay.show([(i + 1, (100 + 120 * i, 100 + 60 * i)) for i in range(10)]))
    time.sleep(float(sys.argv[1]) if len(sys.argv) > 1 else 5)
