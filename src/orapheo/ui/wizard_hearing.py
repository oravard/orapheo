"""The guide's pages where the user speaks: the microphone, then the transcription.

The guide listens only once it has finished its lines (``told``), and stops as soon as it speaks
again (``interrupted``): it would hear itself.
"""

from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING

import numpy as np
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from orapheo.audio import level
from orapheo.audio.capture import CaptureError
from orapheo.stt.speed import LONG_S
from orapheo.translations import tr
from orapheo.ui.audio_test import LevelBar, play_back
from orapheo.ui.wizard_parts import Page, button
from orapheo.wizard import texts
from orapheo.wizard.ear import Ear, MicCheck, Sentence
from orapheo.wizard.voice import Stage

if TYPE_CHECKING:
    from orapheo.ui.wizard import WizardWindow

log = logging.getLogger(__name__)

LISTEN_MS = 50
SEARCH_S = 15.0
SPEECH_WAITED_S = 15.0
OTHERS_S = 1.0  # a first microphone hears the user: the others are given this long to do better
MAX_MICROPHONES = 6  # listened to at once


class _MicRow(QWidget):
    """One of the microphones listened to at once."""

    def __init__(self, name: str, ear: Ear) -> None:
        super().__init__()
        self.name, self.ear = name, ear
        self.bar = LevelBar()
        label = QLabel(name)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        column = QVBoxLayout(self)  # the name whole: two inputs of a sound card differ by its end
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(2)
        column.addWidget(label)
        column.addWidget(self.bar)


