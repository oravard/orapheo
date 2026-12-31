"""The guide of the first launch (starting_wizard_plan.md): a window that explains each step aloud.

What is said is shown as well, the line being said brighter: subtitles. The pages so far: the
sound (« Do you hear me? »), the computer's voice, downloaded while recorded sentences present
the assistant, then the microphone and the transcription (ui/wizard_hearing.py), whose model
follows the voice in the downloads, and the dictation (ui/wizard_dictation.py): Orapheo's own,
which goes on in the notification area once the guide is closed. Each page changes two buttons at
the bottom right; the rest of the window (repeat, cut the voice, language, download) is the same
everywhere.

It opens by itself at the very first launch, before Orapheo starts (``first_launch``, called by
ui/tray.py), later from the icon's menu (``again``: any page can be chosen), or with
``orapheo wizard`` (``run``).
"""

from __future__ import annotations

import copy
import logging
import os
import sys
from collections.abc import Callable
from enum import Enum
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from orapheo.config import LANGUAGE_VOICES, Config, load_config, save_config
from orapheo.openrouter_account import Connection, look_up
from orapheo.translations import N_, set_language, tr
from orapheo.tts import openrouter, openrouter_ready
from orapheo.tts.speaker import Speaker
from orapheo.ui.audio_test import VoiceTester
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
from orapheo.ui.wizard_voices import VoicesPage
from orapheo.wizard import state as wizard_state
from orapheo.wizard import texts
from orapheo.wizard.dictation import GuideService, open_text_editor
from orapheo.wizard.ear import Ear, Sentence
from orapheo.wizard.hearing import Choice, HearingPreparation
from orapheo.wizard.texts import VOICES as GUIDE_VOICES
from orapheo.wizard.voice import GuideEngine, Stage, VoicePreparation, VoiceSpeed

log = logging.getLogger(__name__)

STEPS = 10  # of the whole guide, once written
FOLLOW_MS = 200
FIRST_WORDS_MS = 600  # the window is seen first
LANGUAGES = [("fr", "Français"), ("en", "English")]  # each in its own language
TRIAL_ENV = "ORAPHEO_WIZARD_TRIAL"  # its own folders (scripts/try_wizard.py): beside a running Orapheo


PAGE_NAMES = [  # to choose a page, once the guide is known
    ("sound", N_("Son")),
    ("voice", N_("Voix de l'ordinateur")),
    ("voices", N_("Choix de la voix")),
    ("mic", N_("Micro")),
    ("transcription", N_("Transcription")),
    ("dictation", N_("Dictée")),
]


LANGUAGE_OWN = {*LANGUAGE_VOICES.values(), *GUIDE_VOICES.values()}  # given by the language, not chosen


def online_engine(config: Config):
    """The online voice of the configuration, alone."""
    from orapheo.tts import _online_engine

    return _online_engine(config)


def open_page(url: str) -> bool:
    return QDesktopServices.openUrl(QUrl(url))


class Leave(Enum):
    """The first launch's guide closed before its end: what then?"""

    STAY = "stay"
    START = "start"  # Orapheo without the guide
    QUIT = "quit"  # later


def ask_leave(parent: QWidget) -> Leave:
    box = QMessageBox(QMessageBox.Icon.Question, "Orapheo", tr("Le guide n'est pas terminé."), parent=parent)
    box.setInformativeText(
        tr(
            "Orapheo peut démarrer sans lui : vous le retrouverez dans le menu de son icône, « Guide de "
            "démarrage… ». Si vous quittez, il vous sera proposé au prochain lancement."
        )
    )
    stay = box.addButton(tr("Continuer le guide"), QMessageBox.ButtonRole.RejectRole)
    start = box.addButton(tr("Démarrer Orapheo"), QMessageBox.ButtonRole.AcceptRole)
    leave = box.addButton(tr("Quitter"), QMessageBox.ButtonRole.DestructiveRole)
    box.setDefaultButton(stay)
    box.setEscapeButton(stay)
    box.exec()
    return {start: Leave.START, leave: Leave.QUIT}.get(box.clickedButton(), Leave.STAY)


