"""The guide of the first launch (starting_wizard_plan.md): a window that explains each step aloud.

What is said is shown as well, the line being said brighter: subtitles. Two pages so far: the
sound (« Do you hear me? »), then the computer's voice, downloaded while recorded sentences
present the assistant. Each page changes two buttons at the bottom right; the rest of the
window (repeat, cut the voice, language, download) is the same everywhere.
"""

from __future__ import annotations

import errno
import logging
import math
import os
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QPainter, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from orapheo.config import Config, load_config, save_config
from orapheo.translations import set_language, tr
from orapheo.tts.speaker import Speaker
from orapheo.wizard import state as wizard_state
from orapheo.wizard import texts
from orapheo.wizard.voice import GuideEngine, Stage, VoicePreparation

log = logging.getLogger(__name__)

STEPS = 10  # of the whole guide, once written
TICK_MS = 80
FOLLOW_MS = 200
FIRST_WORDS_MS = 600  # the window is seen first
LANGUAGES = [("fr", "Français"), ("en", "English")]  # each in its own language
TRIAL_ENV = "ORAPHEO_WIZARD_TRIAL"  # its own folders (scripts/try_wizard.py): beside a running Orapheo


class Narrator(QObject):
    """Says lines one after the other, and tells which one: the subtitles follow."""

    line = Signal(int)  # the line being said; -1: none any more
    finished = Signal()  # all said (at once when the voice is cut)
    trouble = Signal(str)  # the output refused the sound

    def __init__(self, speaker_factory: Callable[..., Speaker], silent: bool = False) -> None:
        super().__init__()
        self._new_speaker = speaker_factory
        self.speaker: Speaker | None = None
        self.silent = silent
        self.lines: list[str] = []
        self._next: int | None = None  # the line to say next; None: nothing under way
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
        self._next = None
        if self.speaker is not None:
            self.speaker.stop()
        self.line.emit(-1)

    def set_silent(self, silent: bool) -> None:
        self.silent = silent
        if silent and self.speaker is not None:
            self.speaker.stop()  # the rest is not said: the next tick ends

    def _tick(self) -> None:
        if self._next is None or self.speaker is None:
            return
        if self.silent:
            self._end()
            return
        if self.speaker.busy:
            return
        if self._next and self.speaker.failure:
            self.trouble.emit(self.speaker.failure)
        if self._next >= len(self.lines):
            self._end()
            return
        index, self._next = self._next, self._next + 1
        self.line.emit(index)
        self.speaker.say(self.lines[index])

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
    """Why the voice could not be prepared, for the user."""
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
            return tr("Internet ne répond pas (huggingface.co, d'où vient la voix).")
        chain = chain.__cause__ or chain.__context__
    return f"{type(error).__name__} : {error}"


def _button(text: str, action: Callable[[], None]) -> QPushButton:
    button = QPushButton(text)
    button.setAutoDefault(False)
    button.clicked.connect(lambda _checked=False: action())
    return button


