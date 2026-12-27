"""The guide of the first launch (starting_wizard_plan.md): a window that explains each step aloud.

What is said is shown as well, the line being said brighter: subtitles. The pages so far: the
sound (« Do you hear me? »), the computer's voice, downloaded while recorded sentences present
the assistant, then the microphone and the transcription (ui/wizard_hearing.py), whose model
follows the voice in the downloads, and the dictation (ui/wizard_dictation.py): Orapheo's own,
which goes on in the notification area once the guide is closed (``run``). Each page changes two
buttons at the bottom right; the rest of the window (repeat, cut the voice, language, download)
is the same everywhere.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from orapheo.config import Config, load_config, save_config
from orapheo.translations import set_language, tr
from orapheo.tts.speaker import Speaker
from orapheo.ui.wizard_dictation import DictatePage, Dictation
from orapheo.ui.wizard_hearing import MicPage, WritePage
from orapheo.ui.wizard_parts import (
    Narrator,
    Page,
    SentenceField,
    Subtitles,
    Waves,
    button,
    explain,
    megabytes,
)
from orapheo.wizard import state as wizard_state
from orapheo.wizard import texts
from orapheo.wizard.dictation import GuideService, open_text_editor
from orapheo.wizard.ear import Ear, Sentence
from orapheo.wizard.hearing import Choice, HearingPreparation
from orapheo.wizard.voice import GuideEngine, Stage, VoicePreparation

log = logging.getLogger(__name__)

STEPS = 10  # of the whole guide, once written
FOLLOW_MS = 200
FIRST_WORDS_MS = 600  # the window is seen first
LANGUAGES = [("fr", "Français"), ("en", "English")]  # each in its own language
TRIAL_ENV = "ORAPHEO_WIZARD_TRIAL"  # its own folders (scripts/try_wizard.py): beside a running Orapheo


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
        microphones: Callable[[], list[str]] | None = None,
        ear_factory: Callable[[str | None], Ear] = Ear,
        sentence_factory: Callable[[], Sentence] = Sentence,
        hearing_factory: Callable[[Callable[[], bool]], HearingPreparation] = HearingPreparation,
        service_factory: Callable = GuideService,
        keyboard_commands: Callable[[], list[str]] | None = None,
        alone: Callable[[], bool] = lambda: True,
        open_editor: Callable[[], None] = open_text_editor,
    ) -> None:
        """``alone()``: no other Orapheo runs, which would type each dictation too."""
        super().__init__()
        from orapheo.audio.devices import likely_microphones, output_names
        from orapheo.install import keyboard_commands as missing
        from orapheo.install import session_to_reopen as reopen

        self.config, self.config_path = config, config_path
        self.state = wizard_state.load()
        self._outputs = outputs or output_names
        self.session_to_reopen = session_to_reopen or reopen
        self.keyboard_commands = keyboard_commands or missing
        self.alone, self.open_editor = alone, open_editor
        self._new_engine = engine_factory
        self._new_preparation = preparation_factory
        self.microphones = microphones or likely_microphones
        self.new_ear = ear_factory
        self.new_sentence = sentence_factory
        self._new_hearing = hearing_factory
        self.hearing: HearingPreparation | None = None
        self.engine: GuideEngine | None = None
        self.preparation: VoicePreparation | None = None
        self.page: Page | None = None
        self._ended = False
        self._own_words = False  # what is read was typed by the user
        self.interrupted = False  # closed by a signal: nothing is started after it
        self.engine_left = None  # the transcription, for Orapheo to go on with

        self.narrator = Narrator(speaker_factory or self._speaker, self.state.silent, self._soon_said)
        self.narrator.line.connect(self._on_line)
        self.narrator.finished.connect(lambda: self.page.told() if self.page else None)
        self.narrator.trouble.connect(lambda text: self.page.trouble(text) if self.page else None)

        self.dictation = Dictation(self.narrator, service_factory)
        self.dictation.status.connect(lambda status: self.page.dictated(status) if self.page else None)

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
        self.retry = button("", self._retry)
        line = QHBoxLayout()
        line.addWidget(self.download_text, 1)
        line.addWidget(self.retry)
        self.download = QWidget()
        strip = QVBoxLayout(self.download)
        strip.setContentsMargins(0, 0, 0, 0)
        strip.addLayout(line)
        strip.addWidget(self.download_bar)
        self.download.hide()

        self.repeat = button("", self.narrator.repeat)
        self.cut = button("", lambda: self.set_silent(not self.narrator.silent))
        self.back = button("", lambda: self.page.back() if self.page else None)
        self.second = button("", lambda: self.page.second() if self.page else None)
        self.first = button("", lambda: self.page.first() if self.page else None)
        self.first.setAutoDefault(True)
        self.first.setDefault(True)
        buttons = QHBoxLayout()
        buttons.addWidget(self.repeat)
        buttons.addWidget(self.cut)
        buttons.addStretch()
        for choice in (self.back, self.second, self.first):
            buttons.addWidget(choice)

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
            self.page.leave()
            self._place.removeWidget(self.page)
            self.page.hide()
            self.page.deleteLater()
        if 0 < PAGES[key].number < DictatePage.number:
            self.dictation.stop()  # these pages use the microphone and the transcription themselves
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
        if self.page.number > SoundPage.number and not self.narrator.silent:
            self.prepare()  # already under way, unless the guide starts again on this page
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
        if index >= 0 and self.page is not None:
            self.page.interrupted()

    def _soon_said(self, line: str) -> bool:
        """The voice is on its way: the line waits for it rather than being lost."""
        return (
            self.stage in (Stage.DOWNLOADING, Stage.LOADING)
            and self.engine is not None
            and not self.engine.can_say(line)
        )

    def set_silent(self, silent: bool) -> None:
        self.narrator.set_silent(silent)
        self.state.silent = silent
        wizard_state.save(self.state)
        self._show_cut()
        if not silent and self.page is not None and self.page.number > SoundPage.number:
            self.prepare()  # not done while the guide was only written
        if not silent and self.narrator.lines:
            self.narrator.repeat()

    def set_output(self, name: str | None) -> None:
        self.config.tts.output_device = name
        self._use_voice()

    def refresh_devices(self) -> None:
        """Something just plugged in: PortAudio reads its list again only with nothing open."""
        from orapheo.audio import devices

        self.narrator.hush()
        if (speaker := self.narrator.speaker) is not None:
            speaker.close()
        devices.refresh()
        self._use_voice()

    def _language_chosen(self, _index: int) -> None:
        self.config.language = self.language.currentData()
        set_language(self.config.language)
        self._texts()
        self._use_voice()
        self.go(SoundPage.key)  # the voice is another one: heard again from the start

    def save(self) -> None:
        """What the guide sets, in the configuration file (only when it changes it)."""
        from orapheo.config import _with_language_voice

        saved = load_config(self.config_path)
        set_language(self.config.language)  # load_config took the file's
        if self._settings(saved) == self._settings(self.config):
            return
        default = _with_language_voice(Config(language=saved.language)).tts.voice
        if saved.language != self.config.language and self.config.tts.voice == default:
            own = _with_language_voice(Config(language=self.config.language)).tts
            self.config.tts.voice, self.config.tts.fallback_voice = own.voice, own.fallback_voice
        save_config(self.config, self.config_path)

    @staticmethod
    def _settings(config: Config) -> tuple:
        return (
            config.language,
            config.tts.output_device,
            config.audio.input_device,
            config.stt.engine,
            config.stt.model,
            config.stt.device,
            config.hotkey.dictation_key,
            config.dictation.punctuation,
        )

    # --- the downloads: the voice, then the transcription ----------------------------------------

    def prepare(self) -> None:
        """Download the computer's voice for this language, unless it is under way."""
        if self.preparation is None or self.preparation.language != self.config.language:
            self.preparation = self._new_preparation(self.config.language)
            self.preparation.start()
            self._followed()

    def _retry(self) -> None:
        if (shown := self._shown) is not None:
            shown.start()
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

    def _prepare_hearing(self) -> None:
        """The transcription, once the voice is there, or without it."""
        if self.hearing is not None or self.page is None or self.page.number < VoicePage.number:
            return
        if self.stage in (Stage.READY, Stage.FAILED) or self.narrator.silent:
            self.hearing = self._new_hearing(lambda: not self.narrator.speaking)
            stt = self.config.stt
            if self.page.number > WritePage.number and stt.engine == "local":
                self.hearing.choice = Choice(stt.model, stt.device)  # started again: chosen already
            self.hearing.start()

    def start_dictation(self) -> None:
        """Orapheo's dictation, with the transcription loaded by the guide."""
        engine, choice, stt = self.hearing.engine, self.hearing.choice, self.config.stt
        stt.engine, stt.model, stt.device = "local", choice.model, choice.device
        engine.language = self.config.language
        self.dictation.start(self.config, engine)

    @property
    def _shown(self) -> VoicePreparation | HearingPreparation | None:
        """The preparation told at the bottom: the voice's until it is there, then the other's."""
        voice = self.preparation
        if self.hearing is None or voice is None:
            return self.hearing or voice
        failed_before = voice.stage is Stage.FAILED and self.page.number > VoicePage.number
        if voice.stage is Stage.READY or failed_before or self.narrator.silent:
            return self.hearing
        return voice

    def _followed(self) -> None:
        """Show the downloads, and give the voice to the guide once it is there."""
        self.give_voice()
        self._prepare_hearing()
        shown = self._shown
        stage = shown.stage if shown is not None else None
        told = self.page is not None and self.page.number > WritePage.number and stage is Stage.READY
        self.download.setVisible(
            shown is not None and self.page is not None and self.page.number > 0 and not told
        )
        if shown is None:
            return
        self.retry.setVisible(stage is Stage.FAILED)
        self.download_bar.setVisible(stage in (Stage.DOWNLOADING, Stage.LOADING))
        if stage is Stage.DOWNLOADING:
            total = shown.progress.total
            self.download_bar.setRange(0, 1000 if total else 0)
            self.download_bar.setValue(int(1000 * shown.progress.fraction))
        elif stage is Stage.LOADING:
            self.download_bar.setRange(0, 0)
        self.download_text.setText(self._stage_text(shown))
        if self.page is not None:
            self.page.followed()

    def _stage_text(self, shown: VoicePreparation | HearingPreparation) -> str:
        voice, stage = shown is self.preparation, shown.stage
        if stage is Stage.READY:
            text = tr("La voix de l'ordinateur est prête.") if voice else tr("La transcription est prête.")
            return "✔ " + text
        if stage is Stage.LOADING:
            if voice:
                return tr("La voix est téléchargée, l'ordinateur la prépare…")
            return tr("La transcription est téléchargée, l'ordinateur la prépare…")
        if stage is Stage.FAILED:
            if voice:
                text = tr("La voix n'a pas pu être préparée. {reason}")
            else:
                text = tr("La transcription n'a pas pu être préparée. {reason}")
            return text.format(reason=explain(shown.error))
        progress = shown.progress
        if not progress.total:
            if voice:
                return tr("Téléchargement de la voix de l'ordinateur…")
            return tr("Téléchargement de la transcription…")
        if voice:
            text = tr("Téléchargement de la voix de l'ordinateur : {done} Mo sur {total}")
        else:
            text = tr("Téléchargement de la transcription : {done} Mo sur {total}")
        text = text.format(done=megabytes(progress.done), total=megabytes(progress.total))
        if progress.stalled:
            return text + " — " + tr("plus rien n'arrive, vérifiez la connexion à Internet.")
        if progress.left_s is not None and progress.left_s >= 60:
            text += " " + tr("(encore {minutes} min environ)").format(minutes=round(progress.left_s / 60))
        return text

    # --- the end -----------------------------------------------------------------------------

    def done(self, result: int) -> None:
        if not self._ended:
            self._ended = True
            self._follow.stop()
            if self.page is not None:
                self.page.leave()
            self.narrator.close()
            self.dictation.stop()
            if self.dictation.worked and not self.interrupted:
                self.engine_left = self.hearing.give_up()
            if self.hearing is not None:
                self.hearing.close()
        super().done(result)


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
        row.addWidget(button(tr("Actualiser la liste"), self._refresh))
        help_box.addLayout(row)
        self.problem = self._text()
        self.problem.hide()
        help_box.addWidget(self.problem)
        without = QHBoxLayout()
        without.addWidget(button(tr("Continuer sans la voix"), self._without_voice))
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
        if not self._must_reopen and self.wizard.session_to_reopen():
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
        self.wizard.refresh_devices()
        self._fill()

    def _output_chosen(self, _index: int) -> None:
        self.problem.hide()
        self.wizard.set_output(self.outputs.currentData())
        self.wizard.tell(texts.HEAR_ME_NOW)

    def _without_voice(self) -> None:
        self.wizard.set_output(None)
        self.wizard.set_silent(True)
        self.wizard.save()
        self.wizard.go(MicPage.key)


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
        row.addWidget(button(tr("Lire ma phrase"), self._read))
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
        row.addWidget(button(tr("Réécouter"), self._live))
        row.addWidget(button(tr("Changer de sortie audio"), lambda: self.wizard.go("sound", no_sound=True)))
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

    def followed(self) -> None:
        self.try_box.setEnabled(not self.wizard.narrator.silent)
        if self._heard and self._part == "waiting" and self.wizard.stage in (Stage.READY, Stage.FAILED):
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
            self.wizard.go(MicPage.key)
        elif self._part == "live":
            self.wizard.go(MicPage.key)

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
        return tr("L'essentiel est prêt") if self._worked else tr("C'est tout pour l'instant")

    def enter(self) -> None:
        self.wizard.set_buttons(tr("Terminer") if self._worked else tr("Fermer"), back=True)
        if self._worked:
            self.wizard.tell(texts.READY, texts.READY_STAYS, texts.READY_MORE)
        else:
            self.wizard.tell(texts.THE_END)

    @property
    def _worked(self) -> bool:
        return self.wizard.dictation.worked

    def first(self) -> None:
        self.wizard.close()

    def back(self) -> None:
        self.wizard.go(DictatePage.key)


