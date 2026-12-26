"""Draws over the windows, as a program of its own. The mouse goes through it, the window in front
stays in front. It stops when its input closes, so with the assistant too.

The numbers on what can be clicked (desktop/badges.py):

    python -m orapheo.desktop.overlay   # one line of JSON, [[number, x, y, width, height], …]

It writes « shown », then stays until its input closes.

The frame around the window the assistant works in (desktop/indicator.py):

    python -m orapheo.desktop.overlay --frame   # one line of JSON per change, null: nothing shown
    {"box": [x, y, width, height], "text": "…", "color": "#1976d2", "holes": [[x, y, width, height]]}

``holes``: left undrawn (the assistant's own question, in front of that window).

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
from collections.abc import Callable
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

SILENCE_S = 15.0  # a frame no longer confirmed by the assistant (every few seconds) is taken off
FRAME_WIDTH, LABEL_HEIGHT, LABEL_MARGIN = 4, 24, 12

Label = tuple[int, int, int, int, int]  # number, x, y, width, height
Paint = Callable[[Any, Screen], None]  # with a QPainter in the coordinates of that screen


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


def _shared(box: list[float], screen: Screen) -> tuple[float, float, float, float]:
    """The part of ``box`` on that screen: left, top, right, bottom (none: right <= left…)."""
    x, y, width, height = box
    return (
        max(x, screen.x),
        max(y, screen.y),
        min(x + width, screen.x + screen.width),
        min(y + height, screen.y + screen.height),
    )


def _area(box: list[float], screen: Screen) -> float:
    left, top, right, bottom = _shared(box, screen)
    return max(right - left, 0) * max(bottom - top, 0)


def paint_frame(painter: Any, state: dict[str, Any], screen: Screen, *, label: bool = True) -> None:
    """The frame just inside the window's edges (a maximized one has no outside), its label at the
    bottom, where it hides neither a title nor tabs."""
    from PySide6.QtCore import QRect, QRectF, Qt
    from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPen, QRegion

    x, y, width, height = state["box"]
    region = QRegion(0, 0, screen.width, screen.height)
    for hole in state.get("holes") or []:
        region -= QRegion(QRect(*(round(v) for v in (hole[0] - screen.x, hole[1] - screen.y, *hole[2:]))))
    painter.setClipRegion(region)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    color, light = QColor(state["color"]), QColor(255, 255, 255, 190)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    # a light line inside the coloured one: seen on a window of the same colour too
    for pen_width, pen_color in ((FRAME_WIDTH + 2, light), (FRAME_WIDTH, color)):
        half = pen_width / 2
        painter.setPen(QPen(pen_color, pen_width))
        edge = QRectF(x - screen.x + half, y - screen.y + half, width - pen_width, height - pen_width)
        painter.drawRoundedRect(edge, 5, 5)
    if not label:
        return
    font = QFont("sans-serif")
    font.setPixelSize(13)
    font.setBold(True)
    painter.setFont(font)
    left, _, right, bottom = _shared(state["box"], screen)
    wide = QFontMetricsF(font).horizontalAdvance(state["text"]) + 2 * LABEL_MARGIN
    middle = (left + right) / 2 - screen.x
    box = QRectF(middle - wide / 2, bottom - screen.y - LABEL_HEIGHT, wide, LABEL_HEIGHT)
    painter.setPen(QPen(light, 1))
    painter.setBrush(color)
    painter.drawRoundedRect(box, 5, 5)
    painter.setPen(QColor("white"))
    painter.drawText(box, Qt.AlignmentFlag.AlignCenter, state["text"])


class Layer:
    """The drawing of one screen, above everything."""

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

    def draw(self, paint_on: Paint) -> None:
        from PySide6.QtGui import QImage, QPainter

        conn, (width, height), scale = self.conn, self.size, max(self.screen.scale, 1)
        image = QImage(width * scale, height * scale, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(0)
        painter = QPainter(image)
        painter.scale(scale, scale)
        paint_on(painter, self.screen)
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
        conn.handlers[self.buffer] = self._buffer_handler(self.buffer)
        conn.send(pool, 1)  # destroyed: the buffer keeps its memory
        if scale > 1:
            conn.send(self.surface, 8, _int(scale))
        self._drawn = self.size
        self.commit()

    def _buffer_handler(self, buffer: int) -> Callable[[int, _Reader], None]:
        def handle(opcode: int, args: _Reader) -> None:
            if opcode == 0 and buffer != self.buffer:  # released, and replaced by another picture
                self.conn.handlers.pop(buffer, None)
                self.conn.send(buffer, 0)

        return handle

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


class Layers:
    """A drawing on some screens (``wanted``), over one connection: closing it takes it off."""

    def __init__(self, registry: Registry, wanted: Callable[[Screen], bool]) -> None:
        self.conn = conn = registry.conn
        self.screens = screens = registry.screens()
        objects = (
            registry.bind("wl_compositor", 4),
            registry.bind("wl_shm", 1),
            registry.bind(LAYER_SHELL, 1),
        )
        conn.roundtrip()
        self.again = False
        self.layers = [
            Layer(registry, objects, output, screen)
            for output, screen in screens.items()
            if len(screens) == 1 or wanted(screen)
        ]
        while any(not layer.size[0] and not layer.closed for layer in self.layers):
            conn.dispatch_one()

    @property
    def closed(self) -> bool:
        return any(layer.closed for layer in self.layers)

    def fits(self, wanted: Callable[[Screen], bool]) -> bool:
        """These are the screens to draw on."""
        drawn = [layer.screen for layer in self.layers]
        return len(self.screens) == 1 or all(
            wanted(screen) == any(screen is d for d in drawn) for screen in self.screens.values()
        )

    def draw(self, paint_on: Paint) -> None:
        for layer in self.layers:
            layer.draw(paint_on)
        self.conn.roundtrip()
        self.again = True

    def receive(self) -> None:
        self.conn.receive()
        while self.conn.pending():
            self.conn.dispatch_one()

    def commit_again(self) -> None:
        self.again = False
        for layer in self.layers:
            layer.commit()


def by_layers(registry: Registry, labels: list[Label]) -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"  # Qt only paints
    from PySide6.QtGui import QGuiApplication

    application = QGuiApplication([])
    layers = Layers(registry, lambda screen: bool(on_screen(labels, screen)))
    alone = len(layers.layers) == 1

    def paint_on(painter: Any, screen: Screen) -> None:
        paint(painter, labels if alone else on_screen(labels, screen), screen.x, screen.y)

    layers.draw(paint_on)
    print("shown", flush=True)
    start = time.monotonic()
    while time.monotonic() - start < MAX_S and not layers.closed:
        ready, _, _ = select.select([sys.stdin, layers.conn.sock], [], [], AGAIN_S if layers.again else 5.0)
        if sys.stdin in ready:  # closed: nothing else is ever written
            break
        if layers.conn.sock in ready:
            layers.receive()
        elif layers.again:
            layers.commit_again()
    del application


class States:
    """The frame's states read on the input, only the last one counting."""

    def __init__(self) -> None:
        self.ended = False
        self._rest = b""

    def latest(self, before: dict[str, Any] | None) -> dict[str, Any] | None:
        data = os.read(sys.stdin.fileno(), 65536)
        if not data:
            self.ended = True
            return None
        *lines, self._rest = (self._rest + data).split(b"\n")
        return json.loads(lines[-1]) if lines else before


