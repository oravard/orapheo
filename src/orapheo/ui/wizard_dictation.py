"""The guide's page of the dictation, the first real use: Orapheo's own service is started, with the
transcription the guide has loaded, and the user dictates in the page, then anywhere."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QPainter, QPalette
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QPlainTextEdit, QVBoxLayout, QWidget

from orapheo.config import HOTKEYS, key_label
from orapheo.dictation.pipeline import Stage as Doing
from orapheo.dictation.pipeline import Status
from orapheo.translations import tr
from orapheo.ui.wizard_parts import Narrator, Page, button
from orapheo.wizard import texts
from orapheo.wizard.dictation import GuideService, dictation_only
from orapheo.wizard.voice import Stage

if TYPE_CHECKING:
    from orapheo.ui.wizard import WizardWindow

log = logging.getLogger(__name__)

KEY_WAITED_MS = 20_000  # nothing pressed since the guide has finished: perhaps another key
ARRIVED_MS = 500  # the text typed reaches the field


class _GuideVoice:
    """The guide, as the voice the service must interrupt when the user holds the key."""

    def __init__(self, narrator: Narrator) -> None:
        self._narrator = narrator

    @property
    def busy(self) -> bool:
        return self._narrator.speaking

    def stop(self) -> bool:
        return self._narrator.cut()

    def say(self, *_args, **_options) -> bool:
        return False

    def close(self) -> None: ...


class Dictation(QObject):
    """The service, loaded in the background; it lasts from page to page."""

    changed = Signal()
    status = Signal(object)  # Status, from the service's threads
    _loaded = Signal(object, object)  # (service, exception or None)

    def __init__(self, narrator: Narrator, factory: Callable = GuideService) -> None:
        super().__init__()
        self._voice, self._factory = _GuideVoice(narrator), factory
        self._service = None  # wanted: loading or running
        self.running = False
        self.error: Exception | None = None
        self.worked = False  # a sentence was typed: Orapheo goes on after the guide
        self._loaded.connect(self._on_loaded)

    def start(self, config, engine) -> None:
        """Start, or start again with other settings (another key)."""
        self.stop()
        self.error = None
        service = self._factory(dictation_only(config), self.status.emit, engine=engine)
        self._service = service
        threading.Thread(target=self._load, args=(service,), name="guide-dictation", daemon=True).start()

    def _load(self, service) -> None:
        error = None
        try:
            service.load()
        except Exception as exc:
            log.warning("The dictation could not be started", exc_info=True)
            error = exc
        if service is self._service:
            self._loaded.emit(service, error)
        else:  # stopped meanwhile: its microphone is closed
            service.stop(keep_engine=True)

    def _on_loaded(self, service, error: Exception | None) -> None:
        if service is not self._service:
            service.stop(keep_engine=True)
            return
        if error is None:
            service.speaker = self._voice
            try:
                service.start()
            except Exception as exc:
                log.warning("The dictation could not be started", exc_info=True)
                error = exc
        if error is not None:
            self.stop()
            self.error = error
        else:
            self.running = True
        self.changed.emit()

    def stop(self) -> None:
        """The transcription stays: it is the guide's. A service still loading is stopped once
        loaded."""
        service, self._service = self._service, None
        running, self.running = self.running, False
        if running:
            service.stop(keep_engine=True)


class KeyboardView(QWidget):
    """A keyboard, the dictation's key in colour, filled while it is held."""

    UNIT, HEIGHT_UNITS, WIDTH_UNITS = 24, 6.4, 18.3
    # what is written on the key, where it stands (x, y, width), in units of a letter's key
    KEYS = {  # noqa: RUF012
        "KEY_RIGHTCTRL": ("Ctrl", 13.75, 5.4, 1.25),
        "KEY_RIGHTSHIFT": ("⇧", 12.25, 4.4, 2.75),
        "KEY_RIGHTALT": ("AltGr", 10.0, 5.4, 1.25),
        "KEY_RIGHTMETA": ("❖", 11.25, 5.4, 1.25),
        "KEY_COMPOSE": ("☰", 12.5, 5.4, 1.25),
        "KEY_CAPSLOCK": ("⇪", 0.0, 3.4, 1.75),
        "KEY_SCROLLLOCK": ("⤓", 16.3, 0.0, 1.0),
        "KEY_PAUSE": ("Pause", 17.3, 0.0, 1.0),
        "KEY_INSERT": ("Ins", 15.3, 1.4, 1.0),
    }

    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(QSize(int(self.UNIT * self.WIDTH_UNITS), int(self.UNIT * self.HEIGHT_UNITS)))
        self.key, self.held = "", False

    def show_key(self, key: str) -> None:
        self.key = key
        self.setVisible(key in self.KEYS)
        self.setAccessibleName(tr("Clavier : {key} en couleur").format(key=key_label(key)))
        self.update()

    def set_held(self, held: bool) -> None:
        self.held = held
        self.update()

    @classmethod
    def _others(cls):
        """The other keys: (x, y, width)."""
        yield from ((x, 0.0, 1.0) for x in (0, 2, 3, 4, 5, 6.5, 7.5, 8.5, 9.5, 11, 12, 13, 14))
        rows = (
            (1.4, (*[1.0] * 13, 2.0)),
            (2.4, (1.5, *[1.0] * 12, 1.5)),
            (3.4, (1.75, *[1.0] * 11, 2.25)),
            (4.4, (1.25, *[1.0] * 11, 2.75)),
            (5.4, (1.25, 1.25, 1.25, 6.25, 1.25, 1.25, 1.25, 1.25)),
        )
        for y, widths in rows:
            x = 0.0
            for width in widths:
                yield x, y, width
                x += width
        yield from ((x, y, 1.0) for y in (0.0, 1.4, 2.4) for x in (15.3, 16.3, 17.3))
        yield from ((15.3, 5.4, 1.0), (16.3, 5.4, 1.0), (17.3, 5.4, 1.0), (16.3, 4.4, 1.0))

    def _place(self, x: float, y: float, width: float) -> QRectF:
        unit = self.UNIT
        return QRectF(x * unit + 1, y * unit + 1, width * unit - 2, unit - 2)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        colors = self.palette()
        name, *place = self.KEYS.get(self.key, ("", -9.0, 0.0, 1.0))
        painter.setPen(colors.color(QPalette.ColorRole.Mid))
        painter.setBrush(colors.color(QPalette.ColorRole.Base))
        for key in self._others():
            if abs(key[0] - place[0]) > 0.01 or key[1] != place[1]:
                painter.drawRoundedRect(self._place(*key), 3, 3)
        if not name:
            return
        highlight = colors.color(QPalette.ColorRole.Highlight)
        area = self._place(*place)
        painter.setPen(highlight)
        soft = colors.color(QPalette.ColorRole.Highlight)
        soft.setAlphaF(1.0 if self.held else 0.3)
        painter.setBrush(soft)
        painter.drawRoundedRect(area, 3, 3)
        font = painter.font()
        font.setBold(True)
        font.setPixelSize(10)
        painter.setFont(font)
        role = QPalette.ColorRole.HighlightedText if self.held else QPalette.ColorRole.WindowText
        painter.setPen(colors.color(role))
        painter.drawText(area, Qt.AlignmentFlag.AlignCenter, name)


