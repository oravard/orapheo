"""Tray icons, drawn at runtime: a white microphone on a disc whose color shows the state.

The disc keeps the icon readable on light and dark panels alike.
"""

from __future__ import annotations

from enum import Enum

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap

from aivoicecontrol.translations import N_


class TrayState(Enum):
    LOADING = "loading"
    READY = "ready"
    LISTENING = "listening"
    COMMAND = "command"  # listening to a voice command
    PROCESSING = "processing"
    THINKING = "thinking"  # the agent works on a voice command
    FOLLOW_UP = "follow_up"  # hands-free: a request may follow without the name
    DICTATING = "dictating"  # hands-free streaming dictation: the text typed while speaking
    PAUSED = "paused"
    ERROR = "error"


LABELS = {  # translated where shown (translations.tr)
    TrayState.LOADING: N_("Chargement…"),
    TrayState.READY: N_("Prêt"),
    TrayState.LISTENING: N_("Écoute"),
    TrayState.COMMAND: N_("Écoute (commande)"),
    TrayState.PROCESSING: N_("Transcription…"),
    TrayState.THINKING: N_("Réflexion…"),
    TrayState.FOLLOW_UP: N_("À l'écoute de la suite"),
    TrayState.DICTATING: N_("Dictée en cours"),
    TrayState.PAUSED: N_("En pause"),
    TrayState.ERROR: N_("Erreur"),
}

_COLORS = {
    TrayState.LOADING: "#8a94a6",
    TrayState.READY: "#3d5a80",
    TrayState.LISTENING: "#e03131",
    TrayState.COMMAND: "#ae3ec9",
    TrayState.PROCESSING: "#e8890c",
    TrayState.THINKING: "#7048e8",
    TrayState.FOLLOW_UP: "#9c7ee8",
    TrayState.DICTATING: "#e03131",
    TrayState.PAUSED: "#8a94a6",
    TrayState.ERROR: "#c92a2a",
}

SIZE = 64


def make_icon(state: TrayState, phase: int | None = None) -> QIcon:
    """``phase`` animates the three dots of the waiting states: one dot lit at a time."""
    return QIcon(make_pixmap(state, phase=phase))


def make_pixmap(state: TrayState, size: int = SIZE, *, phase: int | None = None) -> QPixmap:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(size / SIZE, size / SIZE)

    disc = QColor(_COLORS[state])
    if state is TrayState.PAUSED:
        disc.setAlpha(150)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(disc)
    p.drawEllipse(QRectF(2, 2, 60, 60))

    _draw_microphone(p, QColor("white"))

    if state is TrayState.PAUSED:  # struck-through microphone
        p.setPen(QPen(QColor("white"), 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(17, 15), QPointF(47, 49))
    elif state in (TrayState.LOADING, TrayState.THINKING):  # three dots
        p.setPen(Qt.PenStyle.NoPen)
        for i, x in enumerate((40, 47, 54)):
            lit = phase is None or i == phase % 3
            dot = QColor("white")
            if not lit:
                dot.setAlpha(110)
            p.setBrush(dot)
            radius = 4 if lit and phase is not None else 3
            p.drawEllipse(QPointF(x, 52), radius, radius)
    elif state is TrayState.ERROR:  # exclamation badge
        p.setPen(QPen(QColor("white"), 2))
        p.setBrush(QColor("#f59f00"))
        p.drawEllipse(QRectF(38, 36, 24, 24))
        font = QFont()
        font.setBold(True)
        font.setPixelSize(19)
        p.setFont(font)
        p.setPen(QColor("white"))
        p.drawText(QRectF(38, 36, 24, 24), Qt.AlignmentFlag.AlignCenter, "!")
    p.end()
    return pix


def _draw_microphone(p: QPainter, color: QColor) -> None:
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(color))
    p.drawRoundedRect(QRectF(25, 12, 14, 24), 7, 7)  # capsule
    pen = QPen(color, 4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    cradle = QPainterPath()
    cradle.moveTo(19, 28)
    cradle.cubicTo(19, 46, 45, 46, 45, 28)
    p.drawPath(cradle)
    p.drawLine(QPointF(32, 42), QPointF(32, 50))  # stand
    p.drawLine(QPointF(25, 51), QPointF(39, 51))  # base