PAGES: dict[str, type[Page]] = {
    page.key: page for page in (SoundPage, VoicePage, MicPage, WritePage, DictatePage, EndPage)
}


def run(config_path: Path | None = None) -> int:
    import signal

    from orapheo.dictation.service import engine_reusable
    from orapheo.install import startup_problem
    from orapheo.instance import acquire_instance_lock

    app = QApplication(sys.argv)
    app.setApplicationName("Orapheo")
    app.setDesktopFileName("orapheo")
    config = load_config(config_path)
    held = acquire_instance_lock()

    def alone() -> bool:
        nonlocal held
        held = held or acquire_instance_lock()
        return held

    from PySide6.QtWidgets import QMessageBox

    if problem := startup_problem():  # before anything loads onnxruntime
        print(problem, file=sys.stderr)
        QMessageBox.critical(None, "Orapheo", problem)
        return 1
    if not held and not os.environ.get(TRIAL_ENV):  # a trial needs it only for the dictation
        message = tr("Orapheo est lancé : quittez-le d'abord (menu de l'icône), puis rouvrez le guide.")
        print(message, file=sys.stderr)
        QMessageBox.information(None, "Orapheo", message)
        return 1
    from orapheo.ui.theme import SystemTheme

    SystemTheme(app)
    window = WizardWindow(config, config_path, alone=alone)

    def stop(*_) -> None:
        window.interrupted = True
        window.close()

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    window.show()
    code = app.exec()
    engine, used = window.engine_left, window.config
    window.deleteLater()
    window = None  # the voice's memory: Orapheo loads its own
    if engine is None:
        return code
    from orapheo.ui.tray import serve

    if not engine_reusable(used, load_config(config_path)):
        engine.close()
        engine = None
    return serve(app, config_path, engine)
