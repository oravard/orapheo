"""What the pages of the first-launch guide are made of: the narrator, the subtitles, the moving
bars, a page's skeleton (the window: ui/wizard.py)."""

from __future__ import annotations

import errno
import math
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QPainter, QPalette
from PySide6.QtWidgets import QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

from orapheo.translations import tr
from orapheo.tts.speaker import Speaker
from orapheo.wizard.voice import GuideEngine

if TYPE_CHECKING:
    from orapheo.ui.wizard import WizardWindow

TICK_MS = 80


class Narrator(QObject):
    """Says lines one after the other, and tells which one: the subtitles follow."""

    line = Signal(int)  # the line being said; -1: none any more
    finished = Signal()  # all said (at once when the voice is cut)
    trouble = Signal(str)  # the output refused the sound
    _was_cut = Signal()

    def __init__(
        self,
        speaker_factory: Callable[..., Speaker],
        silent: bool = False,
        hold: Callable[[str], bool] = lambda line: False,
    ) -> None:
        """``hold(line)``: it cannot be said yet, but soon (the voice is being loaded)."""
        super().__init__()
        self._hold = hold
        self._new_speaker = speaker_factory
        self.speaker: Speaker | None = None
        self.silent = silent
        self.lines: list[str] = []
        self._next: int | None = None  # the line to say next; None: nothing under way
        self._lock = threading.RLock()  # ``cut`` comes from another thread
        self._was_cut.connect(self._after_cut)
        self._timer = QTimer(self)
        self._timer.setInterval(TICK_MS)
        self._timer.timeout.connect(self._tick)

    @property
    def speaking(self) -> bool:
        return self._next is not None and not self.silent

    def use(self, engine: GuideEngine, output: str | None) -> None:
        """Another language or another output."""
        self._drop_speaker()
        self.speaker = self._new_speaker(engine, output)
        self.speaker.start()

    def tell(self, lines: list[str]) -> None:
        self.lines = list(lines)
        self.repeat()

    def repeat(self) -> None:
        self.hush()
        self._next = 0
        self._timer.start()  # not at once: ``finished`` never comes before ``tell`` returns

    def hush(self) -> None:
        """Stop speaking, without ``finished``."""
        self._timer.stop()
        with self._lock:
            self._next = None
            if self.speaker is not None:
                self.speaker.stop()
        self.line.emit(-1)

    def cut(self) -> bool:
        """Hush, from any thread: the user speaks, and the microphone must not hear the guide.
        True when it was speaking just before."""
        with self._lock:
            speaking, self._next = self.speaking, None
            recent = self.speaker.stop() if self.speaker is not None else False
        self._was_cut.emit()
        return bool(recent) or speaking

    def _after_cut(self) -> None:
        if self._next is None:  # nothing new to say since
            self._timer.stop()
            self.line.emit(-1)

    def set_silent(self, silent: bool) -> None:
        self.silent = silent
        if silent and self.speaker is not None:
            self.speaker.stop()  # the rest is not said: the next tick ends

    def _tick(self) -> None:
        with self._lock:
            index = self._next
            if index is None or self.speaker is None:
                return
            ended = self.silent or (not self.speaker.busy and index >= len(self.lines))
            if not ended and (self.speaker.busy or self._hold(self.lines[index])):
                return
            failure = "" if self.silent or not index else self.speaker.failure
            if failure:
                self.trouble.emit(failure)
            if not ended:
                self._next = index + 1
                self.line.emit(index)  # first: the page stops listening
                self.speaker.say(self.lines[index])
        if ended:
            self._end()

    def _end(self) -> None:
        self._timer.stop()
        self._next = None
        self.line.emit(-1)
        self.finished.emit()

    def _drop_speaker(self) -> None:
        old, self.speaker = self.speaker, None
        if old is not None:
            old.stop()
            threading.Thread(target=old.close, name="guide-voice-close", daemon=True).start()

    def close(self) -> None:
        self.hush()
        self._drop_speaker()