class WizardWindow(QDialog):
    WIDTH, HEIGHT = 740, 560
    SCREEN_SHARE = 0.85

    def __init__(
        self,
        config: Config,
        config_path: Path | None = None,
        *,
        outputs: Callable[[], list[str]] | None = None,
        session_to_reopen: Callable[[], bool] | None = None,
        engine_factory: Callable[[str], GuideEngine] = GuideEngine,
        speaker_factory: Callable[..., Speaker] | None = None,
        preparation_factory: Callable[[str], VoicePreparation] = VoicePreparation,
    ) -> None:
        super().__init__()
        from orapheo.audio.devices import output_names
        from orapheo.install import session_to_reopen as reopen

        self.config, self.config_path = config, config_path
        self.state = wizard_state.load()
        self._outputs = outputs or output_names
        self._session_to_reopen = session_to_reopen or reopen
        self._new_engine = engine_factory
        self._new_preparation = preparation_factory
        self.engine: GuideEngine | None = None
        self.preparation: VoicePreparation | None = None
        self.page: Page | None = None
        self._ended = False
        self._own_words = False  # what is read was typed by the user

        self.narrator = Narrator(speaker_factory or self._speaker, self.state.silent)
        self.narrator.line.connect(self._on_line)
        self.narrator.finished.connect(lambda: self.page.told() if self.page else None)
        self.narrator.trouble.connect(lambda text: self.page.trouble(text) if self.page else None)

        self._build()
        self._follow = QTimer(self)
        self._follow.setInterval(FOLLOW_MS)
        self._follow.timeout.connect(self._followed)
        self._follow.start()

        room = self.screen().availableGeometry()
        self.setMinimumWidth(560)
        self.resize(min(self.WIDTH, room.width()), min(self.HEIGHT, int(room.height() * self.SCREEN_SHARE)))
        self._use_voice()
        first = self.state.page if self.state.page in PAGES else SoundPage.key
        QTimer.singleShot(FIRST_WORDS_MS, lambda: self.go(first) if self.page is None else None)

    # --- the window around the pages ---------------------------------------------------------

    def _build(self) -> None:
        self.step = QLabel()
        self.step.setEnabled(False)
        self.language = QComboBox()
        for code, name in LANGUAGES:
            self.language.addItem(name, code)
        self.language.setCurrentIndex(max(0, self.language.findData(self.config.language)))
        self.language.currentIndexChanged.connect(self._language_chosen)
        top = QHBoxLayout()
        top.addWidget(self.step)
        top.addStretch()
        top.addWidget(self.language)

        self.waves = Waves()
        self.title = QLabel()
        font = self.title.font()
        font.setPointSizeF(font.pointSizeF() * 1.8)
        font.setBold(True)
        self.title.setFont(font)
        self.title.setWordWrap(True)
        heading = QHBoxLayout()
        heading.addWidget(self.waves)
        heading.addWidget(self.title, 1)

        self.subtitles = Subtitles()
        self._middle = QWidget()
        middle = QVBoxLayout(self._middle)
        middle.setSpacing(18)
        middle.addWidget(self.subtitles)
        self._place = QVBoxLayout()  # the page's own widgets
        middle.addLayout(self._place)
        middle.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(self._middle)

        self.download_text = QLabel()
        self.download_text.setWordWrap(True)
        self.download_text.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.download_bar = QProgressBar()
        self.download_bar.setTextVisible(False)
        self.download_bar.setFixedHeight(8)
        self.retry = _button("", self._retry)
        line = QHBoxLayout()
        line.addWidget(self.download_text, 1)
        line.addWidget(self.retry)
        self.download = QWidget()
        strip = QVBoxLayout(self.download)
        strip.setContentsMargins(0, 0, 0, 0)
        strip.addLayout(line)
        strip.addWidget(self.download_bar)
        self.download.hide()

        self.repeat = _button("", self.narrator.repeat)
        self.cut = _button("", lambda: self.set_silent(not self.narrator.silent))
        self.back = _button("", lambda: self.page.back() if self.page else None)
        self.second = _button("", lambda: self.page.second() if self.page else None)
        self.first = _button("", lambda: self.page.first() if self.page else None)
        self.first.setAutoDefault(True)
        self.first.setDefault(True)
        buttons = QHBoxLayout()
        buttons.addWidget(self.repeat)
        buttons.addWidget(self.cut)
        buttons.addStretch()
        for button in (self.back, self.second, self.first):
            buttons.addWidget(button)

        layout = QVBoxLayout(self)
        layout.setSpacing(16)
        layout.addLayout(top)
        layout.addLayout(heading)
        layout.addWidget(scroll, 1)
        layout.addWidget(self.download)
        layout.addLayout(buttons)
        self._texts()

    def _texts(self) -> None:
        """The window's own texts, in the language chosen."""
        self.setWindowTitle(tr("Orapheo — Guide de démarrage"))
        self.language.setAccessibleName(tr("Langue"))
        self.retry.setText(tr("Réessayer"))
        self.repeat.setText(tr("Répéter"))
        self.back.setText(tr("Retour"))
        self._show_cut()

    def _show_cut(self) -> None:
        self.cut.setText(tr("Remettre la voix") if self.narrator.silent else tr("Couper la voix"))
        self.repeat.setEnabled(not self.narrator.silent)

    def set_buttons(self, first: str, second: str = "", *, enabled: bool = True, back: bool = False) -> None:
        self.first.setText(first)
        self.first.setEnabled(enabled)
        self.second.setText(second)
        self.second.setVisible(bool(second))
        self.back.setVisible(back)

    def go(self, key: str, **options) -> None:
        self.narrator.hush()
        if self.page is not None:
            self._place.removeWidget(self.page)
            self.page.hide()
            self.page.deleteLater()
        self.page = PAGES[key](self, **options)
        self._place.addWidget(self.page)
        self.page.show()  # now, not at the next turn of the event loop
        self.step.setText(
            tr("Étape {number} sur {total}").format(number=self.page.number, total=STEPS)
            if self.page.number
            else ""
        )
        self.title.setText(self.page.title())
        self.state.page = "" if key == EndPage.key else key
        wizard_state.save(self.state)
        self._followed()
        self.page.enter()

    # --- the voice -----------------------------------------------------------------------------

    def _speaker(self, engine: GuideEngine, output: str | None) -> Speaker:
        from orapheo.tts import wake_signal

        return Speaker(engine, output_device=output, wake_signal=wake_signal(self.config))

    def _use_voice(self) -> None:
        """The guide's voice in the configuration's language, on its output."""
        language = self.config.language
        if self.engine is None or self.engine.language != language:
            self.engine = self._new_engine(language)
        self.narrator.use(self.engine, self.config.tts.output_device)

    def tell(self, *lines: str) -> None:
        self._own_words = False
        self.subtitles.show_lines(list(lines))
        self.narrator.tell([tr(line) for line in lines])

    def read(self, text: str) -> None:
        """A sentence typed by the user, read aloud: the subtitles stay as they are."""
        self.subtitles.highlight(-1)
        self._own_words = True
        self.narrator.tell([text])

    def _on_line(self, index: int) -> None:
        if not self._own_words:
            self.subtitles.highlight(index)
        self.waves.set_moving(index >= 0)

    def set_silent(self, silent: bool) -> None:
        self.narrator.set_silent(silent)
        self.state.silent = silent
        wizard_state.save(self.state)
        self._show_cut()
        if not silent and self.narrator.lines:
            self.narrator.repeat()

    def set_output(self, name: str | None) -> None:
        self.config.tts.output_device = name
        self._use_voice()

    def _language_chosen(self, _index: int) -> None:
        self.config.language = self.language.currentData()
        set_language(self.config.language)
        self._texts()
        self._use_voice()
        self.go(SoundPage.key)  # the voice is another one: heard again from the start

    def save(self) -> None:
        """The language and the output, in the configuration file (only when they change it)."""
        from orapheo.config import _with_language_voice

        saved = load_config(self.config_path)
        set_language(self.config.language)  # load_config took the file's
        if (saved.language, saved.tts.output_device) == (
            self.config.language,
            self.config.tts.output_device,
        ):
            return
        default = _with_language_voice(Config(language=saved.language)).tts.voice
        if saved.language != self.config.language and self.config.tts.voice == default:
            own = _with_language_voice(Config(language=self.config.language)).tts
            self.config.tts.voice, self.config.tts.fallback_voice = own.voice, own.fallback_voice
        save_config(self.config, self.config_path)

    # --- the voice's download ------------------------------------------------------------------

    def prepare(self) -> None:
        """Download the computer's voice for this language, unless it is under way."""
        if self.preparation is None or self.preparation.language != self.config.language:
            self.preparation = self._new_preparation(self.config.language)
            self.preparation.start()
            self._followed()

    def _retry(self) -> None:
        if self.preparation is not None:
            self.preparation.start()
            self._followed()
            if self.page is not None:
                self.page.retried()

    @property
    def stage(self) -> Stage | None:
        return self.preparation.stage if self.preparation is not None else None

    def give_voice(self) -> None:
        """The computer's voice, once ready, to the guide."""
        if (
            self.stage is Stage.READY
            and self.engine is not None
            and self.engine.language == self.preparation.language
        ):
            self.engine.live = self.preparation.engine

    def _followed(self) -> None:
        """Show the download, and give the voice to the guide once it is there."""
        stage = self.stage
        self.download.setVisible(stage is not None and self.page is not None and self.page.number > 0)
        if stage is None:
            return
        self.retry.setVisible(stage is Stage.FAILED)
        self.download_bar.setVisible(stage in (Stage.DOWNLOADING, Stage.LOADING))
        if stage is Stage.DOWNLOADING:
            progress = self.preparation.progress
            self.download_bar.setRange(0, 1000 if progress.total else 0)
            self.download_bar.setValue(int(1000 * progress.fraction))
            if not progress.total:
                text = tr("Téléchargement de la voix de l'ordinateur…")
            else:
                text = tr("Téléchargement de la voix de l'ordinateur : {done} Mo sur {total}").format(
                    done=megabytes(progress.done), total=megabytes(progress.total)
                )
            if progress.stalled:
                text += " — " + tr("plus rien n'arrive, vérifiez la connexion à Internet.")
        elif stage is Stage.LOADING:
            self.download_bar.setRange(0, 0)
            text = tr("La voix est téléchargée, l'ordinateur la prépare…")
        elif stage is Stage.READY:
            text = "✔ " + tr("La voix de l'ordinateur est prête.")
            self.give_voice()
        else:
            text = tr("La voix n'a pas pu être préparée. {reason}").format(
                reason=explain(self.preparation.error)
            )
        self.download_text.setText(text)
        if self.page is not None:
            self.page.followed(stage)

    # --- the end -----------------------------------------------------------------------------

    def done(self, result: int) -> None:
        if not self._ended:
            self._ended = True
            self._follow.stop()
            self.narrator.close()
        super().done(result)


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

    def trouble(self, text: str) -> None:
        """The audio output refused the sound."""

    def followed(self, stage: Stage) -> None:
        """The voice's preparation, several times a second."""

    def retried(self) -> None: ...

    def first(self) -> None: ...

    def second(self) -> None: ...

    def back(self) -> None: ...

    def _text(self, text: str = "") -> QLabel:
        label = QLabel(text)
        label.setWordWrap(True)
        label.setTextFormat(Qt.TextFormat.PlainText)
        return label


