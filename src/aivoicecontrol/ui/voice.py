"""« Enregistrer ma voix »: the assistant's name said by the user at three distances, then a
sentence without it; the templates are made and checked (wake/voice.py), and saved on this
computer. The hands-free listening is paused meanwhile (``on_recording``): it would wake up."""

from __future__ import annotations

import threading
from collections.abc import Callable

import numpy as np
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from aivoicecontrol.wake.voice import POSITIONS, TAKES_ASKED

MAX_RECORDING_S = 15.0
CALIBRATION = (
    "Il faudrait penser à acheter du pain ce soir, et appeler la banque demain matin "
    "pour avancer le rendez-vous."
)


def _steps(name: str) -> list[tuple[str, str]]:
    say = (
        f"Cliquez sur « Enregistrer », puis dites « {name} » {TAKES_ASKED} fois, avec une petite pause "
        "entre chaque, en variant un peu le ton (neutre, appel, question, rapide, posé). "
        "Cliquez sur « Arrêter » à la fin."
    )
    return [
        ("near", f"<b>1/4 — Près du micro</b>, à votre place de dictée.<br>{say}"),
        (
            "usual",
            f"<b>2/4 — À votre place habituelle</b> quand vous parlez sans toucher le clavier.<br>{say}",
        ),
        (
            "far",
            "<b>3/4 — Loin du micro</b> : l'endroit le plus éloigné d'où vous parleriez encore à "
            f"l'assistant, voix normale, sans forcer.<br>{say}",
        ),
        (
            "calibration",
            "<b>4/4 — Une phrase sans le prénom</b>, à votre place habituelle : elle montre à quel "
            f"point des mots ordinaires ressemblent au prénom. Lisez :<br><i>« {CALIBRATION} »</i>",
        ),
    ]


class _Signals(QObject):
    analysed = Signal(object)  # number of names found, or an Exception
    built = Signal(object)  # (VoiceModel, Tuning), or an Exception


