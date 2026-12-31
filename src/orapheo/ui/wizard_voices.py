"""The guide's page of the choice of the voice: the computer's, or one of OpenRouter's, with the
connection to the user's account (openrouter_account.py)."""

from __future__ import annotations

import copy
import logging
import threading
from typing import TYPE_CHECKING

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QApplication, QComboBox, QHBoxLayout, QLineEdit, QVBoxLayout, QWidget

from orapheo.config import resolve_llm_api_key, store_llm_api_key
from orapheo.openrouter_account import Account, AccountError, Connection, Step
from orapheo.translations import tr
from orapheo.tts import openrouter, openrouter_ready
from orapheo.ui.wizard_parts import Page, SentenceField, button
from orapheo.wizard import texts
from orapheo.wizard.voice import Stage

if TYPE_CHECKING:
    from orapheo.ui.wizard import WizardWindow

log = logging.getLogger(__name__)


class VoicesPage(Page):
    """Parts: offer, connect, waiting (for the browser), checking (the key), voices."""

    key, number = "voices", 3
    _checked = Signal(object, str)  # Account or AccountError, the key typed by the user ("": the stored one)

    def __init__(self, window: WizardWindow) -> None:
        super().__init__(window)
        self._part = ""
        self._connection: Connection | None = None
        self._gone = False
        self._checked.connect(self._key_checked)

        self.note = self._text()
        self.box.addWidget(self.note)

        self.connect_box = QWidget()
        connect = QVBoxLayout(self.connect_box)
        connect.setContentsMargins(0, 0, 0, 0)
        self.link = button(tr("Copier l'adresse de la page"), self._copy)
        self.link.setToolTip(tr("Pour l'ouvrir vous-même, si le navigateur ne s'est pas ouvert."))
        row = QHBoxLayout()
        row.addWidget(self.link)
        row.addStretch()
        connect.addLayout(row)
        self.own_key = SentenceField()  # Enter is for it, not for the window's main button
        self.own_key.returnPressed.connect(self._own_key)
        self.own_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.own_key.setPlaceholderText(tr("Vous avez déjà une clé ? Collez-la ici (sk-or-…)"))
        self.own_key.setAccessibleName(tr("Clé OpenRouter"))
        self.use_key = button(tr("Utiliser cette clé"), self._own_key)
        self.use_key.setEnabled(False)
        self.own_key.textChanged.connect(lambda text: self.use_key.setEnabled(bool(text.strip())))
        row = QHBoxLayout()
        row.addWidget(self.own_key, 1)
        row.addWidget(self.use_key)
        connect.addLayout(row)
        self.box.addWidget(self.connect_box)

        self.voices_box = QWidget()
        voices = QVBoxLayout(self.voices_box)
        voices.setContentsMargins(0, 0, 0, 0)
        self.voice = QComboBox()
        self.voice.setAccessibleName(tr("Voix"))
        for name, label in openrouter.VOICES.items():
            self.voice.addItem(tr(label), name)
        self.voice.currentIndexChanged.connect(lambda _index: self.tester.stop())
        voices.addWidget(self.voice)
        self.tester = window.new_voice_tester(lambda: (self._tried(), None))
        self.tester.button.setText(tr("Écouter cette voix"))
        self.tester.button.pressed.connect(window.narrator.hush)
        self.tester.finished.connect(self._look_again)
        voices.addWidget(self.tester)
        self.left = self._text()
        voices.addWidget(self.left)
        voices.addWidget(
            self._text(
                tr("Vous avez un compte Azure ? Ses voix se choisissent dans la fenêtre de configuration.")
            )
        )
        self.box.addWidget(self.voices_box)
        self._show()

    def title(self) -> str:
        return tr("Choix de la voix")

    def _show(self, *widgets: QWidget) -> None:
        for widget in (self.note, self.connect_box, self.voices_box):
            widget.setVisible(widget in widgets)

    # --- the offer ---------------------------------------------------------------------------

    @property
    def _voice(self) -> str:
        """The voice of the answers, when the user chose it; "" for the language's own."""
        from orapheo.ui.wizard import LANGUAGE_OWN

        voice = self.wizard.config.tts.voice
        return "" if voice in LANGUAGE_OWN else voice

    @property
    def _other_voice(self) -> bool:
        """Chosen elsewhere: Azure's, or another one of the computer's."""
        return bool(self._voice) and not openrouter.is_openrouter_voice(self._voice)

    @property
    def _voiceless(self) -> bool:
        return self.wizard.stage is Stage.FAILED

    def enter(self) -> None:
        self._offer()

    def _offer(self) -> None:
        self._part = "offer"
        by_openrouter = openrouter.is_openrouter(self.wizard.config.llm.api_base_url)
        speed = self.wizard.voice_speed
        if self._voice:
            first, lines = tr("Garder ma voix"), [texts.CHOICE_OWN]
        elif self._voiceless:
            first, lines = tr("Continuer par écrit"), [texts.CHOICE_NO_VOICE, texts.CHOICE_ONLINE]
        else:
            first, lines = tr("Garder cette voix"), [texts.CHOICE_KEEP, texts.CHOICE_ONLINE]
            if speed is not None and not speed.fluent:
                lines.append(texts.CHOICE_SLOW)
        if by_openrouter:
            self._show()
        else:
            lines = [line for line in lines if line != texts.CHOICE_ONLINE]
            self.note.setText(
                tr(
                    "Vos commandes ne passent pas par OpenRouter : les autres voix se choisissent dans la "
                    "fenêtre de configuration."
                )
            )
            self._show(self.note)
        self.wizard.set_buttons(first, tr("Essayer les voix en ligne") if by_openrouter else "", back=True)
        self.wizard.tell(*lines)

    def _keep(self) -> None:
        """The voice heard so far: the computer's own, which must read the answers too."""
        if not self._voice:
            self._use_computer()
        self._next()

    def _use_computer(self) -> None:
        tts = self.wizard.config.tts
        tts.voice = tts.fallback_voice = texts.VOICES.get(self.wizard.config.language, texts.VOICES["en"])
        self.wizard.save()

    def _next(self) -> None:
        self.wizard.go("mic")

    # --- the account -------------------------------------------------------------------------

    def _online(self) -> None:
        if openrouter_ready(self.wizard.config):
            self._check(resolve_llm_api_key(self.wizard.config.llm))
        else:
            self._connect()

    def _connect(self, problem: str = "") -> None:
        self._part = "connect"
        self._drop_connection()
        self.note.setText(problem)
        self.link.hide()
        self._show(self.connect_box, *([self.note] if problem else []))
        self.wizard.set_buttons(tr("Se connecter à OpenRouter"), self._without(), back=True)
        self.wizard.tell(*([texts.ACCOUNT_FAILED] if problem else [texts.ACCOUNT, texts.ACCOUNT_HOW]))

    def _without(self) -> str:
        if self._voice:
            return tr("Garder ma voix")
        return tr("Continuer par écrit") if self._voiceless else tr("Garder la voix de l'ordinateur")

    def _open(self) -> None:
        if self._connection is None:
            try:
                self._connection = self.wizard.new_connection()
            except OSError as exc:
                log.warning("OpenRouter connection not started: %s", exc)
                self._connect(str(exc))
                return
        self._part = "waiting"
        self.wizard.open_page(self._connection.url)
        self.note.setText(tr("J'attends votre accord dans le navigateur…"))
        self.link.show()
        self._show(self.note, self.connect_box)
        self.wizard.set_buttons(tr("Rouvrir la page"), self._without(), back=True)
        self.wizard.tell(texts.ACCOUNT_WAIT)

    def _copy(self) -> None:
        if self._connection is not None:
            QApplication.clipboard().setText(self._connection.url)

    def followed(self) -> None:
        connection = self._connection
        if self._part != "waiting" or connection is None:
            return
        if connection.step in (Step.WAITING, Step.EXCHANGING):
            return
        if connection.step is Step.DONE:
            self.wizard.raise_()
            self.wizard.activateWindow()
            self._received(connection.key)
        else:
            self._connect(connection.error)

    def _own_key(self) -> None:
        if key := self.own_key.text().strip():
            self._check(key, typed=True)

    def _received(self, key: str) -> None:
        """From OpenRouter itself: nothing to check before keeping it."""
        self._drop_connection()
        self._store(key)
        self._voices(texts.ACCOUNT_DONE)
        self._look_again()

    def _store(self, key: str) -> None:
        self.own_key.clear()
        store_llm_api_key(self.wizard.config.llm, key)
        self.wizard.save()

    def _check(self, key: str, *, typed: bool = False) -> None:
        self._drop_connection()
        self._part = "checking"
        self.note.setText(tr("Je vérifie la connexion à OpenRouter…"))
        self._show(self.note)
        self.wizard.narrator.hush()
        self.wizard.set_buttons(tr("Un instant…"), self._without(), back=True, enabled=False)
        self._ask(key, typed)

    def _ask(self, key: str, typed: bool = False) -> None:
        base, look_up = self.wizard.config.llm.api_base_url, self.wizard.look_up_account

        def work() -> None:
            try:
                found = look_up(key, base)
            except AccountError as exc:
                found = exc
            except Exception as exc:
                log.exception("OpenRouter account not checked")
                found = AccountError(str(exc))
            if not self._gone:
                self._checked.emit(found, key if typed else "")

        threading.Thread(target=work, name="guide-account", daemon=True).start()

    def _key_checked(self, found: Account | AccountError, typed: str) -> None:
        if self._gone:
            return
        if self._part == "voices":  # looked at again, after a voice was heard
            if isinstance(found, Account):
                self._show_left(found)
            return
        if self._part != "checking":
            return
        if isinstance(found, AccountError):
            self._connect(str(found))
            return
        if typed:
            self._store(typed)
        self._voices(*([texts.ACCOUNT_DONE] if typed else []))
        self._show_left(found)

    def _drop_connection(self) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            connection.close()

    # --- the voices --------------------------------------------------------------------------

    def _voices(self, *before: str) -> None:
        self._part = "voices"
        self.voice.setCurrentIndex(max(0, self.voice.findData(self.wizard.config.tts.voice)))
        self.left.hide()
        self._show(self.voices_box)
        second = tr("Continuer par écrit") if self._voiceless else tr("Garder la voix de l'ordinateur")
        if self._other_voice:
            second = tr("Garder ma voix")
        self.wizard.set_buttons(tr("Choisir cette voix"), second, back=True)
        self.wizard.tell(*before, texts.VOICES_TRY)

    def _tried(self):
        """The configuration with the voice of the list, to hear it."""
        config = copy.deepcopy(self.wizard.config)
        config.tts.voice = self.voice.currentData()
        return config

    def _look_again(self) -> None:
        """The free requests left: a voice heard may count among them."""
        if self._part == "voices" and openrouter_ready(self.wizard.config):
            self._ask(resolve_llm_api_key(self.wizard.config.llm))

    def _show_left(self, account: Account) -> None:
        if account.left is None or account.limit is None:
            return
        log.info("OpenRouter: %s free requests left today of %s", account.left, account.limit)
        self.left.setText(
            tr(
                "Demandes gratuites restantes aujourd'hui sur votre compte : {left} sur {limit}. Vos "
                "commandes en utiliseront."
            ).format(left=account.left, limit=account.limit)
        )
        self.left.show()

    def _choose(self) -> None:
        config = self.wizard.config
        config.tts.voice = self.voice.currentData()
        # behind it, the computer's voice that the guide has downloaded
        config.tts.fallback_voice = texts.VOICES.get(config.language, texts.VOICES["en"])
        self.wizard.save()
        if self.wizard.voiceless and self.wizard.narrator.silent:
            self.wizard.voiceless = False
            self.wizard.set_silent(False)  # the guide speaks again, with it
        self._next()

    # --- the buttons -------------------------------------------------------------------------

    def interrupted(self) -> None:
        self.tester.stop()

    def leave(self) -> None:
        self._gone = True
        self._drop_connection()
        self.tester.stop()
        self.tester.close_voices()

    def first(self) -> None:
        if self._part == "offer":
            self._keep()
        elif self._part in ("connect", "waiting"):
            self._open()
        elif self._part == "voices":
            self._choose()

    def second(self) -> None:
        if self._part == "offer":
            self._online()
        elif self._part == "voices" and not self._other_voice:
            self._use_computer()
            self._next()
        else:
            self._keep()

    def back(self) -> None:
        if self._part == "offer":
            self.wizard.go("voice")
        else:
            self._drop_connection()
            self.tester.stop()
            self._offer()