class SoundPage(Page):
    """« Do you hear me? »: the language and the audio output."""

    key, number = "sound", 1

    def __init__(self, window: WizardWindow, *, no_sound: bool = False) -> None:
        super().__init__(window)
        self._no_sound = no_sound
        self._must_reopen = False
        self.help = QWidget()
        help_box = QVBoxLayout(self.help)
        help_box.setContentsMargins(0, 0, 0, 0)
        help_box.addWidget(
            self._text(
                tr(
                    "Vérifiez que le son n'est pas coupé et que le casque ou les haut-parleurs sont "
                    "branchés. Puis essayez une autre sortie : je parle aussitôt dedans."
                )
            )
        )
        self.outputs = QComboBox()
        self.outputs.setAccessibleName(tr("Sortie audio"))
        self.outputs.setMinimumContentsLength(24)
        self.outputs.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.outputs.activated.connect(self._output_chosen)
        row = QHBoxLayout()
        row.addWidget(self.outputs, 1)
        row.addWidget(_button(tr("Actualiser la liste"), self._refresh))
        help_box.addLayout(row)
        self.problem = self._text()
        self.problem.hide()
        help_box.addWidget(self.problem)
        without = QHBoxLayout()
        without.addWidget(_button(tr("Continuer sans la voix"), self._without_voice))
        without.addStretch()
        help_box.addLayout(without)
        self.box.addWidget(self.help)
        self.help.hide()

    def title(self) -> str:
        return tr("Bienvenue")

    def enter(self) -> None:
        self.wizard.set_buttons(tr("Oui, j'entends"), tr("Je n'entends rien"))
        self.wizard.tell(texts.HELLO, texts.GUIDE, texts.HEAR_ME)
        if self._no_sound:
            self._show_outputs()

    def told(self) -> None:
        self.wizard.prepare()  # not before: the language may be changed during the first words

    def first(self) -> None:
        self.wizard.save()
        if not self._must_reopen and self.wizard._session_to_reopen():
            self._must_reopen = True
            self.help.hide()
            self.wizard.set_buttons(tr("Continuer quand même"), tr("Fermer le guide"))
            self.wizard.tell(texts.SESSION)
            return
        self.wizard.go(VoicePage.key)

    def second(self) -> None:
        if self._must_reopen:
            self.wizard.close()
        else:
            self._show_outputs()

    def trouble(self, text: str) -> None:
        self._show_outputs()
        self.problem.setText(tr("Cette sortie a refusé le son : {error}").format(error=text))
        self.problem.show()

    def _show_outputs(self) -> None:
        self._fill()
        self.help.show()
        self.wizard.second.hide()

    def _fill(self) -> None:
        chosen = self.wizard.config.tts.output_device
        self.outputs.clear()
        self.outputs.addItem(tr("Sortie par défaut du système"), None)
        for name in self.wizard._outputs():
            self.outputs.addItem(name, name)
        self.outputs.setCurrentIndex(max(0, self.outputs.findData(chosen)))

    def _refresh(self) -> None:
        """Headphones just plugged in: PortAudio reads its list again only with nothing open."""
        from orapheo.audio import devices

        self.wizard.narrator.hush()
        if (speaker := self.wizard.narrator.speaker) is not None:
            speaker.close()
        devices.refresh()
        self._fill()
        self.wizard._use_voice()

    def _output_chosen(self, _index: int) -> None:
        self.problem.hide()
        self.wizard.set_output(self.outputs.currentData())
        self.wizard.tell(texts.HEAR_ME_NOW)

    def _without_voice(self) -> None:
        self.wizard.set_output(None)
        self.wizard.set_silent(True)
        self.wizard.save()
        self.wizard.go(EndPage.key)