def frame_by_layers() -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"  # Qt only paints
    from PySide6.QtGui import QGuiApplication

    application = QGuiApplication([])
    states, state, shown, heard = States(), None, None, time.monotonic()

    def close() -> None:
        nonlocal shown
        if shown is not None:
            shown.conn.close()
            shown = None

    def wanted(screen: Screen) -> bool:
        return _area(state["box"], screen) > 0

    def show() -> None:
        nonlocal shown
        if shown is not None and not shown.fits(wanted):
            close()
        if shown is None:
            shown = Layers(Registry(Connection()), wanted)
        screens = [layer.screen for layer in shown.layers]
        main_screen = max(screens, key=lambda screen: _area(state["box"], screen), default=None)
        shown.draw(lambda p, screen: paint_frame(p, state, screen, label=screen is main_screen))

    try:
        while True:
            wait = None if shown is None else AGAIN_S if shown.again else SILENCE_S / 3
            inputs = [sys.stdin.fileno()] + ([shown.conn.sock] if shown is not None else [])
            ready, _, _ = select.select(inputs, [], [], wait)
            if shown is not None and shown.conn.sock in ready:
                shown.receive()
                if shown.closed:  # the screen changed: drawn anew
                    close()
                    show()
            elif shown is not None and not ready and shown.again:
                shown.commit_again()
            if inputs[0] in ready:
                before, state, heard = state, states.latest(state), time.monotonic()
                if states.ended:
                    return
                if state is None:
                    close()
                elif state != before or shown is None:
                    show()
            if shown is not None and time.monotonic() - heard > SILENCE_S:
                close()
    finally:
        close()
        del application