class _Signals(QObject):
    editor = Signal(object)  # None, or why it could not be opened


class DictatePage(Page):
    """« Hold the key, speak, release »."""

    key, number = "dictation", 6

    def __init__(self, window: WizardWindow) -> None:
        super().__init__(window)
        # access, reopen, punctuation, waiting, failed, busy, starting, broken, key, done
        self._part = ""
        self._seen = False  # the key was pressed
        self._taps = 0
        self._choosing = False  # another key: the list is shown
        self._before = ""  # the field's text when the user started to speak
        self._here = False  # the guide's window was in front then
        self._signals = _Signals()
        self._signals.editor.connect(self._editor_opened)
        window.dictation.changed.connect(self._started)
        self._unseen = QTimer(self)
        self._unseen.setSingleShot(True)
        self._unseen.setInterval(KEY_WAITED_MS)
        self._unseen.timeout.connect(self._not_seen)

        self.commands = QWidget()
        box = QVBoxLayout(self.commands)
        box.setContentsMargins(0, 0, 0, 0)
        self.command_text = QPlainTextEdit()
        self.command_text.setReadOnly(True)
        self.command_text.setMaximumHeight(110)
        self.command_text.setAccessibleName(tr("Commandes à lancer"))
        box.addWidget(self.command_text)
        row = QHBoxLayout()
        self.copy = button(tr("Copier"), self._copy)
        row.addWidget(self.copy)
        row.addStretch()
        box.addLayout(row)
        self.box.addWidget(self.commands)

        self.examples = self._text(
            tr(
                "Automatique : vous dites « bonjour Marie, comment vas-tu », et j'écris les signes d'après "
                "votre intonation."
            )
            + "\n\n"
            + tr("Dictée : vous dites « bonjour Marie virgule comment vas-tu point d'interrogation ».")
        )
        self.box.addWidget(self.examples)

        self.exercise = QWidget()
        box = QVBoxLayout(self.exercise)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(10)
        self.keyboard = KeyboardView()
        box.addWidget(self.keyboard, 0, Qt.AlignmentFlag.AlignHCenter)
        self.field = QPlainTextEdit()
        self.field.setPlaceholderText(tr("Votre phrase s'écrira ici."))
        self.field.setAccessibleName(tr("Texte dicté"))
        self.field.setFixedHeight(self.field.fontMetrics().lineSpacing() * 3 + 16)
        box.addWidget(self.field)
        self.status = self._text()
        box.addWidget(self.status)
        row = QHBoxLayout()
        self.editor = button(tr("Ouvrir l'éditeur de texte"), self._open_editor)
        row.addWidget(self.editor)
        self.other_key = button(tr("Choisir une autre touche"), self._show_keys)
        row.addWidget(self.other_key)
        self.key_label = QLabel(tr("Touche :"))
        row.addWidget(self.key_label)
        self.keys = QComboBox()
        self.keys.setAccessibleName(tr("Touche de dictée"))
        self._fill_keys()
        self.keys.activated.connect(self._key_chosen)
        row.addWidget(self.keys)
        row.addStretch()
        box.addLayout(row)
        self.box.addWidget(self.exercise)

        self.problem = self._text()
        self.box.addWidget(self.problem)
        self._show()

    def title(self) -> str:
        return tr("Dicter")

    def _show(self, *widgets: QWidget) -> None:
        for widget in (self.commands, self.examples, self.exercise, self.problem):
            widget.setVisible(widget in widgets)

    # --- before the first dictation ---

    def enter(self) -> None:
        if self.wizard.dictation.running:  # back from the next page
            self._done()
        else:
            self._check_access()

    def leave(self) -> None:
        self._unseen.stop()

    def _check_access(self) -> None:
        commands = self.wizard.keyboard_commands()
        if self.wizard.session_to_reopen():
            self._part = "reopen"
            self._show()
            self.wizard.set_buttons(tr("Fermer le guide"), tr("Passer cette étape"), back=True)
            self.wizard.tell(texts.SESSION)
        elif commands:
            again = self._part == "access"
            self._part = "access"
            self.command_text.setPlainText("\n".join(commands))
            self.problem.setText(tr("L'accès n'est pas encore là. Vérifiez la réponse du terminal."))
            self._show(self.commands, *([self.problem] if again else []))
            self.wizard.set_buttons(tr("C'est fait"), tr("Passer cette étape"), back=True)
            self.wizard.tell(texts.ACCESS, texts.ACCESS_HOW)
        else:
            self._ask_punctuation()

    def _copy(self) -> None:
        QGuiApplication.clipboard().setText(self.command_text.toPlainText())
        self.copy.setText(tr("Copié"))

    def _ask_punctuation(self) -> None:
        self._part = "punctuation"
        self._show(self.examples)
        self.wizard.set_buttons(tr("Automatique"), tr("Je la dicte"), back=True)
        self.wizard.tell(texts.PUNCTUATION, texts.PUNCTUATION_ASK)

    def _punctuation(self, mode: str) -> None:
        self.wizard.config.dictation.punctuation = mode
        self.wizard.save()
        self._start()

    def _start(self) -> None:
        """The service, once the transcription is there."""
        hearing = self.wizard.hearing
        stage = hearing.stage if hearing is not None else Stage.DOWNLOADING
        self._show()
        if stage is Stage.FAILED:
            self._part = "failed"
            self.wizard.set_buttons(tr("Continuer"), back=True)
            self.wizard.tell(texts.WRITE_FAILED)
            return
        if stage is not Stage.READY:
            self._part = "waiting"
            self.wizard.set_buttons(tr("Un instant…"), back=True, enabled=False)
            self.wizard.tell(texts.WRITE_LOADING if stage is Stage.LOADING else texts.WRITE_WAIT)
            return
        if not self.wizard.alone():
            self._part = "busy"
            self.wizard.set_buttons(tr("Réessayer"), tr("Passer cette étape"), back=True)
            self.wizard.tell(texts.ALREADY_RUNNING)
            return
        self._part = "starting"
        self.wizard.set_buttons(tr("Un instant…"), back=True, enabled=False)
        self.wizard.start_dictation()

    def followed(self) -> None:
        hearing = self.wizard.hearing
        done = hearing is not None and hearing.stage in (Stage.READY, Stage.FAILED)
        if self._part == "waiting" and done and not self.wizard.narrator.speaking:
            self._start()

    def retried(self) -> None:
        if self._part == "failed":
            self._start()

    def _started(self) -> None:
        if self._part != "starting" or self.wizard.page is not self:
            return
        error = self.wizard.dictation.error
        if error is None:
            self._ask()
            return
        self._part = "broken"
        self.problem.setText(str(error) or type(error).__name__)
        self._show(self.problem)
        self.wizard.set_buttons(tr("Réessayer"), tr("Passer cette étape"), back=True)
        self.wizard.tell(texts.DICTATION_FAILED)

    # --- the key ---

    def _fill_keys(self) -> None:
        hotkey = self.wizard.config.hotkey
        for name, _label in HOTKEYS:
            if name != hotkey.command_key:
                self.keys.addItem(key_label(name), name)
        if self.keys.findData(hotkey.dictation_key) < 0:
            self.keys.addItem(key_label(hotkey.dictation_key), hotkey.dictation_key)
        self.keys.setCurrentIndex(self.keys.findData(hotkey.dictation_key))

    def _show_keys(self) -> None:
        self._choosing = True
        self._show_choice()

    def _show_choice(self) -> None:
        wanted = self._part == "key"
        self.other_key.setVisible(wanted and not self._choosing)
        self.key_label.setVisible(wanted and self._choosing)
        self.keys.setVisible(wanted and self._choosing)

    def _key_chosen(self, _index: int) -> None:
        key = self.keys.currentData()
        if key == self.wizard.config.hotkey.dictation_key:
            return
        self.wizard.config.hotkey.dictation_key = key
        self.wizard.save()
        self.wizard.narrator.hush()
        self._start()

    def _ask(self) -> None:
        self._part, self._seen, self._taps = "key", False, 0
        key = self.wizard.config.hotkey.dictation_key
        self.keyboard.show_key(key)
        self.keyboard.set_held(False)
        self.status.clear()
        self.editor.hide()
        self._show_choice()
        self._show(self.exercise)
        self.field.setFocus()
        self.wizard.set_buttons(tr("Passer cette étape"), back=True)
        drawn = [texts.HOLD_WHERE] if key in KeyboardView.KEYS else []
        self.wizard.tell(self._named(texts.HOLD), *drawn)

    def _named(self, line: str) -> str:
        return texts.named(line, self.wizard.config.hotkey.dictation_key)

    def told(self) -> None:
        if self._part == "key" and not self._seen:
            self._unseen.start()

    def _not_seen(self) -> None:
        if self._part == "key" and not self._seen:
            self._seen = True  # said once
            self._show_keys()
            self.wizard.tell(self._named(texts.HOLD_UNSEEN))

    # --- the dictation ---

    def dictated(self, status: Status) -> None:
        if self._part not in ("key", "done"):
            return
        doing = status.stage
        self.keyboard.set_held(doing is Doing.LISTENING)
        if doing is Doing.LISTENING:
            self._seen = True
            self._unseen.stop()
            self._here = self.wizard.isActiveWindow()
            self._before = self.field.toPlainText()
            if self._here:  # not on a button: a space typed would press it
                self.field.setFocus()
            self.status.setText(tr("Je vous écoute…"))
        elif doing is Doing.PROCESSING:
            self.status.setText(tr("Transcription…"))
        elif doing is Doing.CANCELLED:
            self._taps += 1
            self.status.setText(tr("Appui trop court, ou une autre touche en même temps."))
            if self._taps == 2 and self._part == "key":  # tapping rather than holding
                self.wizard.tell(texts.HOLD_LONGER)
        elif doing is Doing.NO_SPEECH:
            self.status.setText(tr("Aucune parole entendue."))
            if self._part == "key":
                self.wizard.tell(texts.DICTATION_NOTHING)
        elif doing is Doing.COMMAND:
            self.status.setText(status.text)
        elif doing is Doing.ERROR:
            self.status.setText(tr("Dictée impossible : {error}").format(error=status.error))
        elif doing is Doing.TYPED:
            self._typed(status)

    def _typed(self, status: Status) -> None:
        shown = f"{max(status.latency_s, 0.1):.1f}"
        if self.wizard.config.language == "fr":
            shown = shown.replace(".", ",")
        self.status.setText("✔ " + tr("Écrit {seconds} s après la fin de l'appui.").format(seconds=shown))
        if self._here:
            before = self._before  # another dictation may start meanwhile
            QTimer.singleShot(ARRIVED_MS, self, lambda: self._arrived(before))
        else:  # in another application, already
            self._success()

    def _arrived(self, before: str) -> None:
        if self.wizard.page is not self or self._part not in ("key", "done"):
            return
        if self.field.toPlainText() != before:
            self._success()
        elif self.wizard.isActiveWindow():
            self.status.setText(tr("Le texte n'est pas arrivé dans la case."))
            self.wizard.tell(texts.DICTATION_LOST)

    def _success(self) -> None:
        self.wizard.dictation.worked = True
        if self._part == "key":
            self._done()

    def _done(self) -> None:
        self._part = "done"
        self.keyboard.show_key(self.wizard.config.hotkey.dictation_key)
        self._show(self.exercise)
        self.editor.show()
        self._show_choice()
        self.wizard.set_buttons(tr("Continuer"), back=True)
        self.wizard.tell(texts.DICTATION_DONE, texts.DICTATION_TRY)

    def _open_editor(self) -> None:
        self.wizard.narrator.hush()
        self.status.setText(tr("Ouverture de l'éditeur de texte…"))
        signals, action = self._signals, self.wizard.open_editor

        def work() -> None:
            error = None
            try:
                action()
            except Exception as exc:
                log.warning("The text editor could not be opened", exc_info=True)
                error = exc
            signals.editor.emit(error)

        threading.Thread(target=work, name="guide-editor", daemon=True).start()

    def _editor_opened(self, error: Exception | None) -> None:
        if error is not None:
            self.status.setText(
                tr("L'éditeur de texte n'a pas pu être ouvert. Ouvrez vous-même une application, et dictez.")
            )
        else:
            self.status.setText(tr("Cliquez dans l'éditeur, puis dictez."))

    # --- the buttons ---

    def first(self) -> None:
        if self._part == "access":
            self._check_access()
        elif self._part == "reopen":
            self.wizard.close_to_reopen(self.key)
        elif self._part == "punctuation":
            self._punctuation("auto")
        elif self._part in ("busy", "broken"):
            self._start()
        else:
            self.wizard.go("end")

    def second(self) -> None:
        if self._part == "punctuation":
            self._punctuation("dictee")
        else:
            self.wizard.go("end")

    def back(self) -> None:
        if self._part in ("", "access", "reopen", "punctuation"):
            self.wizard.go("transcription")
            return
        self._unseen.stop()
        self.wizard.dictation.stop()
        self._ask_punctuation()