class VoicePage(Page):
    """The computer's voice: prepared while recorded sentences present the assistant."""

    key, number = "voice", 2
    PRESENTATION = (
        texts.SHORT, texts.DICTATION, texts.ACTIONS, texts.CONTROL, texts.CHOICE, texts.RECORDED_SO_FAR,
        texts.GETTING_READY,
    )  # fmt: skip
    SENTENCE_MAX = 300

    def __init__(self, window: WizardWindow) -> None:
        super().__init__(window)
        self._part = ""  # presentation, waiting, live, failed
        self._heard = False  # the presentation is over (or skipped)
        self._speed = None  # measured on the guide's own lines: the user's may be very short
        self.try_box = QWidget()
        row = QHBoxLayout(self.try_box)
        row.setContentsMargins(0, 0, 0, 0)
        self.sentence = SentenceField()
        self.sentence.setMaxLength(self.SENTENCE_MAX)
        self.sentence.setAccessibleName(tr("Phrase à lire"))
        self.sentence.setPlaceholderText(tr("Par exemple : demain, il fera beau à Lyon."))
        self.sentence.returnPressed.connect(self._read)
        row.addWidget(self.sentence, 1)
        row.addWidget(_button(tr("Lire ma phrase"), self._read))
        self.box.addWidget(self.try_box)
        self.try_box.hide()
        self.speed = self._text()
        self.speed.hide()
        self.box.addWidget(self.speed)
        self.advice = QWidget()
        advice = QVBoxLayout(self.advice)
        advice.setContentsMargins(0, 0, 0, 0)
        self.advice_text = self._text()
        advice.addWidget(self.advice_text)
        row = QHBoxLayout()
        row.addWidget(_button(tr("Réécouter"), self._live))
        row.addWidget(_button(tr("Changer de sortie audio"), lambda: self.wizard.go("sound", no_sound=True)))
        row.addStretch()
        advice.addLayout(row)
        self.box.addWidget(self.advice)
        self.advice.hide()

    def title(self) -> str:
        return tr("La voix de votre ordinateur")

    def enter(self) -> None:
        self._part = "presentation"
        self.wizard.set_buttons(tr("Passer la présentation"), back=True)
        self.wizard.tell(*self.PRESENTATION)
        self.wizard.prepare()

    def told(self) -> None:
        if self._part == "presentation":
            self._heard = True
            self._go_on()
        elif self._part == "live" and self._speed is None and self.wizard.engine is not None:
            self._speed = self.wizard.engine.speed
            self._show_speed()

    def followed(self, stage: Stage) -> None:
        self.try_box.setEnabled(not self.wizard.narrator.silent)
        if self._heard and self._part == "waiting" and stage in (Stage.READY, Stage.FAILED):
            self._go_on()

    def _go_on(self) -> None:
        stage = self.wizard.stage
        if stage is Stage.READY:
            self._live()
        elif stage is Stage.FAILED:
            self._part = "failed"
            self.wizard.set_buttons(tr("Continuer par écrit"), back=True)
            self.wizard.tell(texts.FAILED)
        else:
            self._part = "waiting"
            self.wizard.set_buttons(tr("Un instant…"), back=True, enabled=False)
            self.wizard.tell(texts.WAITING)

    def retried(self) -> None:
        if self._part == "failed":
            self._go_on()

    def _live(self) -> None:
        self._part = "live"
        self.wizard.give_voice()  # now: a line said before it has it would be lost
        self.advice.hide()
        self.try_box.show()
        self.wizard.set_buttons(tr("Continuer"), tr("J'entends mal"), back=True)
        self.wizard.tell(texts.LIVE, texts.LIVE_WHY, texts.TRY)

    def _read(self) -> None:
        if text := self.sentence.text().strip():
            self.wizard.read(text)
            self.sentence.selectAll()  # the next one replaces it

    def _show_speed(self) -> None:
        speed = self._speed
        if speed is None:
            return
        factor = f"{speed.factor:.1f}"
        if self.wizard.config.language == "fr":
            factor = factor.replace(".", ",")
        if speed.fluent:
            text = "✔ " + tr("Votre ordinateur est assez rapide : {factor} fois la vitesse de la parole.")
        else:
            text = tr(
                "Votre ordinateur fabrique la voix à {factor} fois la vitesse de la parole : c'est trop "
                "lent, des coupures peuvent s'entendre."
            )
        self.speed.setText(text.format(factor=factor))
        self.speed.show()

    def first(self) -> None:
        if self._part == "presentation":
            self.wizard.narrator.hush()
            self._heard = True
            self._go_on()
        elif self._part == "failed":
            self.wizard.set_silent(True)
            self.wizard.go(EndPage.key)
        elif self._part == "live":
            self.wizard.go(EndPage.key)

    def second(self) -> None:
        speed = self._speed
        if speed is not None and not speed.fluent:
            text = tr(
                "La voix est coupée parce que cet ordinateur la fabrique trop lentement. Une voix en ligne "
                "pourra être choisie plus tard ; la voix de l'ordinateur reste possible."
            )
        else:
            text = tr(
                "Réécoutez-la, ou essayez une autre sortie audio. Si elle ne vous plaît pas, vous pourrez "
                "en choisir une autre plus tard."
            )
        self.advice_text.setText(text)
        self.advice.show()
        self.wizard.set_buttons(tr("Continuer"), back=True)

    def back(self) -> None:
        self.wizard.go(SoundPage.key)