class MicPage(Page):
    """« Your turn to speak »: the microphone chosen, and whether the user is well heard."""

    key, number = "mic", 4
    REACTIONS = {  # noqa: RUF012
        level.LOW: texts.MIC_LOW,
        level.NOISY: texts.MIC_NOISY,
        level.CLIPPING: texts.MIC_LOUD,
    }

    def __init__(self, window: WizardWindow) -> None:
        super().__init__(window)
        self._part = ""  # none, check, search, good
        self._said: set[str] = set()  # the remarks already made aloud: not repeated
        self._searched = False
        self._hears = False  # this microphone has heard the user
        self._ear: Ear | None = None
        self._rows: list[_MicRow] = []
        self._heard: tuple[np.ndarray, int] | None = None  # the user's words
        self._found_s = 0.0
        self.check = MicCheck()
        self._timer = QTimer(self)
        self._timer.setInterval(LISTEN_MS)
        self._timer.timeout.connect(self._tick)

        self.choice = QComboBox()
        self.choice.setAccessibleName(tr("Micro"))
        self.choice.setMinimumContentsLength(24)
        self.choice.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.choice.activated.connect(self._chosen)
        row = QHBoxLayout()
        row.addWidget(QLabel(tr("Micro :")))
        row.addWidget(self.choice, 1)
        row.addWidget(button(tr("Actualiser la liste"), self._refresh))
        self.box.addLayout(row)
        self.bar = LevelBar()
        self.box.addWidget(self.bar)
        self.status = self._text()
        self.box.addWidget(self.status)
        self.others = QWidget()
        self._others = QVBoxLayout(self.others)
        self._others.setContentsMargins(0, 0, 0, 0)
        self.box.addWidget(self.others)
        self.others.hide()
        self.replay = QWidget()
        row = QHBoxLayout(self.replay)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(button(tr("Réécouter mes paroles"), self._play))
        row.addWidget(button(tr("Recommencer"), self._again))
        row.addStretch()
        self.box.addWidget(self.replay)
        self.replay.hide()

    def title(self) -> str:
        return tr("Votre micro")

    def enter(self) -> None:
        if self._fill():
            self._ask(texts.MIC_TURN, texts.MIC_SPEAK)

    def leave(self) -> None:
        self._close_ears()

    def back(self) -> None:
        self.wizard.go("voices" if self.wizard.stage is not None else "sound")

    def first(self) -> None:
        if self._part == "none":
            self._refresh()
            return
        self.wizard.save()
        self.wizard.go(WritePage.key)

    def second(self) -> None:
        self.wizard.close()

    # --- the list ---

    def _fill(self) -> bool:
        """The microphones; False when there is none (the guide says it)."""
        names, chosen = self.wizard.microphones(), self.wizard.config.audio.input_device
        self.choice.clear()
        self.choice.addItem(tr("Micro par défaut du système"), None)
        for name in names:
            self.choice.addItem(name, name)
        if chosen and self.choice.findData(chosen) < 0:
            self.choice.addItem(chosen, chosen)
        self.choice.setCurrentIndex(max(0, self.choice.findData(chosen)))
        if names:
            return True
        self._part = "none"
        self.wizard.set_buttons(tr("Chercher à nouveau"), tr("Fermer le guide"), back=True)
        self.wizard.tell(texts.MIC_NONE)
        return False

    def _refresh(self) -> None:
        self._close_ears()
        self.wizard.refresh_devices()
        self._searched = False
        if self._fill():
            self._ask(texts.MIC_SPEAK)

    def _chosen(self, _index: int) -> None:
        self.wizard.config.audio.input_device = self.choice.currentData()
        self._hears = False
        self._again()

    def _again(self) -> None:
        self._said.clear()
        self._ask(texts.MIC_SPEAK)

    # --- speaking, then listening ---

    def _ask(self, *lines: str) -> None:
        """Say ``lines``, then listen to the microphone chosen."""
        self._close_ears()
        self._part = "check"
        self.bar.show()
        self.replay.hide()
        self.others.hide()
        self.status.clear()
        self.wizard.set_buttons(
            tr("Continuer quand même") if self._said else tr("Passer cette étape"), back=True
        )
        self.wizard.tell(*lines)

    def interrupted(self) -> None:
        self._close_ears()

    def told(self) -> None:
        if self._part == "check":
            self._listen()
        elif self._part == "search":
            self._listen_to_all()

    def _close_ears(self) -> None:
        self._timer.stop()
        if self._ear is not None:
            self._ear.stop()
            self._ear = None
        for row in self._rows:
            row.ear.stop()
        self.bar.set_reading(None)

    def _listen(self) -> None:
        self._close_ears()
        ear = self.wizard.new_ear(self.wizard.config.audio.input_device)
        try:
            ear.start()
        except CaptureError as exc:
            ear.stop()
            self._verdict(level.NO_SIGNAL)
            self.status.setText(tr("Micro impossible à ouvrir : {error}").format(error=exc))
            return
        self._ear = ear
        self.check.restart()
        self._timer.start()

    def _tick(self) -> None:
        if self._part == "search":
            self._compare()
            return
        if self._ear is None:
            return
        reading = self._ear.meter.read()
        self.bar.set_reading(reading)
        self.status.setText(reading.message)
        if (verdict := self.check.read(reading)) is not None:
            if self.check.spoken_s:
                self._heard = self._ear.last(self.check.spoken_s + 1.0)
            self._verdict(verdict, reading.message)

    def _verdict(self, verdict: str, message: str = "") -> None:
        if verdict == level.GOOD:
            self._close_ears()
            self._part = "good"
            self.status.setText(message)
            self.replay.show()
            self.wizard.set_buttons(tr("Continuer"), back=True)
            self.wizard.tell(texts.MIC_GOOD, texts.MIC_NEXT)
            return
        silent = verdict in (level.NO_SIGNAL, level.MUTED, level.WAITING)
        self._hears |= not silent
        if verdict == level.WAITING and self._hears:  # the user is thinking, or moving the microphone
            self.check.restart()
        elif silent and not self._searched and len(self.wizard.microphones()) > 1:
            self._search()
        elif verdict not in self._said and not (silent and level.WAITING in self._said):
            self._said.add(level.WAITING if silent else verdict)
            self._ask(texts.MIC_NOTHING if silent else self.REACTIONS[verdict])
            self.status.setText(message)
        else:  # already said: shown only, and the meter goes on
            self.check.restart()

    def _play(self) -> None:
        self.wizard.narrator.hush()
        if self._heard is None:
            return
        try:
            play_back(*self._heard, self.wizard.config.tts.output_device)
        except Exception as exc:
            self.status.setText(tr("Lecture impossible : {error}").format(error=exc))

    # --- which microphone hears the user? ---

    def _search(self) -> None:
        self._close_ears()
        self._searched = True
        self._part = "search"
        self.bar.hide()
        self.status.clear()
        for row in self._rows:
            self._others.removeWidget(row)
            row.hide()
            row.deleteLater()
        self._rows = []
        for name in self.wizard.microphones()[:MAX_MICROPHONES]:
            row = _MicRow(name, self.wizard.new_ear(name))
            self._others.addWidget(row)
            self._rows.append(row)
        self.others.show()
        self.wizard.set_buttons(tr("Passer cette étape"), back=True)
        self.wizard.tell(texts.MIC_SEARCH)

    def _listen_to_all(self) -> None:
        self._close_ears()
        for row in self._rows:
            try:
                row.ear.start()
                row.setEnabled(True)
            except CaptureError as exc:
                log.info("Microphone %r not listened to: %s", row.name, exc)
                row.ear.stop()
                row.setEnabled(False)
        self._found_s = 0.0
        self._waited_s = 0.0
        self._timer.start()

    def _compare(self) -> None:
        self._waited_s += LISTEN_MS / 1000
        best, best_snr = None, 0.0
        for row in self._rows:
            if not row.isEnabled():
                continue
            reading = row.ear.meter.read()
            row.bar.set_reading(reading)
            if reading.snr_db is not None and reading.snr_db > best_snr:
                best, best_snr = row, reading.snr_db
        if best is not None:
            self._found_s += LISTEN_MS / 1000
            if self._found_s >= OTHERS_S:
                self.wizard.config.audio.input_device = best.name
                self._hears = True
                self.choice.setCurrentIndex(max(0, self.choice.findData(best.name)))
                self._ask(texts.MIC_FOUND)
        elif self._waited_s >= SEARCH_S:
            self._said.add(level.WAITING)
            self._ask(texts.MIC_NOTHING)