def ask_go_on() -> bool:
    """The guide was closed on the way at the last launch: go on with it?"""
    box = QMessageBox(QMessageBox.Icon.Question, "Orapheo", tr("Reprendre le guide de démarrage ?"))
    box.setInformativeText(
        tr(
            "Il reprendra là où vous l'aviez laissé. Sinon, vous le retrouverez dans le menu de l'icône "
            "d'Orapheo, « Guide de démarrage… »."
        )
    )
    go_on = box.addButton(tr("Reprendre le guide"), QMessageBox.ButtonRole.AcceptRole)
    start = box.addButton(tr("Démarrer Orapheo"), QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(go_on)
    box.setEscapeButton(start)
    box.exec()
    return box.clickedButton() is go_on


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
        online_factory: Callable = online_engine,
        connection_factory: Callable = Connection,
        account_lookup: Callable = look_up,
        voice_tester: Callable = VoiceTester,
        open_page: Callable[[str], object] = open_page,
        keyboard_commands: Callable[[], list[str]] | None = None,
        alone: Callable[[], bool] = lambda: True,
        open_editor: Callable[[], None] = open_text_editor,
        first_launch: bool = False,
        again: bool = False,
        ask_leave: Callable[[QWidget], Leave] = ask_leave,
    ) -> None:
        """``alone()``: no other Orapheo runs, which would type each dictation too.
        ``first_launch``: Orapheo starts after the guide; closed before its end, the user says
        whether it does (``leave``). ``again``: opened from the menu by someone who uses Orapheo:
        from the start, any page can be chosen, and a transcription online stays."""
        super().__init__()
        from orapheo.audio.devices import likely_microphones, output_names
        from orapheo.install import keyboard_commands as missing
        from orapheo.install import session_to_reopen as reopen

        self.config, self.config_path = config, config_path
        self.state = wizard_state.load()
        self.state.reopen = False
        self.first_launch, self.again = first_launch, again
        self.leave = Leave.START
        self._ask_leave = ask_leave
        self._own_stt = copy.deepcopy(config.stt) if again and config.stt.engine != "local" else None
        self._outputs = outputs or output_names
        self.session_to_reopen = session_to_reopen or reopen
        self.keyboard_commands = keyboard_commands or missing
        self.alone, self.open_editor = alone, open_editor
        self._new_engine = engine_factory
        self._new_preparation = preparation_factory
        self.microphones = microphones or likely_microphones
        self.new_connection, self.look_up_account = connection_factory, account_lookup
        self.new_voice_tester, self.open_page = voice_tester, open_page
        self.new_ear = ear_factory
        self.new_sentence = sentence_factory
        self._new_hearing = hearing_factory
        self.hearing: HearingPreparation | None = None
        self.engine: GuideEngine | None = None
        self._engine_voice = ""  # the online voice it speaks with; "": the computer's
        self._new_online = online_factory
        self.preparation: VoicePreparation | None = None
        self.page: Page | None = None
        self._ended = False
        self._own_words = False  # what is read was typed by the user
        self.voice_speed: VoiceSpeed | None = None  # the computer's, once measured (page 2)
        self.voiceless = False  # written only because the computer's voice could not be prepared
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
        first = self.state.page if self.state.page in PAGES and not again else SoundPage.key
        QTimer.singleShot(FIRST_WORDS_MS, lambda: self.go(first) if self.page is None else None)

    # --- the window around the pages ---------------------------------------------------------

    def _build(self) -> None:
        self.step = QLabel()
        self.step.setEnabled(False)
        self.pages = QComboBox()
        for key, _name in PAGE_NAMES:
            self.pages.addItem("", key)
        self.pages.activated.connect(lambda _index: self.go(self.pages.currentData()))
        self.language = QComboBox()
        for code, name in LANGUAGES:
            self.language.addItem(name, code)
        self.language.setCurrentIndex(max(0, self.language.findData(self.config.language)))
        self.language.currentIndexChanged.connect(self._language_chosen)
        top = QHBoxLayout()
        top.addWidget(self.step)
        top.addWidget(self.pages)
        (self.step if self.again else self.pages).hide()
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
        self.pages.setAccessibleName(tr("Étape"))
        for index, (_key, name) in enumerate(PAGE_NAMES):
            self.pages.setItemText(index, tr(name))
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
        self.pages.setCurrentIndex(self.pages.findData(key))
        if not self.again:
            self.state.page = "" if key == EndPage.key else key
            wizard_state.save(self.state)
        if self.page.number > SoundPage.number and not self.narrator.silent:
            self.prepare()  # already under way, unless the guide starts again on this page
        if self._online_voice() != self._engine_voice:
            self._use_voice()
        self._followed()
        self.page.enter()

    # --- the voice -----------------------------------------------------------------------------

    def _speaker(self, engine: GuideEngine, output: str | None) -> Speaker:
        from orapheo.tts import wake_signal

        return Speaker(engine, output_device=output, wake_signal=wake_signal(self.config))

    def _use_voice(self) -> None:
        """The guide's voice in the configuration's language, on its output."""
        language, online = self.config.language, self._online_voice()
        if self.engine is None or self.engine.language != language or self._engine_voice != online:
            self.engine = self._new_engine(language)
            self._engine_voice = online
            if online:
                self.engine.speak_online(self._new_online(self.config))
            self.give_voice()
        self.narrator.use(self.engine, self.config.tts.output_device)

    def _online_voice(self) -> str:
        """The online voice chosen, when the guide must speak with it: the computer has none, or
        a slow one. Otherwise the guide keeps the computer's: each sentence read online is one of
        the few free requests of the day (50 without credit), which the commands need."""
        voice = self.config.tts.voice
        if (
            self.page is None
            or 0 < self.page.number <= VoicesPage.number
            or not openrouter.is_openrouter_voice(voice)
        ):
            return ""
        slow = self.voice_speed is not None and not self.voice_speed.fluent
        return voice if (slow or self.stage is Stage.FAILED) and openrouter_ready(self.config) else ""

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
        wanted = copy.copy(self.config)
        if self._own_stt is not None:  # the guide's, on this computer, is for its exercises
            wanted.stt = self._own_stt
        if self._settings(saved) == self._settings(wanted):
            return
        if saved.language != self.config.language:  # its voices, unless others were chosen
            own, tts = _with_language_voice(Config(language=self.config.language)).tts, self.config.tts
            if tts.voice in LANGUAGE_OWN:
                tts.voice = own.voice
            if tts.fallback_voice in LANGUAGE_OWN:
                tts.fallback_voice = own.fallback_voice
        save_config(wanted, self.config_path)

    @staticmethod
    def _settings(config: Config) -> tuple:
        return (
            config.language,
            config.tts.output_device,
            config.tts.voice,
            config.tts.fallback_voice,
            config.llm.api_key_file,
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
            chosen = self.again or self.page.number > WritePage.number
            if chosen and stt.engine == "local":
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

    @property
    def completed(self) -> bool:
        """The user dictated, or reached the last page."""
        return self.dictation.worked or isinstance(self.page, EndPage)

    def close_to_reopen(self, page: str) -> None:
        """Closed for the session to be opened again: the next start goes on at ``page``."""
        self.leave = Leave.QUIT
        self.state.page, self.state.reopen = page, True
        wizard_state.save(self.state)
        self.close()

    def reject(self) -> None:
        """Escape, the window's cross, or a page's button."""
        if self.first_launch and not (self.completed or self.interrupted or self.state.reopen):
            answer = self._ask_leave(self)
            if answer is Leave.STAY:
                return
            self.leave = answer
        super().reject()

    def done(self, result: int) -> None:
        if not self._ended:
            self._ended = True
            self._follow.stop()
            if self.interrupted:
                self.leave = Leave.QUIT
            elif self.leave is Leave.START and (self.completed or self.first_launch):
                self.state.page, self.state.finished = "", True
                wizard_state.save(self.state)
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
            self.wizard.close_to_reopen(VoicePage.key)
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
            self._speed = self.wizard.voice_speed = self.wizard.engine.speed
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
            self.wizard.voiceless = not self.wizard.narrator.silent
            self.wizard.set_silent(True)
            self.wizard.go(VoicesPage.key)
        elif self._part == "live":
            self.wizard.go(VoicesPage.key)

    def second(self) -> None:
        speed = self._speed
        if speed is not None and not speed.fluent:
            text = tr(
                "La voix est coupée parce que cet ordinateur la fabrique trop lentement. Une voix en ligne "
                "peut être choisie à l'étape suivante ; la voix de l'ordinateur reste possible."
            )
        else:
            text = tr(
                "Réécoutez-la, ou essayez une autre sortie audio. Si elle ne vous plaît pas, vous pourrez "
                "en choisir une autre à l'étape suivante."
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
    page.key: page for page in (SoundPage, VoicePage, VoicesPage, MicPage, WritePage, DictatePage, EndPage)
}


def engine_for_orapheo(window: WizardWindow, config_path: Path | None = None):
    """The transcription loaded by the guide, now closed, for Orapheo to go on with; None when
    there is none, or it is not the one of the settings."""
    from orapheo.dictation.service import engine_reusable

    engine, window.engine_left = window.engine_left, None
    if engine is None:
        return None
    used = window.config
    if used.stt.compute_type != "auto" or not engine_reusable(used, load_config(config_path)):
        engine.close()
        return None
    return engine


class _StartedAgain(QObject):
    asked = Signal(str)  # the desktop's activation token, from the channel's thread


def _show(app: QApplication, window: WizardWindow) -> None:
    """The guide, until it is closed. Orapheo started again meanwhile brings it forward."""
    import signal

    from orapheo.instance import listen_to_show

    app.setQuitOnLastWindowClosed(False)

    def stop(*_) -> None:
        window.interrupted = True
        window.close()

    def forward(token: str) -> None:
        if token and sys.platform == "linux":
            os.putenv("XDG_ACTIVATION_TOKEN", token)  # read by Qt, then removed (ui/tray.py)
        window.raise_()
        window.activateWindow()

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    again = _StartedAgain()
    again.asked.connect(forward)
    channel = None
    try:
        channel = listen_to_show(again.asked.emit)
    except OSError:
        log.exception("Starting Orapheo again will not bring the guide forward")
    window.finished.connect(app.quit)
    window.show()
    app.exec()
    if channel is not None:
        channel.stop()


def first_launch(app: QApplication, config_path: Path | None = None) -> tuple[bool, object]:
    """The guide before Orapheo starts, when it has never been used here: (start it now, the
    transcription already loaded or None). The instance's lock is held already."""
    opening = wizard_state.opening()
    if opening is wizard_state.Opening.NO:
        return True, None
    config = load_config(config_path)  # its language, for the question
    if opening is wizard_state.Opening.ASK:
        app.setQuitOnLastWindowClosed(False)
        if not ask_go_on():
            state = wizard_state.load()
            state.finished = True
            wizard_state.save(state)
            return True, None
    window = WizardWindow(config, config_path, first_launch=True)
    _show(app, window)
    engine = engine_for_orapheo(window, config_path)
    start = window.leave is Leave.START
    window.deleteLater()  # the voice's memory: Orapheo loads its own
    if not start and engine is not None:
        engine.close()
        engine = None
    return start, engine


def run(config_path: Path | None = None) -> int:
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

    if problem := startup_problem():  # before anything loads onnxruntime
        print(problem, file=sys.stderr)
        QMessageBox.critical(None, "Orapheo", problem)
        return 1
    if not held and not os.environ.get(TRIAL_ENV):  # a trial needs it only for the dictation
        message = tr("Orapheo est lancé : ouvrez le guide depuis le menu de son icône.")
        print(message, file=sys.stderr)
        QMessageBox.information(None, "Orapheo", message)
        return 1
    from orapheo.ui.theme import SystemTheme

    SystemTheme(app)
    window = WizardWindow(config, config_path, alone=alone)
    _show(app, window)
    engine = engine_for_orapheo(window, config_path)
    worked = window.dictation.worked and not window.interrupted
    window.deleteLater()
    window = None  # the voice's memory: Orapheo loads its own
    if not worked:
        return 0
    from orapheo.ui.tray import serve

    return serve(app, config_path, engine)