class EndPage(Page):
    """For now, the end of what is written of the guide."""

    key = "end"

    def title(self) -> str:
        return tr("C'est tout pour l'instant")

    def enter(self) -> None:
        self.wizard.set_buttons(tr("Fermer"), back=True)
        self.wizard.tell(texts.THE_END)

    def first(self) -> None:
        self.wizard.close()

    def back(self) -> None:
        if self.wizard.stage is Stage.READY:
            self.wizard.go(VoicePage.key)
        else:
            self.wizard.go(SoundPage.key)


PAGES: dict[str, type[Page]] = {page.key: page for page in (SoundPage, VoicePage, EndPage)}


def run(config_path: Path | None = None) -> int:
    import signal

    from orapheo.instance import acquire_instance_lock

    app = QApplication(sys.argv)
    app.setApplicationName("Orapheo")
    app.setDesktopFileName("orapheo")
    config = load_config(config_path)
    if not os.environ.get(TRIAL_ENV) and not acquire_instance_lock():
        from PySide6.QtWidgets import QMessageBox

        message = tr("Orapheo est lancé : quittez-le d'abord (menu de l'icône), puis rouvrez le guide.")
        print(message, file=sys.stderr)
        QMessageBox.information(None, "Orapheo", message)
        return 1
    from orapheo.ui.theme import SystemTheme

    SystemTheme(app)
    window = WizardWindow(config, config_path)
    window.show()
    signal.signal(signal.SIGINT, lambda *_: window.close())
    signal.signal(signal.SIGTERM, lambda *_: window.close())
    return app.exec()