def _x_application() -> Any:
    os.environ["QT_QPA_PLATFORM"] = "xcb"
    # GNOME places the X windows in the same coordinates as the others, whatever the scale
    os.environ["QT_ENABLE_HIGHDPI_SCALING"] = "0"
    if not os.environ.get("XAUTHORITY"):  # GNOME's, when the session did not pass it on
        folder = Path(os.environ.get("XDG_RUNTIME_DIR") or "/nowhere")
        for found in folder.glob(".mutter-Xwaylandauth.*"):
            os.environ["XAUTHORITY"] = str(found)
    for name in ("QT_SCALE_FACTOR", "QT_SCREEN_SCALE_FACTORS"):
        os.environ.pop(name, None)
    # not a window to be read: kept off the accessibility bus
    os.environ["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/nonexistent"
    from PySide6.QtWidgets import QApplication

    return QApplication([])


def _x_windows(application: Any, paint_on: Paint) -> list[Any]:
    """A window over each screen, not shown yet."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QPainter
    from PySide6.QtWidgets import QWidget

    class Drawing(QWidget):
        def paintEvent(self, event: Any) -> None:
            painter = QPainter(self)
            paint_on(painter, Screen(self.x(), self.y(), self.width(), self.height()))
            painter.end()

    windows = []
    kind = Qt.WindowType
    for screen in application.screens():
        window = Drawing()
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
        windows.append(window)
    return windows


def by_xwayland(labels: list[Label]) -> None:
    application = _x_application()
    from PySide6.QtCore import QSocketNotifier, QTimer

    windows = _x_windows(application, lambda painter, screen: paint(painter, labels, screen.x, screen.y))
    for window in windows:
        window.show()
    closed = QSocketNotifier(sys.stdin.fileno(), QSocketNotifier.Type.Read)
    closed.activated.connect(application.quit)
    QTimer.singleShot(int(MAX_S * 1000), application.quit)
    QTimer.singleShot(0, lambda: print("shown", flush=True))
    application.exec()


def frame_by_xwayland() -> None:
    application = _x_application()
    application.setQuitOnLastWindowClosed(False)
    from PySide6.QtCore import QSocketNotifier, QTimer

    states, state, windows = States(), None, []

    def paint_on(painter: Any, screen: Screen) -> None:
        if state is not None and (area := _area(state["box"], screen)) > 0:
            others = [Screen(w.x(), w.y(), w.width(), w.height()) for w in windows]
            largest = area >= max(_area(state["box"], other) for other in others)
            paint_frame(painter, state, screen, label=largest)

    def hide() -> None:
        for window in windows:
            window.close()
        windows.clear()

    silence = QTimer()
    silence.setSingleShot(True)
    silence.setInterval(int(SILENCE_S * 1000))
    silence.timeout.connect(hide)

    def read() -> None:
        nonlocal state
        state = states.latest(state)
        if states.ended:
            application.quit()
        elif state is None:
            silence.stop()
            hide()
        else:
            silence.start()
            if not windows:  # made at each showing: the screens may have changed
                windows.extend(_x_windows(application, paint_on))
                for window in windows:
                    window.show()
            for window in windows:
                window.update()

    notifier = QSocketNotifier(sys.stdin.fileno(), QSocketNotifier.Type.Read)
    notifier.activated.connect(read)
    application.exec()


def main() -> int:
    frame = "--frame" in sys.argv[1:]
    labels = [] if frame else [tuple(label) for label in json.loads(sys.stdin.readline())]
    conn = None
    with contextlib.suppress(WindowsUnavailable):
        conn = Connection()
    if conn is not None:
        with conn:
            registry = Registry(conn)
            if LAYER_SHELL in registry.globals:
                if not frame:
                    by_layers(registry, labels)
                    return 0
                conn.close()
                frame_by_layers()
                return 0
    if not os.environ.get("DISPLAY"):
        print("neither zwlr_layer_shell_v1 nor XWayland", file=sys.stderr)
        return 1
    if frame:
        frame_by_xwayland()
    else:
        by_xwayland(labels)
    return 0


if __name__ == "__main__":
    sys.exit(main())