class SentenceField(QLineEdit):
    """Enter reads the sentence, without pressing the window's main button."""

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.returnPressed.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class Waves(QWidget):
    """Bars moving while the guide speaks: seen by who hears nothing."""

    BARS = 5

    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(QSize(44, 32))
        self._timer = QTimer(self)
        self._timer.setInterval(60)
        self._timer.timeout.connect(self.update)

    def set_moving(self, moving: bool) -> None:
        if moving:
            self._timer.start()
        else:
            self._timer.stop()
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        moving = self._timer.isActive()
        role = QPalette.ColorRole.Highlight if moving else QPalette.ColorRole.PlaceholderText
        painter.setBrush(self.palette().color(role))
        step = self.width() / self.BARS
        now = time.monotonic()
        for i in range(self.BARS):
            level = 0.55 + 0.45 * math.sin(now * (7 + 1.7 * i) + 2.1 * i) if moving else 0.0
            height = 4 + level * (self.height() - 4)
            painter.drawRoundedRect(
                QRectF(i * step + 1.5, (self.height() - height) / 2, step - 3, height), 2, 2
            )


class Subtitles(QWidget):
    """The lines being told; the current one bright, the others dimmed."""

    def __init__(self) -> None:
        super().__init__()
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(12)
        self.labels: list[QLabel] = []

    def show_lines(self, lines: list[str]) -> None:
        for label in self.labels:
            self._layout.removeWidget(label)
            label.hide()
            label.deleteLater()
        self.labels = []
        for line in lines:
            label = QLabel(tr(line))
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            font = label.font()
            font.setPointSizeF(font.pointSizeF() * 1.35)
            label.setFont(font)
            self._layout.addWidget(label)
            self.labels.append(label)

    def highlight(self, index: int) -> None:
        for i, label in enumerate(self.labels):
            role = (
                QPalette.ColorRole.PlaceholderText if index >= 0 and i != index else QPalette.ColorRole.Text
            )
            palette = label.palette()
            palette.setColor(QPalette.ColorRole.WindowText, self.palette().color(role))
            label.setPalette(palette)


def megabytes(size: int) -> str:
    return f"{size / 1e6:.0f}"


def explain(error: Exception | None) -> str:
    """Why a model could not be prepared, for the user."""
    if isinstance(error, OSError) and error.errno == errno.ENOSPC:
        return tr("Il n'y a plus assez de place sur le disque.")
    chain, seen = error, []
    while chain is not None and chain not in seen:
        seen.append(chain)
        name = type(chain).__name__
        if isinstance(chain, ImportError):
            return tr("La voix locale n'est pas installée avec cette version d'Orapheo.")
        if (
            name in ("LocalEntryNotFoundError", "OfflineModeIsEnabled")
            or "Connect" in name
            or "Timeout" in name
        ):
            return tr("Internet ne répond pas (huggingface.co, d'où viennent la voix et la transcription).")
        chain = chain.__cause__ or chain.__context__
    return f"{type(error).__name__} : {error}"


def button(text: str, action: Callable[[], None]) -> QPushButton:
    made = QPushButton(text)
    made.setAutoDefault(False)
    made.clicked.connect(lambda _checked=False: action())
    return made


class Page(QWidget):
    """One step. ``first`` and ``second``: the buttons at the bottom right."""

    key = ""
    number = 0

    def __init__(self, window: WizardWindow) -> None:
        super().__init__()
        self.wizard = window
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(12)

    def title(self) -> str:
        return ""

    def enter(self) -> None: ...

    def told(self) -> None:
        """All the lines were said."""

    def interrupted(self) -> None:
        """The guide speaks (« Répéter » too): the microphone must not hear it."""

    def leave(self) -> None:
        """Another page comes, or the window closes."""

    def trouble(self, text: str) -> None:
        """The audio output refused the sound."""

    def followed(self) -> None:
        """Several times a second: the preparations (``wizard.stage``, ``wizard.hearing``)."""

    def retried(self) -> None: ...

    def dictated(self, status) -> None:
        """What the dictation does, once the guide has started it (a pipeline ``Status``)."""

    def first(self) -> None: ...

    def second(self) -> None: ...

    def back(self) -> None: ...

    def _text(self, text: str = "") -> QLabel:
        label = QLabel(text)
        label.setWordWrap(True)
        label.setTextFormat(Qt.TextFormat.PlainText)
        return label