class VoiceDialog(QDialog):
    def __init__(
        self,
        name: str,
        *,
        device: str | None = None,
        on_recording: Callable[[bool], None] | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle("Enregistrer ma voix")
        self.setMinimumWidth(560)
        self.name = name
        self.device = device
        self.model = None  # the saved VoiceModel, once done
        self._on_recording = on_recording
        self._steps = _steps(name)
        self._index = 0
        self._audio: dict[str, np.ndarray] = {}
        self._recorder = None
        self._elapsed = 0.0
        self._signals = _Signals()
        self._signals.analysed.connect(self._analysed)
        self._signals.built.connect(self._built)
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._tick)

        intro = QLabel(
            f"L'assistant apprend à reconnaître « {name} » <b>dans votre voix</b>, de près comme de "
            "loin, même au milieu d'une phrase. Les enregistrements restent sur cet ordinateur. "
            "Environ une minute et demie."
        )
        intro.setWordWrap(True)
        self.instruction = QLabel()
        self.instruction.setWordWrap(True)
        self.instruction.setTextFormat(Qt.TextFormat.RichText)
        self.progress = QProgressBar()
        self.progress.setRange(0, int(MAX_RECORDING_S * 10))
        self.progress.setTextVisible(False)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.record = QPushButton("Enregistrer")
        self.record.clicked.connect(self._toggle)
        self.next = QPushButton("Suivant")
        self.next.clicked.connect(self._next)
        self.cancel = QPushButton("Annuler")
        self.cancel.setAutoDefault(False)
        self.cancel.clicked.connect(self.reject)
        buttons = QHBoxLayout()
        buttons.addWidget(self.record)
        buttons.addStretch()
        buttons.addWidget(self.cancel)
        buttons.addWidget(self.next)

        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addWidget(self.instruction)
        layout.addWidget(self.progress)
        layout.addWidget(self.status)
        layout.addLayout(buttons)
        self.finished.connect(self._closed)
        if self._on_recording is not None:
            self._on_recording(True)
        self._show_step()

    # --- steps ---------------------------------------------------------------------------

    def _show_step(self) -> None:
        _, text = self._steps[self._index]
        self.instruction.setText(text)
        self.status.setText("")
        self.progress.setValue(0)
        self.record.setText("Enregistrer")
        self.record.setEnabled(True)
        self.next.setEnabled(False)
        self.next.setText("Terminer" if self._index == len(self._steps) - 1 else "Suivant")

    def _toggle(self) -> None:
        if self._recorder is None:
            self._start()
        else:
            self._stop()

    def _start(self) -> None:
        from aivoicecontrol.audio.capture import Recorder

        try:
            self._recorder = Recorder(self.device, max_duration_s=MAX_RECORDING_S + 1)
            self._recorder.start()
        except Exception as exc:
            self._recorder = None
            self.status.setText(f"Micro indisponible : {exc}")
            return
        self._elapsed = 0.0
        self.record.setText("Arrêter")
        self.next.setEnabled(False)
        self.status.setText("● Enregistrement en cours…")
        self._timer.start()

    def _tick(self) -> None:
        self._elapsed += 0.1
        self.progress.setValue(int(self._elapsed * 10))
        if self._elapsed >= MAX_RECORDING_S:
            self._stop()

    def _stop(self) -> None:
        self._timer.stop()
        recorder, self._recorder = self._recorder, None
        if recorder is None:
            return
        audio = recorder.stop()
        key, _ = self._steps[self._index]
        self._audio[key] = audio
        self.record.setText("Recommencer")
        self.record.setEnabled(False)
        if key == "calibration":
            self.record.setEnabled(True)
            self.next.setEnabled(len(audio) > 16000)
            self.status.setText("Phrase enregistrée." if len(audio) > 16000 else "Trop court : recommencez.")
            return
        self.status.setText("Analyse…")
        threading.Thread(target=self._analyse, args=(audio,), name="voice-takes", daemon=True).start()

    def _analyse(self, audio: np.ndarray) -> None:
        from aivoicecontrol.wake.voice import find_takes

        try:
            result: object = len(find_takes(audio))
        except Exception as exc:
            result = exc
        self._signals.analysed.emit(result)

    def _analysed(self, result: object) -> None:
        self.record.setEnabled(True)
        if isinstance(result, Exception):
            self.status.setText(f"Analyse impossible : {result}")
            return
        found = int(result)
        if found > TAKES_ASKED + 1:  # sounds of the room taken for the name
            self.status.setText(
                f"{found} sons entendus pour {TAKES_ASKED} « {self.name} » : des bruits ont peut-être été "
                "pris pour le prénom. Mieux vaut recommencer au calme ; sinon, ceux qui ressemblent au "
                "bruit seront écartés."
            )
        elif found >= 4:
            self.status.setText(f"✓ {found} « {self.name} » entendus.")
        elif found == 3:
            self.status.setText(f"3 « {self.name} » entendus seulement : c'est suffisant, mais 5 font mieux.")
        else:
            self.status.setText(
                f"{found} « {self.name} » entendu(s) : recommencez, avec une pause d'une seconde "
                "entre chaque."
            )
        self.next.setEnabled(found >= 3)

    def _next(self) -> None:
        if self._index < len(self._steps) - 1:
            self._index += 1
            self._show_step()
            return
        self.record.setEnabled(False)
        self.next.setEnabled(False)
        self.status.setText("Préparation des modèles de votre voix…")
        threading.Thread(target=self._build, name="voice-build", daemon=True).start()

    def _build(self) -> None:
        from aivoicecontrol.wake.voice import Encoder, build_voice

        try:
            encoder = Encoder()
            encoder.load()
            recordings = {p: self._audio[p] for p in POSITIONS if p in self._audio}
            result: object = build_voice(self.name, recordings, encoder, self._audio.get("calibration"))
        except Exception as exc:
            result = exc
        self._signals.built.emit(result)

    def _built(self, result: object) -> None:
        if isinstance(result, Exception):
            self.status.setText(f"Échec : {result}")
            self.next.setEnabled(True)
            return
        model, tuning = result
        lines = []
        if len(model.templates) < 6:
            lines.append("Trop peu de prises utilisables : recommencez le réglage.")
        else:
            model.save()
            self.model = model
            lines.append(f"✓ Votre voix est enregistrée ({len(model.templates)} prises).")
        lines += tuning.warnings
        self.status.setText("<br>".join(lines))
        self.cancel.setText("Fermer")
        self.next.hide()

    def _closed(self, _result: int) -> None:
        self._timer.stop()
        if self._recorder is not None:
            self._recorder.cancel()
            self._recorder = None
        if self._on_recording is not None:
            self._on_recording(False)
            self._on_recording = None


def name_not_recorded(name: str) -> str:
    """The warning when the user's voice is recorded for another name than ``name``; "" when
    ``name`` is recorded, or no name is."""
    from aivoicecontrol.wake.voice import other_recorded_names

    others = other_recorded_names(name)
    if not others:
        return ""
    recorded = ", ".join(f"« {n} »" for n in others)
    return (
        f"Votre voix est enregistrée pour {recorded}, pas pour « {name} » : le réveil sera plus lent "
        "(jusqu'à 3 s après le prénom) tant que vous n'enregistrez pas ce prénom."
    )


def voice_summary(name: str) -> str:
    """One line for the settings: is the name recorded in the user's voice?"""
    from aivoicecontrol.wake.voice import VoiceModel

    model = VoiceModel.for_name(name)
    if model is None:
        if warning := name_not_recorded(name):
            return f"<span style='color:#e8590c'>⚠ {warning}</span>"
        return "Pas encore enregistrée : le prénom est cherché en transcrivant le début de chaque phrase."
    when = f" le {model.created}" if model.created else ""
    return f"Enregistrée{when} ({len(model.templates)} prises) : le prénom est reconnu à votre voix."