class _Signals(QObject):
    written = Signal(object)  # (text, seconds), or an Exception


class WritePage(Page):
    """What the user says is written by the computer."""

    key, number = "transcription", 5

    def __init__(self, window: WizardWindow) -> None:
        super().__init__(window)
        self._part = ""  # waiting, failed, ask, listening, writing, result, idle
        self._ear: Ear | None = None
        self._sentence: Sentence | None = None
        self._waited_s = 0.0
        self._silences = 0
        self._offered = False  # another sentence, proposed aloud once
        self._signals = _Signals()
        self._signals.written.connect(self._written)
        self._timer = QTimer(self)
        self._timer.setInterval(LISTEN_MS)
        self._timer.timeout.connect(self._tick)

        self.bar = LevelBar()
        self.box.addWidget(self.bar)
        self.bar.hide()
        self.written = self._text()
        font = self.written.font()
        font.setPointSizeF(font.pointSizeF() * 1.6)
        self.written.setFont(font)
        self.written.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.box.addWidget(self.written)
        self.speed = self._text()
        self.box.addWidget(self.speed)
        self.other = button(tr("Dire une autre phrase"), self._another)
        self.box.addWidget(self.other, 0, Qt.AlignmentFlag.AlignLeft)
        self.other.hide()
        self.help = QWidget()
        row = QHBoxLayout(self.help)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(button(tr("Recommencer"), self._again))
        row.addWidget(button(tr("Vérifier le micro"), lambda: self.wizard.go(MicPage.key)))
        self.better = button(
            tr("Essayer un modèle plus précis ({size} Go)").format(size="1,6"), self._improve
        )
        if window.config.language != "fr":
            self.better.setText(self.better.text().replace("1,6", "1.6"))
        row.addWidget(self.better)
        row.addStretch()
        self.box.addWidget(self.help)
        self.help.hide()

    def title(self) -> str:
        return tr("Votre voix, écrite")

    def enter(self) -> None:
        self._begin()

    def leave(self) -> None:
        self._close_ear()

    def back(self) -> None:
        self.wizard.go(MicPage.key)

    # --- the model ---

    def _begin(self) -> None:
        hearing = self.wizard.hearing
        stage = hearing.stage if hearing is not None else Stage.DOWNLOADING
        if stage is Stage.READY:
            self._ask(texts.WRITE_TURN, texts.WRITE_SAY)
        elif stage is Stage.FAILED:
            self._part = "failed"
            self.wizard.set_buttons(tr("Continuer"), back=True)
            self.wizard.tell(texts.WRITE_FAILED)
        else:
            self._part = "waiting"
            self.wizard.set_buttons(tr("Un instant…"), back=True, enabled=False)
            self.wizard.tell(texts.WRITE_LOADING if stage is Stage.LOADING else texts.WRITE_WAIT)

    def followed(self) -> None:
        hearing = self.wizard.hearing
        done = hearing is not None and hearing.stage in (Stage.READY, Stage.FAILED)
        if self._part == "waiting" and done and not self.wizard.narrator.speaking:
            self._begin()

    def retried(self) -> None:
        if self._part == "failed":
            self._begin()

    def _improve(self) -> None:
        self._clear()
        self.wizard.hearing.improve()
        self._begin()

    # --- speaking, then listening ---

    def _ask(self, *lines: str) -> None:
        self._close_ear()
        self._part = "ask"
        self._clear()
        self.wizard.set_buttons(tr("Passer cette étape"), back=True)
        self.wizard.tell(*lines)

    def _clear(self) -> None:
        self.written.clear()
        self.speed.clear()
        self.other.hide()
        self.help.hide()

    def _again(self) -> None:
        self._silences = 0
        self._ask(texts.WRITE_SAY)

    def _another(self) -> None:
        self._silences = 0
        self._offered = True
        self._ask(texts.WRITE_OTHER)

    def interrupted(self) -> None:
        if self._part == "listening":
            self._part = "ask"
        self._close_ear()

    def told(self) -> None:
        if self._part == "ask":
            self._listen()

    def _close_ear(self) -> None:
        self._timer.stop()
        self.bar.hide()
        if self._ear is not None:
            self._ear.stop()
            self._ear = None

    def _listen(self) -> None:
        ear = self.wizard.new_ear(self.wizard.config.audio.input_device)
        try:
            ear.start()
        except CaptureError as exc:
            ear.stop()
            self._idle(tr("Micro impossible à ouvrir : {error}").format(error=exc))
            return
        self._ear, self._sentence, self._waited_s = ear, self.wizard.new_sentence(), 0.0
        self._part = "listening"
        self.speed.setText(tr("Je vous écoute…"))
        self.bar.show()
        self.wizard.set_buttons(tr("J'ai fini de parler"), back=True)
        self._timer.start()

    def _tick(self) -> None:
        if self._ear is None or self._sentence is None:
            return
        self._waited_s += LISTEN_MS / 1000
        self.bar.set_reading(self._ear.meter.read())
        for chunk, rate in self._ear.take():
            self._sentence.feed(chunk, rate)
        if self._sentence.over:
            self._write()
        elif not self._sentence.spoken and self._waited_s >= SPEECH_WAITED_S:
            self._nothing()

    def _idle(self, message: str) -> None:
        self._close_ear()
        self._part = "idle"
        self.speed.setText(message)
        self._offer_help()
        self.wizard.set_buttons(tr("Continuer quand même"), back=True)

    def _nothing(self) -> None:
        self._silences += 1
        if self._silences == 1:
            self._ask(texts.WRITE_NOTHING)
        else:
            self._idle(tr("Aucune parole entendue."))

    def _offer_help(self) -> None:
        hearing = self.wizard.hearing
        self.better.setVisible(hearing is not None and hearing.can_improve)
        self.help.show()

    # --- the text ---

    def _write(self) -> None:
        audio, hearing, language = self._sentence.audio, self.wizard.hearing, self.wizard.config.language
        self._close_ear()
        self._part = "writing"
        self.speed.setText(tr("Transcription…"))
        self.wizard.set_buttons(tr("Un instant…"), back=True, enabled=False)
        signals = self._signals

        def work() -> None:
            try:
                result: object = hearing.transcribe(audio, language)
            except Exception as exc:
                log.exception("The sentence could not be transcribed")
                result = exc
            signals.written.emit(result)

        threading.Thread(target=work, name="guide-writing", daemon=True).start()

    def _written(self, result: object) -> None:
        if self._part != "writing":  # another page meanwhile
            return
        if isinstance(result, Exception):
            self._idle(tr("Transcription impossible : {error}").format(error=result))
            return
        text, seconds = result
        if not text:
            self._nothing()
            return
        self._part = "result"
        slow = seconds >= LONG_S  # this sentence: the measure may have met a busy computer
        self.written.setText(text)
        shown = f"{max(seconds, 0.1):.1f}"
        if self.wizard.config.language == "fr":
            shown = shown.replace(".", ",")
        self.speed.setText(
            ("" if slow else "✔ ") + tr("Écrit en {seconds} s, sur votre ordinateur.").format(seconds=shown)
        )
        self.wizard.set_buttons(tr("C'est bien ça"), tr("Ce n'est pas ça"), back=True)
        self.other.show()
        offer = [] if self._offered else [texts.WRITE_OFFER]
        self._offered = True
        self.wizard.tell(texts.WRITE_RESULT, *([texts.WRITE_SLOW] if slow else []), *offer)

    def first(self) -> None:
        if self._part == "listening":
            if self._sentence.seconds and self._sentence.spoken:
                self._write()
            else:
                self._nothing()
            return
        hearing = self.wizard.hearing
        if hearing is not None and hearing.stage is Stage.READY:
            stt = self.wizard.config.stt
            stt.engine, stt.model, stt.device = "local", hearing.choice.model, hearing.choice.device
        self.wizard.save()
        self.wizard.go("dictation" if hearing is not None and hearing.stage is Stage.READY else "end")

    def second(self) -> None:
        self.other.hide()  # « Recommencer » is among the offers
        self._offer_help()
        self.wizard.set_buttons(tr("Continuer quand même"), back=True)
        self.wizard.tell(texts.WRITE_WRONG)
