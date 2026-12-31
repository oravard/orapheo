"""Settings window: every option of the configuration file, with clear choices."""

from __future__ import annotations

import contextlib
import copy
import os
import sys
import threading
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import numpy as np
from PySide6.QtCore import QEvent, QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from orapheo.agent import delegate, eu
from orapheo.agent.permissions import stricter_fallbacks
from orapheo.agent.tools import ServerSpec, spec_from_entry
from orapheo.agent.trust import (
    COMMAND_CHANGED,
    NEW,
    REFUSED,
    TrustStore,
    changes_text,
    command_line,
    server_line,
)
from orapheo.catalog import BY_KEY as CATALOG_BY_KEY
from orapheo.catalog import CATALOG, CatalogServer, can_install, install_plugin, plugin_state
from orapheo.catalog import card_of as catalog_card_of
from orapheo.catalog import is_app as is_catalog_app
from orapheo.catalog import missing as catalog_missing
from orapheo.catalog import offered as catalog_offered
from orapheo.catalog import shown as catalog_text
from orapheo.catalog import spec_of as catalog_spec
from orapheo.config import (
    API_KEY_ENV,
    HOTKEYS,
    LLM_API_KEY_ENV,
    TTS_API_KEY_ENV,
    Config,
    PermissionsConfig,
    key_label,
    resolve_api_key,
    resolve_llm_api_key,
    resolve_tts_api_key,
)
from orapheo.connectors import CONNECTORS, agent_folder, is_connector_app, shown_path, status_for
from orapheo.contacts import EMAIL
from orapheo.desktop.applications import App, default_app_id, installed_apps
from orapheo.desktop.recommended import (
    GMAIL,
    ROLES,
    ROLES_BY_KEY,
    SYSTEM,
    chosen_app,
    recommended_installed,
)
from orapheo.i18n import get_rules
from orapheo.pasted_servers import PasteError, parse_servers
from orapheo.stt import SttEngine, speed
from orapheo.translations import N_, language, tr
from orapheo.tts import azure, openrouter, pocket
from orapheo.ui.openrouter import OpenRouterButton
from orapheo.userdirs import normalize
from orapheo.version import version_label

BARE_WORDS = 4  # a command without the name longer than this lasts too long (BareOptions.max_s)

LANGUAGES = [
    ("fr", "Français"),
    ("en", "English"),
    ("de", "Deutsch"),
    ("es", "Español"),
    ("it", "Italiano"),
]
LOCAL_MODELS = [
    ("large-v3-turbo", N_("large-v3-turbo — très bon, rapide sur GPU (recommandé)")),
    ("large-v3", N_("large-v3 — le plus précis, plus lent")),
    ("medium", N_("medium — bon compromis")),
    ("small", N_("small — correct, utilisable sans GPU")),
    ("base", N_("base — rapide, moins précis")),
]
MODEL_GB = {"large-v3-turbo": 1.6, "large-v3": 3.1, "medium": 1.5, "small": 0.5, "base": 0.1}  # downloads
QUICK_S, SLOW_S = speed.QUICK_S, speed.LONG_S
DEVICES = [("auto", N_("Automatique")), ("cuda", N_("Carte graphique (CUDA)")), ("cpu", N_("Processeur"))]

PERMISSION_LEVELS = [
    ("allow", N_("autorisé")),
    ("confirm", N_("avec confirmation")),
    ("deny", N_("interdit")),
]
CLAUDE_CODE_MODE_LABELS = [
    ("auto", N_("Automatique")),
    ("acceptEdits", N_("Fichiers seulement")),
]
BUILTIN_PROFILES = frozenset(PermissionsConfig().models)  # removing them would not last: defaults


def list_microphones() -> list[str]:
    """Names of the microphones worth offering, each once (:mod:`orapheo.audio.devices`)."""
    from orapheo.audio.devices import microphone_names

    return microphone_names()


def _html(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# state of an application in the lists of « Applications pilotées »: its dot, and what it says
_STATES = {
    "ok": ("#2f9e44", N_("piloté par ses propres outils")),
    "todo": ("#e8590c", N_("à régler : voir sa fiche")),
    "off": ("#868e96", N_("pas utilisé par l'assistant")),
    "missing": ("#868e96", N_("pas installé sur cet ordinateur")),
}


def _marked(ok: bool, text: str) -> str:
    """``text`` behind a green or an orange mark."""
    mark = "<span style='color:#2f9e44'>✔</span>" if ok else "<span style='color:#e8590c'>✘</span>"
    return f"{mark} {_html(text)}"


def _decimal(value: float) -> str:
    text = f"{value:.1f}"
    return text.replace(".", ",") if language() == "fr" else text


def _dot(color: str) -> QIcon:
    pixmap = QPixmap(12, 12)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))
    painter.drawEllipse(1, 1, 10, 10)
    painter.end()
    return QIcon(pixmap)


class _MasterDetail(QWidget):
    """The names of a list on the left, the card of the one clicked on the right (scrolled).
    Asks for no more than ``height`` pixels: a long list or card scrolls instead of making the
    window taller (it still takes the room the window gives). The name chosen is kept when
    the list is filled again."""

    def __init__(self, height: int, empty: str) -> None:
        super().__init__()
        self._height = height
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.names = QListWidget()
        self.names.setMinimumWidth(150)
        self.names.setMaximumWidth(220)
        self.names.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.detail = QScrollArea()
        self.detail.setWidgetResizable(True)
        self.detail.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        self._cards = QVBoxLayout(content)
        self._cards.setContentsMargins(4, 4, 4, 4)
        self.detail.setWidget(content)
        self._empty = QLabel(empty)
        layout.addWidget(self.names)
        layout.addWidget(self.detail, 1)
        layout.addWidget(self._empty)
        self.keys: list[str] = []
        self.frames: dict[str, QWidget] = {}  # key -> its card, in the order of the list
        self._chosen = ""
        self.names.currentRowChanged.connect(self._show)

    def clear(self) -> None:
        if (row := self.names.currentRow()) >= 0:
            self._chosen = self.keys[row]
        self.names.blockSignals(True)
        self.names.clear()
        self.names.blockSignals(False)
        while self._cards.count():
            item = self._cards.takeAt(0)
            if (widget := item.widget()) is not None:
                widget.hide()  # at once: deleted only once back in the event loop
                widget.deleteLater()
        self.keys, self.frames = [], {}

    def add(self, key: str, name: str, frame: QWidget, state: str) -> None:
        color, said = _STATES[state]
        item = QListWidgetItem(_dot(color), name)
        item.setToolTip(tr(said))
        if state == "missing":
            item.setForeground(self.palette().color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text))
        self.names.addItem(item)
        frame.hide()
        self._cards.addWidget(frame)
        self.keys.append(key)
        self.frames[key] = frame

    def done(self) -> None:
        """Once filled: the name chosen before (or the first) shown."""
        self._cards.addStretch()
        filled = bool(self.keys)
        self.names.setVisible(filled)
        self.detail.setVisible(filled)
        self._empty.setVisible(not filled)
        if filled:
            self.select(self._chosen if self._chosen in self.frames else self.keys[0])
        self.updateGeometry()

    def select(self, key: str) -> None:
        if key in self.frames:
            self.names.setCurrentRow(self.keys.index(key))
            self._show(self.keys.index(key))

    def _show(self, row: int) -> None:
        for index, key in enumerate(self.keys):
            self.frames[key].setVisible(index == row)
        if 0 <= row < len(self.keys):
            self._chosen = self.keys[row]
        self.detail.verticalScrollBar().setValue(0)

    def sizeHint(self):
        hint = super().sizeHint()
        if not self.keys:
            return hint
        frame = 2 * self.detail.frameWidth()
        card = self.detail.widget().sizeHint().height() + frame
        names = sum(self.names.sizeHintForRow(i) for i in range(self.names.count())) + frame
        hint.setHeight(min(max(card, names), self._height))
        return hint

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        hint.setHeight(min(self.sizeHint().height(), 80))
        return hint


class _WheelToPage(QObject):
    """The wheel over a list or a number left to the page behind, instead of changing the value.
    An object of its own: a scroll area is already the filter of its bars and its content."""

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Wheel:
            event.ignore()  # goes on to the page
            return True
        return False


class _TabPage(QScrollArea):
    """The page of a tab: scrolled when the window is too low for it, never squeezed (Qt cuts
    the lines of the wrapped texts first). Asks for the height its content needs at ``width``."""

    def __init__(self, content: QWidget, width: int) -> None:
        super().__init__()
        self._width = width
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWidget(content)
        self._wheel = _WheelToPage(self)
        for kind in (QComboBox, QAbstractSpinBox):
            for field in content.findChildren(kind):
                field.installEventFilter(self._wheel)

    def sizeHint(self) -> QSize:
        content = self.widget()
        if content.hasHeightForWidth():
            return QSize(self._width, content.heightForWidth(self._width))
        return QSize(self._width, content.sizeHint().height())

    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        bar = self.verticalScrollBar().sizeHint().width()
        hint.setWidth(self.widget().minimumSizeHint().width() + bar)
        return hint


def _select(combo: QComboBox, value: object, label: str | None = None) -> None:
    """Select the item holding ``value``, adding it when unknown (custom value from the file)."""
    index = combo.findData(value)
    if index < 0:
        combo.addItem(label or str(value), value)
        index = combo.count() - 1
    combo.setCurrentIndex(index)


def _combo(items: list[tuple[object, str]]) -> QComboBox:
    """Labels translated (marked with N_ where they are listed)."""
    combo = QComboBox()
    for value, label in items:
        combo.addItem(tr(label), value)
    return combo


class SettingsDialog(QDialog):
    WIDTH = 860  # when it opens
    SCREEN_SHARE = 0.85  # of the screen's height at most: panel, dock and title bar left out

    def __init__(
        self,
        config: Config,
        *,
        microphones: list[str] | None = None,
        applications: list[App] | None = None,
        system_defaults: dict[str, str | None] | None = None,
        on_voice_recording: Callable[[bool], None] | None = None,
        transcribe: Callable[[np.ndarray], str] | None = None,
        running_engine: Callable[[], SttEngine | None] | None = None,
        look_for_update: Callable[[Callable[[str], None]], None] | None = None,
        on_quit: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ):
        """``on_voice_recording(True/False)``: the user starts or ends recording the name or
        testing the microphone (the hands-free listening must pause meanwhile);
        ``transcribe``: the running dictation's transcription, for the microphone test;
        ``running_engine()``: its engine, for the transcription tab's state and speed;
        ``look_for_update(reply)``: ask GitHub now, the result told by ``reply(text)``;
        ``on_quit``: stop the assistant (the icon's menu does it, but some desktops show none)."""
        super().__init__(parent)
        self._on_voice_recording = on_voice_recording
        self._transcribe = transcribe
        self._running_engine = running_engine or (lambda: None)
        self._on_quit = on_quit
        self.setWindowTitle(tr("Orapheo — Configuration"))
        self.setMinimumWidth(760)
        self._config = copy.deepcopy(config)
        self._microphones = list_microphones() if microphones is None else microphones
        self._applications = installed_apps() if applications is None else applications
        self._system_defaults = system_defaults

        self._tabs = tabs = QTabWidget()

        def add(content: QWidget, title: str) -> _TabPage:
            page = _TabPage(content, self.WIDTH - 30)  # the margins around the pages
            tabs.addTab(page, title)
            return page

        add(self._dictation_tab(), tr("Dictée"))
        self._engine_page = add(self._engine_tab(), tr("Transcription"))
        self._listening_page = add(self._input_tab(), tr("Écoute"))
        add(self._llm_tab(), tr("Commandes vocales"))
        add(self._permissions_tab(), tr("Autorisations"))
        self._desktop_page = add(self._desktop_tab(), tr("Bureau"))
        self._servers_page = add(self._servers_tab(), tr("Applications pilotées"))

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(tr("Enregistrer"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("Annuler"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        version = QLabel(tr("Version {version}").format(version=version_label()))
        version.setEnabled(False)  # greyed: information, not a setting
        version.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.update_check = QCheckBox(tr("Chercher les nouvelles versions"))
        self.update_check.setToolTip(
            tr(
                "Toutes les 12 heures, la dernière version publiée sur GitHub est lue "
                "(GitHub voit l'adresse de l'ordinateur). Rien n'est installé sans votre accord."
            )
        )
        self.update_result = QLabel()
        self.update_result.setEnabled(False)
        bottom = QHBoxLayout()
        bottom.addWidget(version)
        bottom.addWidget(self.update_check)
        if look_for_update is not None:
            look = QPushButton(tr("Rechercher"))
            look.setToolTip(tr("Chercher maintenant une nouvelle version"))

            def reply(text: str) -> None:
                with contextlib.suppress(RuntimeError):  # the window was closed meanwhile
                    self.update_result.setText(text)

            look.clicked.connect(
                lambda: (self.update_result.setText(tr("Recherche…")), look_for_update(reply))
            )
            bottom.addWidget(look)
        bottom.addWidget(self.update_result)
        bottom.addStretch()
        if on_quit is not None:
            self.quit_button = QPushButton(tr("Quitter Orapheo"))
            self.quit_button.setAutoDefault(False)
            self.quit_button.setToolTip(tr("Arrêter l'assistant, et non seulement fermer cette fenêtre"))
            self.quit_button.clicked.connect(self._quit)
            bottom.addWidget(self.quit_button)
        bottom.addWidget(buttons)

        layout = QVBoxLayout(self)
        layout.addWidget(tabs)
        layout.addLayout(bottom)
        self._load(self._config)
        tabs.currentChanged.connect(self._look_at_computer)
        self.microphone.currentIndexChanged.connect(self.mic_test.restart)
        self.finished.connect(self._release_tests)
        # Qt would open it on two thirds of the screen at most, whatever its pages need
        room = int(self.screen().availableGeometry().height() * self.SCREEN_SHARE)
        self.resize(self.WIDTH, min(self.sizeHint().height(), room))

    def _quit(self) -> None:
        if self.confirm_quit():
            self.reject()
            self._on_quit()

    def confirm_quit(self) -> bool:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(tr("Quitter Orapheo"))
        box.setText(tr("Quitter Orapheo ?"))
        box.setInformativeText(
            tr(
                "La dictée et les commandes vocales s'arrêtent jusqu'au prochain lancement. Les "
                "réglages modifiés dans cette fenêtre ne sont pas enregistrés."
            )
        )
        yes = box.addButton(tr("Quitter"), QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(box.addButton(tr("Annuler"), QMessageBox.ButtonRole.RejectRole))
        box.exec()
        return box.clickedButton() is yes

    def _release_tests(self, _result: int = 0) -> None:
        self.mic_test.stop()
        self.voice_test.close_voices()
        self.openrouter_connect.stop()

    # --- tabs --------------------------------------------------------------------------

    def _dictation_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)

        self.language = _combo(list(LANGUAGES))
        self.language.currentIndexChanged.connect(self._update_language_note)
        self.language.currentIndexChanged.connect(self._follow_language_voice)
        self.language.currentIndexChanged.connect(self._update_bare_widgets)
        form.addRow(tr("Langue :"), self.language)
        self.language_note = QLabel(
            tr(
                "La ponctuation dictée et les commandes vocales n'existent pour l'instant qu'en français et "
                "en anglais."
            )
        )
        self.language_note.setWordWrap(True)
        form.addRow("", self.language_note)

        self.punct_dictee = QRadioButton(tr("Dictée : dire « virgule », « point », « à la ligne »…"))
        self.punct_auto = QRadioButton(tr("Automatique : ponctuation déduite de l'intonation"))
        group = QButtonGroup(page)
        group.addButton(self.punct_dictee)
        group.addButton(self.punct_auto)
        box = QVBoxLayout()
        box.addWidget(self.punct_dictee)
        box.addWidget(self.punct_auto)
        form.addRow(tr("Ponctuation :"), box)

        self.nonbreaking = QCheckBox(tr("Espaces insécables avant ; : ! ? % et dans « »"))
        self.apostrophe = QCheckBox(tr("Apostrophe typographique ( ’ au lieu de ' )"))
        typo = QVBoxLayout()
        typo.addWidget(self.nonbreaking)  # French typography: hidden for another language
        typo.addWidget(self.apostrophe)
        form.addRow(tr("Typographie :"), typo)

        from orapheo.dictation.translate import TARGETS

        self.translate_to = _combo(TARGETS)
        form.addRow(tr("Traduction :"), self.translate_to)
        note = QLabel(
            tr(
                "La dictée traduite est tapée dans la langue choisie : le texte dicté part alors chez le "
                "fournisseur du modèle de langage (onglet Commandes vocales), qui le traduit. Sinon, la "
                "dictée reste sur cet ordinateur."
            )
        )
        note.setWordWrap(True)
        form.addRow("", note)

        self.vocabulary = QPlainTextEdit()
        self.vocabulary.setPlaceholderText(tr("Un terme par ligne, avec sa casse : Orapheo, pytest, Jean…"))
        self.vocabulary.setMinimumHeight(120)
        form.addRow(tr("Vocabulaire :"), self.vocabulary)
        hint = QLabel(
            tr("Noms propres et termes techniques : la transcription les reconnaît mieux et les écrit ainsi.")
        )
        hint.setWordWrap(True)
        form.addRow("", hint)

        self.replacements = QPlainTextEdit()
        self.replacements.setPlaceholderText(tr("gite hub = GitHub"))
        self.replacements.setMinimumHeight(80)
        form.addRow(tr("Remplacements :"), self.replacements)
        hint = QLabel(
            tr(
                "Un par ligne, « mots entendus = mots voulus » : pour un mot toujours mal transcrit, ou une "
                "abréviation à développer. Ce qui est à droite est tapé tel quel, en dictée seulement."
            )
        )
        hint.setWordWrap(True)
        form.addRow("", hint)
        return page

    def _engine_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        form = QFormLayout()
        self.engine = _combo(
            [("local", N_("Local, sur cet ordinateur")), ("openai", N_("Cloud (API compatible OpenAI)"))]
        )
        self.engine.currentIndexChanged.connect(self._update_engine_page)
        form.addRow(tr("Moteur :"), self.engine)
        layout.addLayout(form)

        local = QWidget()
        local_form = QFormLayout(local)
        self.model = _combo(list(LOCAL_MODELS))
        local_form.addRow(tr("Modèle :"), self.model)
        self.device = _combo(list(DEVICES))
        self.device_state = QLabel()  # what this choice gives on this computer
        self.device_state.setWordWrap(True)
        device_field = QWidget()
        device_layout = QVBoxLayout(device_field)
        device_layout.setContentsMargins(0, 0, 0, 0)
        device_layout.setSpacing(2)
        device_layout.addWidget(self.device)
        device_layout.addWidget(self.device_state)
        local_form.addRow(tr("Calcul :"), device_field)
        self.speed_state = QLabel()
        self.speed_state.setWordWrap(True)
        self.measure = QPushButton()
        self.measure.setAutoDefault(False)
        self.measure.setToolTip(
            tr(
                "Charge ce modèle et lui fait transcrire une phrase de 5 secondes, avec le calcul choisi. "
                "Les dictées faites pendant ce temps attendent la fin de la mesure."
            )
        )
        self.measure.clicked.connect(self._measure_speed)
        speed_field = QWidget()
        speed_layout = QHBoxLayout(speed_field)
        speed_layout.setContentsMargins(0, 0, 0, 0)
        speed_layout.addWidget(self.speed_state, 1)
        speed_layout.addWidget(self.measure)
        local_form.addRow(tr("Vitesse :"), speed_field)
        self._facts: speed.Facts | None = None  # once the tab is shown
        self._looking = False
        self._speeds: dict[tuple[str, bool], speed.Speed | Exception] = {}  # (model, on the card)
        self._measuring: tuple[str, bool] | None = None
        self._speed_signals = _SpeedSignals()
        self._speed_signals.facts.connect(self._computer_known)
        self._speed_signals.downloading.connect(self._speed_downloading)
        self._speed_signals.done.connect(self._speed_measured)
        self.model.currentIndexChanged.connect(self._update_speed)
        self.device.currentIndexChanged.connect(self._update_speed)
        self._update_speed()
        note = QLabel(tr("Hors ligne et confidentiel. Le modèle est téléchargé à la première utilisation."))
        note.setWordWrap(True)
        local_form.addRow("", note)

        cloud = QWidget()
        cloud_form = QFormLayout(cloud)
        self.api_base_url = QLineEdit()
        cloud_form.addRow(tr("Adresse de l'API :"), self.api_base_url)
        self.api_model = QLineEdit()
        cloud_form.addRow(tr("Modèle :"), self.api_model)
        self.api_key = QLineEdit()
        self.api_key.setEchoMode(QLineEdit.EchoMode.Password)
        cloud_form.addRow(tr("Clé API :"), self.api_key)
        self.api_key_note = QLabel()
        self.api_key_note.setWordWrap(True)
        cloud_form.addRow("", self.api_key_note)
        cloud_note = QLabel(
            tr(
                "Exemple : Groq (https://api.groq.com/openai/v1, whisper-large-v3-turbo). "
                "L'audio est envoyé au service ; les silences sont retirés avant l'envoi."
            )
        )
        cloud_note.setWordWrap(True)
        cloud_form.addRow("", cloud_note)

        self.engine_pages = QStackedWidget()
        self.engine_pages.addWidget(local)
        self.engine_pages.addWidget(cloud)
        layout.addWidget(self.engine_pages)
        layout.addStretch()
        return page

    # --- the graphics card and the speed (stt/speed.py) ---

    def _look_at_computer(self, *_args) -> None:
        """The local transcription's page seen for the first time: the card looked for (in a
        thread: CTranslate2 may have to be loaded)."""
        if self._looking or self.engine.currentData() != "local":
            return
        if self._tabs.currentWidget() is not self._engine_page:
            return
        self._looking = True
        models = [str(self.model.itemData(i)) for i in range(self.model.count())]

        def work() -> None:
            found = speed.facts(models)
            with contextlib.suppress(RuntimeError):  # the window closed meanwhile
                self._speed_signals.facts.emit(found)

        threading.Thread(target=work, name="stt-facts", daemon=True).start()

    def _computer_known(self, found: speed.Facts) -> None:
        self._facts = found
        self._update_speed()
        # in use on the card: measured at once, half a second; elsewhere, on request
        if self._in_use() and self._speed_key()[1]:
            self._measure_speed()

    def _speed_key(self) -> tuple[str, bool]:
        """The model chosen, and whether the card would compute it."""
        on_gpu = self._facts is not None and self._facts.gpu.usable and self.device.currentData() != "cpu"
        return self.model.currentData(), on_gpu

    def _in_use(self) -> bool:
        """The running dictation already works with what is chosen."""
        return speed.serves(self._running_engine(), *self._speed_key())

    def _update_speed(self, *_args) -> None:
        if self._facts is None:
            self.device_state.setText(tr("Recherche de la carte graphique…"))
            self.speed_state.clear()
            self.measure.setText(tr("Mesurer"))
            self.measure.setEnabled(False)
            return
        ok, text = self._device_text(self._facts)
        self.device_state.setText(_marked(ok, text))
        key = self._speed_key()
        model = key[0]
        if model in self._facts.downloaded:
            self.measure.setText(tr("Mesurer"))
        elif model in MODEL_GB:
            self.measure.setText(
                tr("Télécharger ({size} Go) et mesurer").format(size=_decimal(MODEL_GB[model]))
            )
        else:
            self.measure.setText(tr("Télécharger et mesurer"))
        possible = self.device.currentData() != "cuda" or self._facts.gpu.usable
        self.measure.setEnabled(possible and self._measuring is None)
        if key == self._measuring:
            self.speed_state.setText(tr("Mesure en cours…"))
        elif isinstance(self._speeds.get(key), speed.TooBig):
            self.speed_state.clear()  # said under the calculation
        elif key in self._speeds:
            self.speed_state.setText(_marked(*self._speed_text(self._speeds[key])))
        elif possible:
            self.speed_state.setText(tr("Pas encore mesurée avec ce modèle."))
        else:
            self.speed_state.clear()

    def _device_text(self, facts: speed.Facts) -> tuple[bool, str]:
        """What the calculation chosen gives on this computer: (as wished, said in words)."""
        gpu, device = facts.gpu, self.device.currentData()
        name = facts.gpu_name or tr("carte NVIDIA")
        if device == "cpu":
            if gpu.usable:
                return True, tr(
                    "Le processeur sera utilisé. La carte graphique serait plus rapide : {name}."
                ).format(name=name)
            return True, tr("Le processeur sera utilisé.")
        if gpu.usable:
            if self._in_use():
                return True, tr("Carte graphique utilisée en ce moment : {name}.").format(name=name)
            if isinstance(self._speeds.get(self._speed_key()), speed.TooBig):
                return False, tr(
                    "La mémoire libre de la carte graphique ({name}) ne suffit pas pour ce modèle. La "
                    "transcription ne démarrera pas : choisissez un modèle plus petit, ou « Processeur »."
                ).format(name=name)
            return True, tr("La carte graphique sera utilisée : {name}.").format(name=name)
        if gpu.present:
            problem = tr(
                "Carte graphique trouvée ({name}), mais ses bibliothèques de calcul manquent ({missing})."
            ).format(name=name, missing=", ".join(gpu.missing))
        else:
            problem = tr("Aucune carte graphique NVIDIA utilisable sur cet ordinateur.")
        if device == "cuda":
            end = tr("La transcription ne démarrera pas : choisissez « Automatique » ou « Processeur ».")
        else:
            end = tr("Le processeur sera utilisé, plus lent.")
        return False, f"{problem} {end}"

    @staticmethod
    def _speed_text(result: speed.Speed | Exception) -> tuple[bool, str]:
        if isinstance(result, Exception):
            return False, tr("La mesure a échoué : {error}").format(error=result)
        if result.on_gpu:
            text = tr("{seconds} s sur la carte graphique pour une phrase de {audio} s : {verdict}.")
        else:
            text = tr("{seconds} s sur le processeur pour une phrase de {audio} s : {verdict}.")
        if result.seconds < QUICK_S:
            verdict = tr("rapide")
        elif result.seconds < SLOW_S:
            verdict = tr("un peu d'attente")
        else:
            verdict = tr("lent pour dicter")
        text = text.format(
            seconds=_decimal(max(result.seconds, 0.1)), audio=f"{result.audio_s:.0f}", verdict=verdict
        )
        if result.held_back:
            text += " " + tr("La carte est bridée en ce moment (économie d'énergie) : elle peut faire mieux.")
        return result.seconds < SLOW_S, text

    def _measure_speed(self) -> None:
        """« Mesurer »: in a thread, the choice may change meanwhile."""
        if self._measuring is not None or self._facts is None:
            return
        self._measuring = key = self._speed_key()
        device = "cuda" if key[1] else "cpu"
        stt, running = self._config.stt, self._running_engine()

        def downloading() -> None:
            with contextlib.suppress(RuntimeError):
                self._speed_signals.downloading.emit()

        def work() -> None:
            try:
                result: object = speed.measure(
                    key[0],
                    device,
                    compute_type=stt.compute_type,
                    beam_size=stt.beam_size,
                    running=running,
                    on_download=downloading,
                )
            except Exception as exc:
                result = exc
            with contextlib.suppress(RuntimeError):  # the window closed meanwhile
                self._speed_signals.done.emit((key, result))

        self._update_speed()
        threading.Thread(target=work, name="stt-speed", daemon=True).start()

    def _speed_downloading(self) -> None:
        if self._speed_key() == self._measuring:
            self.speed_state.setText(tr("Téléchargement du modèle…"))

    def _speed_measured(self, outcome: tuple[tuple[str, bool], speed.Speed | Exception]) -> None:
        key, result = outcome
        self._measuring = None
        self._speeds[key] = result
        if isinstance(result, speed.Speed | speed.TooBig) and self._facts is not None:
            self._facts = replace(self._facts, downloaded=self._facts.downloaded | {key[0]})
        self._update_speed()

    def _input_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        self.microphone = QComboBox()
        self.microphone.addItem(tr("Micro par défaut du système"), None)
        for name in self._microphones:
            self.microphone.addItem(name, name)
        form.addRow(tr("Micro :"), self.microphone)
        from orapheo.ui.audio_test import MicTester

        self.mic_test = MicTester(
            self.microphone.currentData,
            on_listening=self._on_voice_recording,
            transcribe=self._transcribe,
            output_device=self._config.tts.output_device,
        )
        form.addRow("", self.mic_test)
        self.keep_mic_open = QCheckBox(tr("Garder le micro ouvert tant que la dictée est active"))
        self.keep_mic_open.setToolTip(
            tr(
                "Évite de perdre le début des phrases pendant que le micro se réveille, et capte la demi-"
                "seconde précédant l'appui sur la touche. Ce son reste en mémoire, écrasé en continu ; "
                "rien n'est enregistré hors dictée. En pause, le micro est fermé."
            )
        )
        form.addRow("", self.keep_mic_open)

        self.hotkey = _combo(list(HOTKEYS))
        detect = QPushButton(tr("Détecter…"))
        detect.setAutoDefault(False)
        detect.clicked.connect(lambda: self._capture_hotkey(self.hotkey))
        row = QHBoxLayout()
        row.addWidget(self.hotkey, 1)
        row.addWidget(detect)
        form.addRow(tr("Touche de dictée :"), row)
        hint = QLabel(tr("Maintenir la touche pendant que vous parlez, la relâcher pour taper le texte."))
        hint.setWordWrap(True)
        form.addRow("", hint)

        self.command_key = _combo([("", N_("Aucune (commandes désactivées)")), *HOTKEYS])
        detect = QPushButton(tr("Détecter…"))
        detect.setAutoDefault(False)
        detect.clicked.connect(lambda: self._capture_hotkey(self.command_key))
        row = QHBoxLayout()
        row.addWidget(self.command_key, 1)
        row.addWidget(detect)
        form.addRow(tr("Touche des commandes :"), row)
        hint = QLabel(
            tr(
                "Maintenir la touche et dire une commande (« ouvre le projet… », « cherche… ») : "
                "elle est confiée au modèle de langage, la réponse s'affiche en notification."
            )
        )
        hint.setWordWrap(True)
        form.addRow("", hint)

        self.min_hold = QDoubleSpinBox()
        self.min_hold.setRange(0.1, 2.0)
        self.min_hold.setSingleStep(0.1)
        self.min_hold.setDecimals(1)
        self.min_hold.setSuffix(tr(" s"))
        form.addRow(tr("Appui minimal :"), self.min_hold)

        title = QLabel(tr("<b>Mains libres</b>"))
        form.addRow(title)
        self.wake_enabled = QCheckBox(tr("Réveiller l'assistant en disant son prénom"))
        self.wake_enabled.setToolTip(
            tr(
                "Le micro reste ouvert. En veille, le son est comparé à votre voix disant le prénom (une "
                "fois enregistrée) ; sinon, le début de chaque phrase entendue est transcrit sur cet "
                "ordinateur pour y chercher le prénom. Rien n'est conservé ni envoyé tant que le prénom "
                "n'a pas été dit."
            )
        )
        form.addRow("", self.wake_enabled)
        self.wake_name = QLineEdit()
        self.wake_name.setPlaceholderText("Jason")
        self.wake_name.setToolTip(
            tr(
                "Deux ou trois syllabes bien marquées, qui ne soient pas un mot courant. Exemples : "
                "Jason, Poséidon, Orphéus."
            )
        )
        form.addRow(tr("Prénom de l'assistant :"), self.wake_name)
        self.voice_status = QLabel()
        self.voice_status.setWordWrap(True)
        self.voice_record = QPushButton(tr("Enregistrer ma voix…"))
        self.voice_record.setToolTip(
            tr(
                "Dire le prénom cinq fois près du micro, à votre place habituelle et de loin, puis lire "
                "une phrase : le prénom est ensuite reconnu à votre voix, même au milieu d'une phrase "
                "ou de loin, sans transcrire les conversations."
            )
        )
        self.voice_record.clicked.connect(self._record_voice)
        voice_field = QWidget()  # a layout alone in the form would get the button's height only
        voice_row = QHBoxLayout(voice_field)
        voice_row.setContentsMargins(0, 0, 0, 0)
        voice_row.addWidget(self.voice_status, 1)
        voice_row.addWidget(self.voice_record)
        form.addRow(tr("Ma voix :"), voice_field)
        self.wake_name.textChanged.connect(self._update_voice_status)
        self.wake_tone = QCheckBox(tr("Petit son quand le prénom est entendu"))
        self.wake_tone.setToolTip(
            tr("Avec la reconnaissance à votre voix, environ une seconde après le prénom.")
        )
        form.addRow("", self.wake_tone)
        hint = QLabel(
            tr(
                "« Jason, ouvre le navigateur » : la demande part quand la phrase est finie (voix "
                "qui retombe, dernier mot) ; une pause au milieu (« euh… », « pour lui dire que… ») "
                "laisse le temps de réfléchir, et reprendre la parole juste après l'envoi complète "
                "la demande. "
                "« Jason, arrête d'écouter » ferme le micro ; la touche des commandes et "
                "« reprends l'écoute », ou ce menu, le rouvrent. Une touche de dictée ou de commande "
                "l'emporte toujours."
            )
        )
        hint.setWordWrap(True)
        form.addRow("", hint)
        self.wake_end_finished = QDoubleSpinBox()
        self.wake_end_finished.setRange(0.5, 3.0)
        self.wake_end_finished.setSingleStep(0.1)
        self.wake_end_finished.setDecimals(1)
        self.wake_end_finished.setSuffix(tr(" s de silence"))
        self.wake_end_finished.setToolTip(tr("Quand l'intonation et le dernier mot disent la phrase finie."))
        form.addRow(tr("Phrase finie, envoi après :"), self.wake_end_finished)
        self.wake_end_unfinished = QDoubleSpinBox()
        self.wake_end_unfinished.setRange(2.0, 15.0)
        self.wake_end_unfinished.setSingleStep(0.5)
        self.wake_end_unfinished.setDecimals(1)
        self.wake_end_unfinished.setSuffix(tr(" s de silence"))
        self.wake_end_unfinished.setToolTip(
            tr("Quand la voix reste suspendue et que la phrase s'arrête sur « euh », « de », « pour »…")
        )
        form.addRow(tr("Phrase en suspens, jusqu'à :"), self.wake_end_unfinished)
        self.wake_follow_up = QSpinBox()
        self.wake_follow_up.setRange(0, 30)
        self.wake_follow_up.setSuffix(tr(" s après la réponse"))
        self.wake_follow_up.setSpecialValueText(tr("jamais"))
        self.wake_follow_up.setToolTip(
            tr("Pendant ce temps, une nouvelle demande peut suivre sans redire le prénom.")
        )
        form.addRow(tr("Suite sans le prénom :"), self.wake_follow_up)
        self.wake_bare = QCheckBox(tr("Changer de page par quelques mots dits seuls, sans le prénom"))
        self.wake_bare.setToolTip(
            tr(
                "Page précédente ou suivante dans la fenêtre au premier plan. Les mots doivent être "
                "dits seuls, avec un silence avant et après : dans une phrase, ils ne comptent pas."
            )
        )
        form.addRow(tr("Commandes sans le prénom :"), self.wake_bare)
        self.bare_phrases = {"pageup": QLineEdit(), "pagedown": QLineEdit()}
        for field in self.bare_phrases.values():
            field.setToolTip(
                tr(
                    "Des mots courants, deux syllabes au moins, qui ne ressemblent pas à ceux de l'autre "
                    "commande. Plusieurs possibilités : les séparer par des virgules. Vide : les mots "
                    "d'origine."
                )
            )
            field.textChanged.connect(self._update_bare_widgets)
        form.addRow(tr("Page précédente, dire :"), self.bare_phrases["pageup"])
        form.addRow(tr("Page suivante, dire :"), self.bare_phrases["pagedown"])
        self.bare_note = QLabel()
        self.bare_note.setWordWrap(True)
        self.bare_note.setStyleSheet("color:#e8590c")
        form.addRow("", self.bare_note)
        self.wake_bare.toggled.connect(self._update_bare_widgets)
        self.wake_enabled.toggled.connect(self._update_bare_widgets)
        self.wake_name.textChanged.connect(self._update_bare_widgets)
        for widget in (
            self.wake_name, self.wake_end_finished, self.wake_end_unfinished, self.wake_follow_up,
            self.voice_record, self.wake_tone, self.wake_bare,
        ):  # fmt: skip
            self.wake_enabled.toggled.connect(widget.setEnabled)
        return page

    def _bare_result(self) -> dict[str, list[str]]:
        """The user's words per command; none where they are the language's own."""
        from orapheo.wake.names import tokens

        own = {c.keys: list(c.phrases) for c in get_rules(self.language.currentData()).bare_commands}
        result = {}
        for keys, field in self.bare_phrases.items():
            phrases = [" ".join(p.split()) for p in field.text().split(",") if tokens(p)]
            same = [tokens(p) for p in phrases] == [tokens(p) for p in own.get(keys, [])]
            result[keys] = [] if same else phrases
        return result

    def bare_problem(self) -> tuple[bool, str]:
        """What is wrong with the words of the commands without the name, and whether they
        cannot be saved that way."""
        from orapheo.wake.names import tokens

        if not (self.wake_enabled.isChecked() and self.wake_bare.isChecked()):
            return False, ""
        result = self._bare_result()
        own = {c.keys: c.phrases for c in get_rules(self.language.currentData()).bare_commands}
        words = {keys: [tokens(p) for p in phrases or own.get(keys, ())] for keys, phrases in result.items()}
        if any(w in words["pagedown"] for w in words["pageup"]):
            return True, tr("Les deux commandes ont les mêmes mots : choisissez-en d'autres pour l'une.")
        name = tokens(self._wake_name())
        for phrases in result.values():
            for phrase in phrases:
                said = tokens(phrase)
                if name and any(said[i : i + len(name)] == name for i in range(len(said))):
                    return True, tr("« {phrase} » contient le prénom de l'assistant.").format(phrase=phrase)
                if len(said) > BARE_WORDS:
                    return False, tr(
                        "« {phrase} » est long : au-delà d'environ une seconde de parole, ces mots ne "
                        "seront pas reconnus."
                    ).format(phrase=phrase)
        return False, ""

    def _update_bare_widgets(self) -> None:
        for command in get_rules(self.language.currentData()).bare_commands:
            if command.keys in self.bare_phrases:
                self.bare_phrases[command.keys].setPlaceholderText(", ".join(command.phrases))
        used = self.wake_enabled.isChecked() and self.wake_bare.isChecked()
        for field in self.bare_phrases.values():
            field.setEnabled(used)
        problem = self.bare_problem()[1]
        self.bare_note.setText(problem)
        self.bare_note.setVisible(bool(problem))

    def _wake_name(self) -> str:
        return " ".join(self.wake_name.text().split()) or self._config.wake.name

    def _update_voice_status(self) -> None:
        from orapheo.ui.voice import voice_summary

        self.voice_status.setText(voice_summary(self._wake_name()))

    def _record_voice(self) -> None:
        from orapheo.ui.voice import VoiceDialog

        self.mic_test.stop()  # both would pause and resume the listening
        dialog = VoiceDialog(
            self._wake_name(),
            device=self.microphone.currentData(),
            on_recording=self._on_voice_recording,
            parent=self,
        )
        dialog.exec()
        self._update_voice_status()

    def _llm_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        self.llm_api_base_url = QLineEdit()
        form.addRow(tr("Adresse de l'API :"), self.llm_api_base_url)
        self.llm_models = QPlainTextEdit()
        self.llm_models.setPlaceholderText(tr("Un modèle par ligne : vendor/model"))
        self.llm_models.setFixedHeight(115)  # six models: a longer list scrolls
        form.addRow(tr("Modèles :"), self.llm_models)
        hint = QLabel(
            tr("Essayés dans l'ordre : le suivant répond quand un modèle est saturé ou indisponible.")
        )
        hint.setWordWrap(True)
        form.addRow("", hint)
        self.llm_eu = QCheckBox(tr("Serveurs européens quand le modèle en a (OpenRouter)"))
        self.llm_eu.setToolTip(
            tr(
                "Le modèle tourne alors en Europe (chez Google ou Amazon pour Claude), un peu plus "
                "cher (+10 % pour Claude Haiku). Un modèle sans serveur européen (les modèles gratuits "
                "de NVIDIA) est utilisé comme avant. La demande passe toujours par OpenRouter, "
                "aux États-Unis."
            )
        )
        form.addRow("", self.llm_eu)
        self.llm_eu_note = QLabel()
        self.llm_eu_note.setWordWrap(True)
        self.llm_eu_note.hide()
        form.addRow("", self.llm_eu_note)
        self._eu_signals = _EuSignals()
        self._eu_signals.done.connect(self._eu_found)
        self._eu_timer = QTimer(self)
        self._eu_timer.setSingleShot(True)
        self._eu_timer.setInterval(1000)  # models being typed: asked once the typing stops
        self._eu_timer.timeout.connect(self._look_up_eu)
        self.llm_eu.toggled.connect(self._look_up_eu)
        self.llm_models.textChanged.connect(self._eu_timer.start)
        self.llm_api_base_url.textChanged.connect(self._eu_timer.start)
        self.llm_api_key = QLineEdit()
        self.llm_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow(tr("Clé API :"), self.llm_api_key)
        self.llm_api_key_note = QLabel()
        self.llm_api_key_note.setWordWrap(True)
        form.addRow("", self.llm_api_key_note)
        self.openrouter_connect = OpenRouterButton()
        self.openrouter_connect.received.connect(self.llm_api_key.setText)
        form.addRow("", self.openrouter_connect)
        self.llm_api_base_url.textChanged.connect(
            lambda url: self.openrouter_connect.setEnabled(openrouter.is_openrouter(url))
        )
        self.max_turns = QSpinBox()
        self.max_turns.setRange(2, 40)
        form.addRow(tr("Échanges au plus :"), self.max_turns)
        self.context_exchanges = QSpinBox()
        self.context_exchanges.setRange(0, 20)
        self.context_exchanges.setSpecialValueText(tr("aucune (chaque demande seule)"))
        self.context_exchanges.setToolTip(
            tr(
                "Les dernières demandes, leurs réponses et un résumé des actions sont transmis au modèle "
                "pour qu'il comprenne la suivante (« oui », « ouvre-le »…)."
            )
        )
        form.addRow(tr("Demandes précédentes transmises :"), self.context_exchanges)
        self.context_minutes = QSpinBox()
        self.context_minutes.setRange(1, 240)
        self.context_minutes.setSuffix(tr(" min sans demande"))
        form.addRow(tr("Oublier la conversation après :"), self.context_minutes)
        self.speech = QCheckBox(tr("Lire les réponses à voix haute"))
        self.speech.setToolTip(
            tr(
                "Synthèse vocale Pocket TTS (Kyutai), sur le processeur de cet ordinateur. "
                "La lecture s'arrête dès qu'on appuie sur une touche de dictée ou de commande."
            )
        )
        form.addRow("", self.speech)
        self.voice = _combo([*pocket.VOICES.items(), *openrouter.VOICES.items(), *azure.VOICES.items()])
        self.voice.setToolTip(
            tr(
                "Voix « en ligne » : synthèse par OpenRouter (avec la clé du modèle de langage) ou par "
                "Azure Speech (Microsoft), plus naturelle ; le texte des réponses est envoyé au "
                "service. Pocket TTS lit la réponse si la voix en ligne ne répond pas."
            )
        )
        form.addRow(tr("Voix :"), self.voice)
        from orapheo.ui.audio_test import VoiceTester

        self.voice_test = VoiceTester(lambda: (self.result_config(), self._voice_test_key()))
        form.addRow("", self.voice_test)
        self.openrouter_note = QLabel()
        self.openrouter_note.setWordWrap(True)
        form.addRow("", self.openrouter_note)
        self.azure_region = QLineEdit()
        self.azure_region.setPlaceholderText(tr("ex. francecentral"))
        form.addRow(tr("Région Azure Speech :"), self.azure_region)
        self.tts_api_key = QLineEdit()
        self.tts_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow(tr("Clé Azure Speech :"), self.tts_api_key)
        self.tts_api_key_note = QLabel()
        self.tts_api_key_note.setWordWrap(True)
        form.addRow("", self.tts_api_key_note)
        self.voice.currentIndexChanged.connect(self._update_voice_widgets)
        self.speech.toggled.connect(self._update_voice_widgets)
        self.llm_api_base_url.textChanged.connect(self._update_voice_widgets)
        self.filler_delay = QSpinBox()
        self.filler_delay.setRange(0, 30)
        self.filler_delay.setSuffix(tr(" s sans réponse"))
        self.filler_delay.setSpecialValueText(tr("jamais"))
        self.filler_delay.setToolTip(
            tr(
                "Une courte phrase (« Voyons voir… », « Un instant… ») dite quand la réponse tarde, "
                "pour savoir que la demande est en cours. Pendant ce temps, une notification "
                "« Je réfléchis… » rappelle la demande comprise."
            )
        )
        form.addRow(tr("Phrase d'attente après :"), self.filler_delay)
        self.speech.toggled.connect(self.filler_delay.setEnabled)
        hint = QLabel(
            tr(
                "Par défaut : OpenRouter et ses modèles gratuits (https://openrouter.ai/api/v1). "
                "La commande transcrite et les résultats des outils (noms de fichiers…) sont envoyés "
                "au fournisseur du modèle ; le journal des actions reste sur cet ordinateur."
            )
        )
        hint.setWordWrap(True)
        form.addRow("", hint)
        return page

    def _permissions_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        intro = QLabel(
            tr(
                "Outils sans risque : recherche, ouverture, lancement d'applications. "
                "Outils à risque : déplacement, mise à la corbeille… "
                "Les autorisations sont vérifiées à chaque appel, pour le modèle qui le demande."
            )
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        form = QFormLayout()
        self.perm_safe = _combo(list(PERMISSION_LEVELS))
        self.perm_risky = _combo(list(PERMISSION_LEVELS))
        form.addRow(tr("Modèles non listés, outils sans risque :"), self.perm_safe)
        form.addRow(tr("Modèles non listés, outils à risque :"), self.perm_risky)
        layout.addLayout(form)

        self.profiles = QTableWidget(0, 3)
        self.profiles.setHorizontalHeaderLabels(
            [tr("Modèle (motif possible : vendor/*)"), tr("Sans risque"), tr("À risque")]
        )
        header = self.profiles.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in (1, 2):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.profiles.verticalHeader().setVisible(False)
        self.profiles.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.profiles.itemSelectionChanged.connect(self._update_profile_buttons)
        layout.addWidget(self.profiles)

        add = QPushButton(tr("Ajouter un modèle"))
        add.setAutoDefault(False)
        add.clicked.connect(lambda: self.add_profile("", {}, edit=True))
        self.remove_profile_button = QPushButton(tr("Supprimer"))
        self.remove_profile_button.setAutoDefault(False)
        self.remove_profile_button.clicked.connect(self._remove_profile)
        row = QHBoxLayout()
        row.addWidget(add)
        row.addWidget(self.remove_profile_button)
        row.addStretch()
        layout.addLayout(row)
        note = QLabel(
            tr(
                "Les profils fournis ne se suppriment pas (choisir « interdit » à la place). "
                "Réglages par catégorie ou par outil : section [permissions] du fichier de configuration."
            )
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        self.fallback_note = QLabel()
        self.fallback_note.setWordWrap(True)
        self.fallback_note.setVisible(False)
        layout.addWidget(self.fallback_note)
        self.llm_models.textChanged.connect(self._update_fallback_note)
        self.perm_safe.currentIndexChanged.connect(self._update_fallback_note)
        self.perm_risky.currentIndexChanged.connect(self._update_fallback_note)
        self.profiles.itemChanged.connect(self._update_fallback_note)

        always = QLabel(
            tr(
                "<b>Toujours demandé, pour tous les modèles</b> (même ceux dont les actions à risque "
                "sont autorisées) :"
            )
        )
        always.setWordWrap(True)
        layout.addWidget(always)
        self.confirm_power = QCheckBox(tr("Demander avant d'éteindre, de redémarrer ou de fermer la session"))
        self.confirm_power.setToolTip(
            tr(
                "Les programmes ouverts sont fermés : du travail non enregistré peut être perdu. La mise "
                "en veille, qui ne ferme rien, suit le réglage du modèle."
            )
        )
        layout.addWidget(self.confirm_power)
        self.confirm_stop = QCheckBox(tr("Demander avant d'arrêter un programme"))
        self.confirm_stop.setToolTip(tr("Du travail non enregistré peut être perdu."))
        layout.addWidget(self.confirm_stop)
        self.confirm_irreversible = QCheckBox(tr("Demander avant d'envoyer ou de supprimer dans une fenêtre"))
        self.confirm_irreversible.setToolTip(
            tr(
                "Un clic ou des touches qui envoient, publient, suppriment ou ferment sans enregistrer. "
                "Payer et signer sont toujours demandés, même sans cette case."
            )
        )
        layout.addWidget(self.confirm_irreversible)
        self._update_profile_buttons()
        return page

    def _listed_models(self) -> list[str]:
        return [m.strip() for m in self.llm_models.toPlainText().splitlines() if m.strip()]

    def _look_up_eu(self, *_args) -> None:
        """Under « Serveurs européens… »: which models will run in Europe (asked in a thread)."""
        self._eu_timer.stop()
        models = self._listed_models()
        if not self.llm_eu.isChecked() or not models:
            self.llm_eu_note.hide()
            return
        self.llm_eu_note.show()
        if not eu.applies(self.llm_api_base_url.text(), True):
            self.llm_eu_note.setText(tr("Sans effet : seulement avec l'adresse d'OpenRouter."))
            return
        self.llm_eu_note.setText(tr("Recherche des serveurs européens de chaque modèle…"))
        threading.Thread(target=self._eu_worker, args=(models,), name="eu-servers", daemon=True).start()

    def _eu_worker(self, models: list[str]) -> None:
        found = eu.lookup_now(models)
        with contextlib.suppress(RuntimeError):  # the window closed meanwhile
            self._eu_signals.done.emit((models, found))

    def _eu_found(self, result: tuple[list[str], dict[str, list[tuple[str, str]] | None]]) -> None:
        models, found = result
        if models != self._listed_models() or not self.llm_eu.isChecked():
            return  # changed meanwhile: a newer lookup follows
        lines = []
        if there := [m for m in models if found.get(m)]:
            listed = " ; ".join(
                f"{m} ({', '.join(dict.fromkeys(name for _, name in found[m] or []))})" for m in there
            )
            lines.append(tr("En Europe : {models}.").format(models=listed))
        if elsewhere := [m for m in models if found.get(m) == []]:
            lines.append(
                tr("Sans serveur européen, utilisés comme avant : {models}.").format(
                    models=", ".join(elsewhere)
                )
            )
        if unknown := [m for m in models if found.get(m) is None]:
            lines.append(
                tr(
                    "Pas de réponse d'OpenRouter pour : {models} (utilisés comme avant s'il ne répond pas)."
                ).format(models=", ".join(unknown))
            )
        self.llm_eu_note.setText("\n".join(lines))

    def _update_fallback_note(self, *_args) -> None:
        """C2 (16 December 2026): permissions stay per model; a fallback model more restricted
        than the first is shown here, and named in the questions it asks."""
        models = [m.strip() for m in self.llm_models.toPlainText().splitlines() if m.strip()]
        try:
            config = PermissionsConfig(
                safe=self.perm_safe.currentData(),
                risky=self.perm_risky.currentData(),
                models=self._profiles_result(),
            )
        except AttributeError:  # a row being added, its levels not there yet
            return
        stricter = stricter_fallbacks(config, models)
        self.fallback_note.setVisible(bool(stricter))
        if stricter:
            listed = " ; ".join(f"{model} ({said})" for model, said in stricter)
            self.fallback_note.setText(
                tr(
                    "Modèles de secours plus restreints que le modèle principal {model} : {listed}. "
                    "Quand l'un d'eux répond à sa place, il demande plus souvent confirmation, et la "
                    "question le dit."
                ).format(model=models[0], listed=listed)
            )

    def _desktop_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        reading = QGroupBox(tr("Ce que l'assistant peut lire"))
        layout.addWidget(reading)
        reading_layout = QVBoxLayout(reading)
        self.read_windows = QCheckBox(tr("Permettre à l'assistant de lire le contenu des fenêtres"))
        self.read_windows.setToolTip(
            tr(
                "Active l'accessibilité de la session (comme un lecteur d'écran) : les programmes "
                "démarrés ensuite décrivent leurs fenêtres (boutons, champs, textes). L'assistant "
                "voit ainsi le résultat de ses actions."
            )
        )
        reading_layout.addWidget(self.read_windows)
        form = QFormLayout()
        self.confirm_reading = QCheckBox(tr("Demander avant de lire une fenêtre"))
        self.confirm_reading.setToolTip(
            tr(
                "Le contenu lu est envoyé au fournisseur du modèle. « Autoriser pour la session » "
                "évite de répondre à chaque lecture."
            )
        )
        form.addRow("", self.confirm_reading)
        self.confirm_clipboard = QCheckBox(tr("Demander avant de lire le presse-papiers"))
        self.confirm_clipboard.setToolTip(
            tr(
                "Il peut contenir un mot de passe copié : ceux que le gestionnaire de mots de passe "
                "marque comme secrets (KeePassXC) ne sont jamais lus."
            )
        )
        self.hide_tabs = QCheckBox(tr("Ne pas transmettre les titres des onglets non affichés"))
        form.addRow("", self.hide_tabs)
        self.never_read = QLineEdit()
        self.never_read.setToolTip(
            tr("Noms de programmes, séparés par des virgules (gestionnaires de mots de passe…)")
        )
        form.addRow(tr("Programmes jamais lus :"), self.never_read)
        self.buttons_only = QLineEdit()
        self.buttons_only.setToolTip(
            tr(
                "Mots du titre de la page ou de la fenêtre, séparés par des virgules (ex. : pronote). "
                "L'assistant n'en lit que les boutons, liens et champs pour y cliquer : ni textes, ni "
                "tableaux, ni valeurs (données d'élèves…). Le nom d'un lien reste lu."
            )
        )
        form.addRow(tr("Pages lues sans leur texte :"), self.buttons_only)
        reading_layout.addLayout(form)
        self.window_context = QCheckBox(tr("Joindre à chaque demande la fenêtre au premier plan"))
        self.window_context.setToolTip(
            tr(
                "Le programme et le titre de la fenêtre active accompagnent la demande : « ferme ça », "
                "« enregistre » ou « résume cette page » sont compris sans chercher la fenêtre. Le titre "
                "est envoyé au fournisseur du modèle (noms de l'utilisateur et de l'ordinateur masqués ; "
                "seul le nom du programme pour les programmes jamais lus) ; le contenu de la fenêtre, jamais."
            )
        )
        reading_layout.addWidget(self.window_context)
        reading_layout.addWidget(self.confirm_clipboard)
        self.read_windows.toggled.connect(self._update_desktop_widgets)
        self.window_context.toggled.connect(self._update_desktop_widgets)

        used = QGroupBox(tr("Applications utilisées"))
        layout.addWidget(used)
        used_layout = QVBoxLayout(used)
        intro = QLabel(
            tr(
                "Pour les demandes génériques (« ouvre le navigateur », « un tableur »…) et les documents "
                "de chaque sorte. Les logiciels libres recommandés décrivent leurs fenêtres : l'assistant "
                "les lit et agit dedans. Avec les autres, il peut souvent seulement les lancer "
                "(applications de COSMIC, et souvent celles basées sur Chromium ou Electron). Certains "
                "ont aussi leurs propres outils pour l'assistant (onglet « Applications pilotées ») : il "
                "les pilote alors plus sûrement que par leurs fenêtres. Sous chaque choix : ce que "
                "l'assistant en fait."
            )
        )
        intro.setWordWrap(True)
        used_layout.addWidget(intro)
        self._apps_form = apps_form = QFormLayout()
        self.app_choices: dict[str, QComboBox] = {}
        self.app_status: dict[str, QLabel] = {}  # role key -> what the assistant does with the choice
        for role in ROLES:
            combo = self._role_combo(role)
            self.app_choices[role.key] = combo
            status = QLabel()
            status.setWordWrap(True)
            status.setTextFormat(Qt.TextFormat.RichText)
            status.linkActivated.connect(self.show_catalog_card)
            self.app_status[role.key] = status
            field = QWidget()  # the choice and, just under it, what the assistant does with it
            column = QVBoxLayout(field)
            column.setContentsMargins(0, 0, 0, 6)
            column.setSpacing(2)
            column.addWidget(combo)
            column.addWidget(status)
            apps_form.addRow(tr("{label} :").format(label=tr(role.label)), field)
            if role.key == "mail":
                apps_form.addRow(tr("Compte Gmail :"), self._gmail_box())
            combo.currentIndexChanged.connect(self._update_connectors)
        used_layout.addLayout(apps_form)
        self.app_windows: dict[str, QCheckBox] = {}
        for connector in CONNECTORS:
            if not connector.window_advice:
                continue
            box = QCheckBox(
                tr("Travailler dans la fenêtre de {name} (expérimental)").format(name=connector.name)
            )
            box.setToolTip(
                tr(
                    "L'assistant ouvre le document dans une fenêtre de {name} et le modifie sous "
                    "vos yeux ; vous l'enregistrez vous-même (Ctrl+S). En mains libres, ou si vous le "
                    "demandez, il en enregistre une copie dans {folder}. "
                    "Les fenêtres de {name} que vous ouvrez vous-même deviennent pilotables "
                    "aussi : l'assistant ajoute deux variables à votre session (CRAFT_FLAGS, CRAFT_MCP_DIR ; "
                    "sous Linux, à partir de la prochaine session), retirées si vous décochez. "
                    "Expérimental : s'appuie sur la fonction « agents IA » des apps Craft, encore cachée "
                    "dans ArtCraft Launcher. Décoché, l'assistant travaille sans fenêtre."
                ).format(name=connector.name, folder=shown_path(agent_folder(connector)))
            )
            box.toggled.connect(self._update_connectors)
            self.app_windows[connector.key] = box
            used_layout.addWidget(box)
        self.tidy_up = QCheckBox(tr("Refermer à la fin d'une demande ce qui n'a servi qu'à la faire"))
        self.tidy_up.setToolTip(
            tr(
                "L'onglet d'une recherche, une page lue par une macro, un fichier ouvert pour y écrire : "
                "refermés quand la demande est finie. Ce que vous voulez voir (« ouvre… ») reste ouvert, "
                "comme tout ce qui était ouvert avant la demande, ce que vous avez changé entre-temps et "
                "ce qui demande d'enregistrer."
            )
        )
        used_layout.addWidget(self.tidy_up)
        self.show_activity = QCheckBox(tr("Entourer la fenêtre où l'assistant travaille"))
        self.show_activity.setToolTip(
            tr(
                "Pendant une demande, un cadre et une étiquette sur la fenêtre au premier plan : "
                "« Orapheo lit », « Orapheo agit » ou « Orapheo attend votre accord ». La souris passe "
                "au travers. Une fenêtre cachée par une autre n'est pas entourée. Sous GNOME, il faut "
                "l'extension Window Calls."
            )
        )
        self.show_activity.setVisible(sys.platform == "linux")
        used_layout.addWidget(self.show_activity)
        layout.addStretch()
        return page

    def _gmail_box(self) -> QWidget:
        """The Gmail account's address, shown when Gmail is chosen for the mail, and its check."""
        box = QWidget()
        column = QVBoxLayout(box)
        column.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.gmail = QLineEdit()
        self.gmail.setPlaceholderText(tr("adresse du compte, ex. : nom@gmail.com"))
        self.gmail.setToolTip(
            tr(
                "Pour lire, envoyer et répondre aux mails avec Gmail dans le navigateur plutôt qu'avec "
                "une application de messagerie. Le navigateur doit garder ce compte connecté : l'assistant "
                "ne connaît ni ne tape jamais votre mot de passe. Il lit la page de Gmail (expéditeurs, "
                "objets, textes envoyés au modèle comme avec Thunderbird) ; un onglet Gmail est ouvert s'il "
                "n'y en a pas."
            )
        )
        self.gmail.textChanged.connect(lambda _: self.gmail_result.hide())
        row.addWidget(self.gmail, 1)
        self.gmail_check = QPushButton(tr("Vérifier"))
        self.gmail_check.setAutoDefault(False)
        self.gmail_check.setToolTip(
            tr(
                "Ouvre Gmail dans le navigateur (s'il n'y est pas déjà) et vérifie que ce compte y est "
                "connecté, comme l'assistant le fera pour vos mails."
            )
        )
        self.gmail_check.clicked.connect(self.check_gmail)
        row.addWidget(self.gmail_check)
        column.addLayout(row)
        self.gmail_result = QLabel()
        self.gmail_result.setWordWrap(True)
        self.gmail_result.setTextFormat(Qt.TextFormat.RichText)
        self.gmail_result.hide()
        column.addWidget(self.gmail_result)
        self._gmail_box_widget = box
        self._gmail_signals = _GmailSignals()
        self._gmail_signals.done.connect(self._gmail_checked)
        return box

    def gmail_chosen(self) -> bool:
        return self.app_choices["mail"].currentData() == GMAIL

    def desktop_problem(self) -> str:
        """What keeps the « Bureau » settings from being saved, or ""."""
        if self.gmail_chosen() and not EMAIL.fullmatch(self.gmail.text().strip()):
            return tr("Messagerie Gmail : donnez l'adresse du compte (ex. : nom@gmail.com).")
        return ""

    def accept(self) -> None:
        if problem := self.desktop_problem():
            self._show_gmail_result(False, problem)
            self._show_field(self._desktop_page, self.gmail)
            return
        if self.bare_problem()[0]:
            self._show_field(self._listening_page, self.bare_phrases["pageup"])
            return
        super().accept()

    def _show_field(self, page: _TabPage, field: QWidget) -> None:
        """A field to correct: its tab shown, scrolled down to it."""
        self._tabs.setCurrentWidget(page)
        field.setFocus()
        page.ensureWidgetVisible(field)

    def check_gmail(self) -> None:
        """« Vérifier »: Gmail opened in the browser on this account (in a thread: up to 20 s)."""
        address = self.gmail.text().strip().lower()
        if not EMAIL.fullmatch(address):
            self._show_gmail_result(False, tr("Adresse invalide."))
            return
        if not self.read_windows.isChecked():
            self._show_gmail_result(
                False,
                tr(
                    "La vérification lit la page de Gmail : cochez d'abord « Permettre à l'assistant de "
                    "lire le contenu des fenêtres » (en haut de cet onglet)."
                ),
            )
            return
        self.gmail_check.setEnabled(False)
        self.gmail_result.setText(
            _html(tr("Vérification… Gmail s'ouvre dans le navigateur s'il n'y est pas déjà."))
        )
        self.gmail_result.show()
        threading.Thread(target=self._gmail_worker, args=(address,), name="gmail-check", daemon=True).start()

    def _gmail_worker(self, address: str) -> None:
        import asyncio

        from orapheo import gmailweb

        try:
            result: tuple[bool, str] = (True, asyncio.run(gmailweb.signed_in(address)))
        except Exception as exc:
            text = str(exc) or type(exc).__name__
            if text == gmailweb.LOGIN:
                text = tr(
                    "Le navigateur n'est pas connecté à ce compte : connectez-vous à Gmail dans le "
                    "navigateur, puis vérifiez de nouveau."
                )
            result = (False, text)
        with contextlib.suppress(RuntimeError):  # the window closed meanwhile
            self._gmail_signals.done.emit(result)

    def _gmail_checked(self, result: tuple[bool, str]) -> None:
        self.gmail_check.setEnabled(True)
        ok, text = result
        if ok:
            text = (
                tr("Compte connecté dans le navigateur : {name}.").format(name=text)
                if text
                else tr("Gmail s'ouvre sur ce compte dans le navigateur.")
            )
        self._show_gmail_result(ok, text)

    def _show_gmail_result(self, ok: bool, text: str) -> None:
        self.gmail_result.setText(_marked(ok, text))
        self.gmail_result.show()

    # --- servers the user added, ours of the catalog (agent/trust.py, catalog.py) -----------

    def _servers_tab(self) -> QWidget:
        page = QWidget()
        self._catalog_frames: dict[str, QFrame] = {}  # catalog key -> its card (« Bureau »'s links)
        layout = QVBoxLayout(page)
        intro = QLabel(
            tr(
                "Logiciels que l'assistant pilote par leurs propres outils (leur serveur d'outils, MCP), "
                "plus sûrement que par leurs fenêtres. Chaque serveur est un programme d'un autre "
                "éditeur, qui agit avec vos droits : l'assistant ne le lance ou ne s'y connecte qu'avec "
                "votre accord, redemandé si sa commande ou ses outils changent."
            )
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self._trust = TrustStore()
        self.trust_decisions: dict[str, tuple[str, ServerSpec]] = {}  # name -> (decision, server)
        # the tools chosen in the window, for the servers the user added: name -> (offered, safe)
        self.tool_choices: dict[str, tuple[list[str], list[str]]] = {}
        self._catalog = [k for k in self._config.mcp.catalog if k in CATALOG_BY_KEY]
        # two scrolled lists under their fixed headings: the catalog, the servers added by hand
        layout.addWidget(self._section(
            tr("Catalogue de l'assistant"),
            tr("Des logiciels libres que l'assistant sait piloter. Ceux qui ne sont pas installés sur "
               "cet ordinateur sont grisés : installez-les pour qu'il s'en serve."),
        ))  # fmt: skip
        # each list: the names on the left, the card of the one clicked on the right
        self._catalog_list = _MasterDetail(360, "")
        layout.addWidget(self._catalog_list, 1)  # the room the window gives goes to the catalog
        layout.addSpacing(6)
        layout.addWidget(self._section(
            tr("Serveurs que vous avez ajoutés"),
            tr("Pour un logiciel que le catalogue ne connaît pas : collez le bloc JSON que donne la "
               "documentation de son serveur (bouton ci-dessous), ou écrivez-le dans la section "
               "[[mcp.servers]] du fichier de configuration."),
        ))  # fmt: skip
        self._own_list = _MasterDetail(220, tr("Aucun pour l'instant."))
        layout.addWidget(self._own_list)  # as tall as its card, 220 px at most
        paste = QPushButton(tr("Ajouter un serveur (bloc JSON)…"))
        paste.setAutoDefault(False)
        paste.setToolTip(
            tr(
                "Pour un serveur que le catalogue ne connaît pas : collez le bloc JSON que donne sa "
                "documentation (« mcpServers »…)."
            )
        )
        paste.clicked.connect(self._paste_server)
        row = QHBoxLayout()
        row.addWidget(paste)
        row.addStretch()
        layout.addLayout(row)
        layout.addSpacing(6)
        layout.addWidget(self._claude_code_box())
        self._fill_servers()
        return page

    def _claude_code_box(self) -> QWidget:
        """Work handed over to the user's own Claude Code (agent/delegate.py)."""
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        self.claude_code = QCheckBox(tr("Confier des travaux de programmation à Claude Code"))
        self.claude_code.setToolTip(
            tr(
                "« Demande à Claude de corriger ce bogue » : Claude Code, installé et connecté par vous, "
                "travaille en arrière-plan dans le dossier du projet, et l'assistant annonce la fin à voix "
                "haute. Les fichiers qu'il lit sont envoyés à Anthropic, et le travail compte dans votre "
                "forfait Claude. Chaque travail vous est demandé avant ; il ne fait ni commit ni push."
            )
        )
        self.claude_code_mode = _combo(list(CLAUDE_CODE_MODE_LABELS))
        self.claude_code_mode.setToolTip(
            tr(
                "Automatique : Claude Code juge lui-même chacune de ses actions et lance les commandes "
                "utiles (tests…). Fichiers seulement : il modifie les fichiers du projet, et ne lance que "
                "les commandes déjà autorisées dans ses propres réglages."
            )
        )
        row = QHBoxLayout()
        row.addWidget(self.claude_code)
        row.addWidget(self.claude_code_mode)
        row.addStretch()
        layout.addLayout(row)
        self.claude_code.toggled.connect(self.claude_code_mode.setEnabled)
        if not delegate.find_program():
            missing = QLabel(tr("Claude Code n'est pas installé sur cet ordinateur."))
            missing.setWordWrap(True)
            layout.addWidget(missing)
        return box

    def taken_server_names(self) -> set[str]:
        """Names a pasted server may not take: ours, the applications', those added."""
        from orapheo.agent.tasks import SERVER as TASKS

        names = {*self._config.mcp.builtin, "assistant", TASKS, delegate.SERVER, "agent", *CATALOG_BY_KEY}
        names |= {c.key for c in CONNECTORS}
        return names | {str(e.get("name", "")) for e in self._config.mcp.servers}

    def add_pasted(self, text: str, description: str = "") -> str:
        """Servers of a pasted JSON block added (saved with the window), each one's trust asked
        at once. What is wrong with the block, or ""."""
        try:
            cards, entries = self.parse_pasted(text)
        except PasteError as exc:
            return str(exc)
        if description.strip() and len(entries) == 1:
            entries[0]["description"] = description.strip()
        self._config.mcp.servers.extend(entries)
        self._fill_servers()
        for entry in entries:
            self._confirm_trust(spec_from_entry(entry))
        for server in cards:  # its card added instead, with the catalog's settings
            if server.key not in self._catalog:
                self._confirm_trust(catalog_spec(server), server)
        return ""

    def parse_pasted(self, text: str) -> tuple[list[CatalogServer], list[dict[str, Any]]]:
        """(catalog servers the block runs, the other servers it adds). A block giving a
        catalog's server (Symbolical's « symbolical mcp », as its documentation gives it) adds
        its card, whatever the name in the block. PasteError when the block is wrong."""
        entries = parse_servers(text, self.taken_server_names() - set(CATALOG_BY_KEY))
        cards = [card for card in map(catalog_card_of, entries) if card is not None]
        others = [e for e in entries if catalog_card_of(e) is None]
        for entry in others:
            if entry["name"] in CATALOG_BY_KEY:
                raise PasteError(f"Le nom « {entry['name']} » est déjà pris : changez-le dans le bloc collé.")
        return cards, others

    def _paste_server(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("Ajouter un serveur d'outils"))
        dialog.setMinimumWidth(640)
        layout = QVBoxLayout(dialog)
        intro = QLabel(
            tr(
                "Collez le bloc JSON que donne la documentation du serveur (« mcpServers »…) : un "
                "serveur lancé par une commande, ou joint à une adresse (« url » : http:// sur cet "
                "ordinateur seulement, sinon https://). Ses variables et en-têtes (clés d'API, jeton) "
                "sont gardés dans votre fichier de configuration, lisible par vous seul. Votre accord "
                "sera demandé avant tout lancement ou toute connexion."
            )
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        block = QPlainTextEdit()
        block.setPlaceholderText(
            '{\n  "mcpServers": {\n    "exemple": {\n      "command": "uvx",\n'
            '      "args": ["exemple-mcp"]\n    }\n  }\n}'
        )
        layout.addWidget(block)
        form = QFormLayout()
        what = QLineEdit()
        what.setPlaceholderText(tr("ex. : tableur Calc : lire et modifier les feuilles de calcul"))
        what.setToolTip(
            tr(
                "Une ligne dite à l'assistant pour qu'il sache quand s'en servir (sinon : « outils de "
                "l'application <nom> »)."
            )
        )
        form.addRow(tr("À quoi sert-il ?"), what)
        layout.addLayout(form)
        problem = QLabel()
        problem.setWordWrap(True)
        problem.setStyleSheet("color:#e8590c")
        problem.hide()
        layout.addWidget(problem)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(tr("Ajouter"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("Annuler"))
        layout.addWidget(buttons)

        def add() -> None:
            try:
                self.parse_pasted(block.toPlainText())
            except PasteError as exc:
                problem.setText(str(exc))
                problem.show()
                return
            dialog.accept()

        buttons.accepted.connect(add)
        buttons.rejected.connect(dialog.reject)
        if dialog.exec():
            self.add_pasted(block.toPlainText(), what.text())

    def _added_servers(self) -> list[tuple[ServerSpec, CatalogServer | None]]:
        specs: list[tuple[ServerSpec, CatalogServer | None]] = []
        for entry in self._config.mcp.servers:
            try:
                specs.append((spec_from_entry(entry), None))
            except KeyError:
                continue
        own = {s.name for s, _ in specs}
        return specs + [
            (catalog_spec(CATALOG_BY_KEY[k]), CATALOG_BY_KEY[k]) for k in self._catalog if k not in own
        ]

    def offered_servers(self) -> list[CatalogServer]:
        """Applications of the catalog installed, whose server is not added."""
        config = copy.copy(self._config)
        config.mcp = copy.copy(config.mcp)
        config.mcp.catalog = list(self._catalog)
        return catalog_offered(config, self._applications)

    def missing_servers(self) -> list[CatalogServer]:
        """Applications of the catalog not installed here (shown greyed)."""
        config = copy.copy(self._config)
        config.mcp = copy.copy(config.mcp)
        config.mcp.catalog = list(self._catalog)
        return catalog_missing(config, self._applications)

    def _fill_servers(self) -> None:
        """The whole catalog (added, installed, or greyed when not installed), then the
        servers the user added."""
        if not hasattr(self, "_catalog_list"):
            return  # the role choices of « Bureau » change before this tab exists
        self._catalog_list.clear()
        self._own_list.clear()
        added = self._added_servers()
        from_catalog = {server.key: (spec, server) for spec, server in added if server is not None}
        offers = {server.key for server in self.offered_servers()}
        missing = {server.key for server in self.missing_servers()}
        cards: list[tuple[str, str, QFrame, str]] = []  # (key, name, card, state)
        for server in CATALOG:
            if server.key in from_catalog:
                card = self._server_row(*from_catalog[server.key])
            elif server.key in offers:
                card = self._offer_row(server)
            elif server.key in missing:
                card = self._missing_row(server.name, tr(server.entry["description"]), tr(server.get_it))
            else:
                continue
            cards.append((server.key, server.name, *card))
        for connector in CONNECTORS:
            cards.append((connector.key, connector.name, *self._connector_row(connector)))
        # by name, those not installed last
        cards.sort(key=lambda c: (c[3] == "missing", c[1].casefold()))
        for card in cards:
            self._catalog_list.add(*card)
        self._catalog_list.done()
        self._catalog_frames = self._catalog_list.frames
        own = sorted(
            ((spec, server) for spec, server in added if server is None), key=lambda s: s[0].name.casefold()
        )
        for spec, server in own:
            self._own_list.add(spec.name, spec.name, *self._server_row(spec, server))
        self._own_list.done()
        for key, label in getattr(self, "app_status", {}).items():  # a server added: said in « Bureau »
            label.setText(self.role_status(key))

    @staticmethod
    def _section(title: str, text: str) -> QLabel:
        label = QLabel(f"<b>{_html(title)}</b><br>{_html(text)}")
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setWordWrap(True)
        return label

    def _missing_row(self, name: str, description: str, get_it: str) -> tuple[QFrame, str]:
        """An application of the catalog not installed: greyed, with where to get it."""
        what = description.split(" : ", 1)[-1]
        lines = [f"<b>{_html(name)}</b> — {_html(what)}", _html(tr("Pas installé sur cet ordinateur."))]
        if get_it:
            lines.append(_html(tr("Logiciel libre, à installer depuis {where}.").format(where=get_it)))
        frame, buttons = self._frame(lines)
        buttons.addStretch()
        frame.setEnabled(False)  # greyed
        return frame, "missing"

    def _connector_row(self, connector) -> tuple[QFrame, str]:
        """An application whose own tool server comes with it (WordCraft): chosen for its role
        in « Bureau » rather than added here."""
        app = next((a for a in self._applications if is_connector_app(connector, a)), None)
        if app is None:
            return self._missing_row(connector.name, tr(connector.what), tr(connector.get_it))
        combo = self.app_choices.get(connector.role)
        box = self.app_windows.get(connector.key)
        found = status_for(
            connector,
            combo.currentData() if combo else "",
            self._applications,
            window=box is not None and box.isChecked(),
        )
        lines = [f"<b>{_html(connector.name)}</b> — {_html(tr(connector.what))}"]
        if connector.origin:
            lines.append(_html(tr("Serveur d'outils : {origin}.").format(origin=tr(connector.origin))))
        chosen = found is not None and found[0]
        if found is not None:
            lines.append(self._colored(found[1], chosen))
        role = tr(ROLES_BY_KEY[connector.role].label).lower()
        if combo is not None and combo.currentData() == app.id:
            lines.append(_html(tr("Pour en changer : onglet « Bureau », {role}.").format(role=role)))
        frame, buttons = self._frame(lines)
        if combo is not None and combo.currentData() != app.id and combo.findData(app.id) >= 0:
            self._button(
                buttons,
                tr("Le choisir comme {role}").format(role=role),
                lambda: combo.setCurrentIndex(combo.findData(app.id)),
                tr("Les demandes de {role} et ses documents iront à {name}.").format(
                    role=role, name=connector.name
                ),
            )
        buttons.addStretch()
        return frame, "ok" if chosen else "todo"

    def server_state(self, spec: ServerSpec) -> tuple[str, bool]:
        """(what is shown of the user's approval, approved)."""
        decision = self.trust_decisions.get(spec.name, ("", spec))[0]
        if decision in ("approve", "add"):
            return tr("✔ approuvé (à l'enregistrement)"), True
        if decision == "refuse":
            return tr("refusé (à l'enregistrement) : ni lancé, ni proposé"), False
        if decision == "forget":
            return tr("accord retiré (à l'enregistrement)"), False
        if decision == "delete":
            return tr("supprimé (à l'enregistrement)"), False
        why = self._trust.blocked(spec)
        if not why:
            date = str(self._trust.record(spec.name).get("approved", ""))[:10]
            return (tr("✔ approuvé le {date}").format(date=date) if date else tr("✔ approuvé")), True
        if why == REFUSED:
            return tr("refusé : ni lancé, ni proposé"), False
        if why == NEW:
            return tr("en attente de votre accord : pas lancé"), False
        return tr("en attente de votre accord : {why}").format(why=tr(why)), False

    def _frame(self, lines: list[str]) -> tuple[QFrame, QHBoxLayout]:
        frame = QFrame()
        frame.setFrameShape(QFrame.Shape.StyledPanel)
        column = QVBoxLayout(frame)
        label = QLabel("<br>".join(lines))
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        column.addWidget(label)
        buttons = QHBoxLayout()
        column.addLayout(buttons)
        return frame, buttons

    @staticmethod
    def _button(buttons: QHBoxLayout, text: str, action: Callable[[], None], tip: str = "") -> None:
        button = QPushButton(text)
        button.setAutoDefault(False)
        if tip:
            button.setToolTip(tip)
        button.clicked.connect(lambda _=False: action())
        buttons.addWidget(button)

    @staticmethod
    def _colored(text: str, ok: bool) -> str:
        return f"<span style='color:{'#2f9e44' if ok else '#e8590c'}'>{_html(text)}</span>"

    def _server_row(self, spec: ServerSpec, server: CatalogServer | None) -> tuple[QFrame, str]:
        state, approved = self.server_state(spec)
        lines = [f"<b>{_html(spec.name)}</b>" + (f" — {_html(spec.description)}" if spec.description else "")]
        if server is not None:
            lines.append(
                tr("Du catalogue de l'assistant : {origin}").format(origin=_html(catalog_text(server.origin)))
            )
        lines.append(f"<code>{_html(server_line(spec))}</code>")
        if spec.env:
            lines.append(tr("Variables : ") + _html(", ".join(sorted(spec.env))))
        if spec.headers:
            lines.append(tr("En-têtes : ") + _html(", ".join(sorted(spec.headers))))
        lines.append(self._colored(state, approved))
        decision = self.trust_decisions.get(spec.name, ("", spec))[0]
        choosing = server is None and approved and decision not in ("delete", "forget")
        tools = self.tool_table(spec) if choosing else []
        if tools:
            offered = sum(1 for t in tools if t[3])
            safe = sum(1 for t in tools if t[3] and t[4])
            text = tr("Outils : {offered} proposés sur {count}").format(offered=offered, count=len(tools))
            if safe:
                text += tr(", dont {safe} en lecture seule (appelés sans confirmation)").format(safe=safe)
            if spec.name in self.tool_choices:
                text += tr(" (à l'enregistrement)")
            lines.append(_html(text + "."))
        elif choosing:
            lines.append(
                _html(tr("Ses outils seront listés ici après son premier lancement, pour les choisir."))
            )
        plugin_ready = True
        if server is not None:
            lines += self._chosen_line(server)
            plugin_ready, plugin = plugin_state(server)
            if plugin:
                lines.append(self._colored(plugin, plugin_ready))
            if approved and plugin_ready and server.ready:
                lines.append(_html(tr("À faire : {what}.").format(what=catalog_text(server.ready))))
        frame, buttons = self._frame(lines)
        if tools:
            self._button(
                buttons,
                tr("Choisir ses outils…"),
                lambda: self._choose_tools(spec),
                tr("Ceux que l'assistant peut utiliser, et ceux qui ne font que lire (sans confirmation)."),
            )
        if decision:
            self._button(buttons, tr("Annuler ce choix"), lambda: self._undo(spec.name))
        elif server is not None:  # of the catalog: added or taken away
            if not approved:
                self._button(buttons, tr("J'ai confiance…"), lambda: self._confirm_trust(spec, server))
            if not plugin_ready and can_install(server):
                self._button(buttons, catalog_text(server.install_label), lambda: self._install(server))
            self._button(buttons, tr("Retirer"), lambda: self._decide(spec.name, ("remove", spec)))
        elif approved:
            self._button(buttons, tr("Retirer mon accord"), lambda: self._decide(spec.name, ("forget", spec)))
        else:
            self._button(buttons, tr("J'ai confiance…"), lambda: self._confirm_trust(spec))
            if self._trust.blocked(spec) != REFUSED:
                self._button(
                    buttons,
                    tr("Refuser"),
                    lambda: self._decide(spec.name, ("refuse", spec)),
                    tr("Ni lancé ni proposé, et plus signalé ; l'accord reste possible ici."),
                )
        if server is None and not decision:
            self._button(
                buttons,
                tr("Supprimer"),
                lambda: self._decide(spec.name, ("delete", spec)),
                tr("Retiré du fichier de configuration (à l'enregistrement), votre accord oublié."),
            )
        buttons.addStretch()
        if decision in ("remove", "delete", "forget", "refuse"):
            return frame, "off"
        return frame, "ok" if approved and plugin_ready else "todo"

    def _offer_row(self, server: CatalogServer) -> tuple[QFrame, str]:
        spec = catalog_spec(server)
        refused = self.trust_decisions.get(server.key, ("", spec))[0] == "refuse" or (
            server.key not in self.trust_decisions and self._trust.blocked(spec) == REFUSED
        )
        lines = [
            tr(
                "<b>{name}</b> est installé : l'assistant peut le piloter par ses propres outils ({what})."
            ).format(name=_html(server.name), what=_html(tr(spec.description).split(" : ", 1)[-1])),
            tr("Serveur d'outils : {origin} ; un programme à part, pas fourni avec l'assistant.").format(
                origin=_html(catalog_text(server.origin))
            ),
        ]
        lines += self._chosen_line(server)
        ready, plugin = plugin_state(server)
        if plugin:
            lines.append(self._colored(plugin, ready))
        if refused:
            lines.append(_html(tr("Pas proposé à l'assistant.")))
        frame, buttons = self._frame(lines)
        if server.key in self.trust_decisions:
            self._button(buttons, tr("Annuler ce choix"), lambda: self._undo(server.key))
        else:
            self._button(buttons, tr("Ajouter…"), lambda: self._confirm_trust(spec, server))
            if not refused:
                self._button(
                    buttons,
                    tr("Ne pas proposer"),
                    lambda: self._decide(server.key, ("refuse", spec)),
                    tr("L'assistant ne dira plus qu'il peut être ajouté ; l'ajout reste possible ici."),
                )
        buttons.addStretch()
        return frame, "off" if refused else "todo"

    def _decide(self, name: str, decision: tuple[str, ServerSpec]) -> None:
        self.trust_decisions[name] = decision
        if decision[0] == "add" and name not in self._catalog:
            self._catalog.append(name)
        elif decision[0] == "remove" and name in self._catalog:
            self._catalog.remove(name)
        self._fill_servers()

    def _undo(self, name: str) -> None:
        decision, _ = self.trust_decisions.pop(name, ("", None))
        if decision == "add" and name in self._catalog:
            self._catalog.remove(name)
        elif decision == "remove" and name not in self._catalog:
            self._catalog.append(name)
        self._fill_servers()

    def trust_question(self, spec: ServerSpec, server: CatalogServer | None = None) -> tuple[str, str]:
        """The confirmation asked: (text, details: the tools changed and what they now say)."""
        why = self._trust.blocked(spec)
        if spec.url:
            text = tr(
                "L'assistant se connectera au serveur de cette adresse :\n\n    {url}\n\n"
                "C'est un programme déjà lancé (souvent par une application, comme une extension), "
                "qui reçoit ce que l'assistant lui demande et peut agir avec les droits de celui qui "
                "l'a lancé. N'acceptez que si vous savez d'où il vient et que vous lui faites "
                "confiance.\n\n"
                "Votre accord vaut pour tous ses outils. Ceux qui peuvent modifier quelque chose "
                "restent confirmés selon vos autorisations, et les fichiers qu'il remplace sont "
                "gardés. Si son adresse ou ses outils changent, votre accord sera redemandé."
            ).format(url=spec.url)
        else:
            text = tr(
                "L'assistant lancera ce programme avec vos droits :\n\n"
                "    {command}\n\n"
                "Un programme lancé ainsi peut lire et modifier vos fichiers et utiliser le réseau, "
                "avant même que l'assistant se serve de ses outils. N'acceptez que si vous savez "
                "d'où il vient et que vous lui faites confiance.\n\n"
                "Votre accord vaut pour tous ses outils. Ceux qui peuvent modifier quelque chose "
                "restent confirmés selon vos autorisations, et les fichiers qu'il remplace sont "
                "gardés. Si sa commande ou ses outils changent, votre accord sera redemandé."
            ).format(command=command_line(spec.command, spec.args))
        if server is not None:
            text = (
                tr(
                    "Ajouter les outils de {name}, du catalogue de l'assistant : {origin}. "
                    "Essayé avec l'assistant dans cette version, ce programme n'est pas fourni avec lui.\n\n"
                ).format(name=server.name, origin=catalog_text(server.origin))
                + text
            )
            if not plugin_state(server)[0] and server.install_note:
                text += f"\n\n{catalog_text(server.install_note)}"
            if server.warning:
                text += f"\n\n{catalog_text(server.warning)}"
        details = ""
        adding = server is not None and spec.name not in self._catalog  # not the same server
        if why == COMMAND_CHANGED and not adding:
            changed = tr("Son adresse a changé") if spec.url else tr("Sa commande a changé")
            text = changed + tr(" depuis votre accord.") + "\n\n" + text
        changes, shown = self._trust.changes(spec.name)
        if changes and not adding:
            text = (
                tr(
                    "Ses outils ont changé depuis votre accord ({changes}) : une mise à "
                    "jour, ou un programme qui change ce qu'il dit à l'assistant. Ce que disent ces "
                    "outils est dans les détails.\n\n"
                ).format(changes=changes_text(changes))
                + text
            )
            details = "\n\n".join(f"{name} :\n{desc}" for name, desc in shown.items())
        return text, details

    def _confirm_trust(self, spec: ServerSpec, server: CatalogServer | None = None) -> None:
        if not self.ask_trust(spec, server):
            return
        if server is None:
            self._decide(spec.name, ("approve", spec))
            return
        if not plugin_state(server)[0] and can_install(server) and not self._install(server):
            return
        self._decide(spec.name, ("add" if spec.name not in self._catalog else "approve", spec))

    def ask_trust(self, spec: ServerSpec, server: CatalogServer | None = None) -> bool:
        text, details = self.trust_question(spec, server)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(tr("Faire confiance à « {name} » ?").format(name=spec.name))
        box.setText(text)
        if details:
            box.setDetailedText(details)
        yes = box.addButton(tr("J'ai confiance"), QMessageBox.ButtonRole.AcceptRole)
        cancel = box.addButton(tr("Annuler"), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel)
        box.exec()
        return box.clickedButton() is yes

    def _install(self, server: CatalogServer) -> bool:
        """The part running inside the application (GIMP's plugin, LibreOffice's extension),
        installed now: the user sees at once whether it worked."""
        from PySide6.QtGui import QCursor
        from PySide6.QtWidgets import QApplication

        QApplication.setOverrideCursor(QCursor(Qt.CursorShape.WaitCursor))
        try:
            install_plugin(server)
        except RuntimeError as exc:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(
                self, server.name, f"{catalog_text(server.install_failed, server.name)} : {exc}"
            )
            return False
        QApplication.restoreOverrideCursor()
        self._fill_servers()
        return True

    def apply_trust(self) -> None:
        """The approvals decided in the window (once it is saved), then the tools chosen."""
        for name, (decision, spec) in self.trust_decisions.items():
            if decision in ("approve", "add"):
                self._trust.approve(spec)
            elif decision == "refuse":
                self._trust.refuse(name)
            elif decision in ("forget", "remove", "delete"):
                self._trust.forget(name)
        for name, (offered, _) in self.tool_choices.items():
            if self.trust_decisions.get(name, ("",))[0] not in ("forget", "delete"):
                self._trust.choose(name, offered)
        self.trust_decisions.clear()
        self.tool_choices.clear()

    # --- the tools of a server the user added -------------------------------------------------

    def tool_table(self, spec: ServerSpec) -> list[tuple[str, str, str, bool, bool]]:
        """Its tools as listed at its last start: (name, description, what it says of itself,
        offered, read-only), as chosen in the window or in its configuration; [] before."""
        listing = self._trust.listing(spec.name)
        chosen = self.tool_choices.get(spec.name)
        rows = []
        for name, entry in listing.items():
            if chosen is not None:
                offered, safe = name in chosen[0], name in chosen[1]
            else:
                offered = name not in spec.hidden_tools and (not spec.only_tools or name in spec.only_tools)
                safe = name in spec.safe_tools
            rows.append((name, str(entry.get("description", "")), str(entry.get("says", "")), offered, safe))
        return rows

    def set_tools(self, name: str, offered: list[str], safe: list[str]) -> None:
        """The tools chosen for a server the user added (written at the window's saving); only
        an offered tool can be read-only."""
        self.tool_choices[name] = (list(offered), [t for t in safe if t in offered])
        self._fill_servers()

    def _chosen_entry(self, entry: dict[str, Any]) -> dict[str, Any]:
        """A server's configuration with the tools chosen in the window: ``tools`` left out when
        all are offered (a tool it adds later is then asked about as new)."""
        name = str(entry.get("name", ""))
        if name not in self.tool_choices:
            return entry
        offered, safe = self.tool_choices[name]
        listed = list(self._trust.listing(name))
        if not listed:  # trust withdrawn meanwhile: kept as it was
            return entry
        entry = dict(entry)
        if set(listed) <= set(offered):
            entry.pop("tools", None)
        else:
            entry["tools"] = [t for t in listed if t in offered]
        hidden = [t for t in entry.get("hidden_tools", []) if t not in offered]
        entry.pop("hidden_tools", None)
        if hidden:
            entry["hidden_tools"] = hidden
        entry.pop("safe_tools", None)
        if safe:
            entry["safe_tools"] = [t for t in listed if t in safe]
        return entry

    def _choose_tools(self, spec: ServerSpec) -> None:
        rows = self.tool_table(spec)
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("Outils de « {name} »").format(name=spec.name))
        dialog.setMinimumSize(760, 520)
        layout = QVBoxLayout(dialog)
        intro = QLabel(
            tr(
                "« Proposé » : l'assistant peut s'en servir. « Lecture seule » : appelé sans vous demander "
                "confirmation ; ne le cochez que pour un outil qui ne modifie rien (lire, lister, "
                "regarder). Ce que le serveur dit de ses outils est indiqué, mais l'assistant ne le croit "
                "pas sur parole : un outil non coché « lecture seule » reste confirmé selon vos "
                "autorisations, et les fichiers qu'il remplace sont gardés."
            )
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        table = QTableWidget(len(rows), 5)
        table.setHorizontalHeaderLabels(
            [tr("Proposé"), tr("Lecture seule"), tr("Outil"), tr("Selon lui"), tr("Ce qu'il fait")]
        )
        table.verticalHeader().hide()
        checkable = Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled
        for i, (name, description, says, offered, safe) in enumerate(rows):
            for column, checked in ((0, offered), (1, safe)):
                item = QTableWidgetItem()
                item.setFlags(checkable)
                item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
                table.setItem(i, column, item)
            for column, text in ((2, name), (3, says), (4, " ".join(description.split()))):
                item = QTableWidgetItem(text)
                item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                if column == 4:
                    item.setToolTip(description)
                table.setItem(i, column, item)
        header = table.horizontalHeader()
        for column in range(4):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(table)
        row = QHBoxLayout()
        everything = (
            (tr("Tout proposer"), Qt.CheckState.Checked),
            (tr("Ne rien proposer"), Qt.CheckState.Unchecked),
        )
        for text, state in everything:
            button = QPushButton(text)
            button.setAutoDefault(False)
            button.clicked.connect(
                lambda _=False, state=state: [table.item(i, 0).setCheckState(state) for i in range(len(rows))]
            )
            row.addWidget(button)
        row.addStretch()
        layout.addLayout(row)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("Annuler"))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if not dialog.exec():
            return

        def checked(column: int) -> list[str]:
            on = Qt.CheckState.Checked
            return [rows[i][0] for i in range(len(rows)) if table.item(i, column).checkState() == on]

        self.set_tools(spec.name, checked(0), checked(1))

    def _role_combo(self, role) -> QComboBox:
        installed = {a.id: a.name for a in self._applications}
        recommended = recommended_installed(role, set(installed))
        system_id = self._system_default(role.mime)
        system_name = installed.get(system_id or "", tr("aucune"))
        combo = QComboBox()
        if recommended:
            combo.addItem(tr("{name} (recommandée)").format(name=installed[recommended]), "")
        elif os.name == "nt":
            combo.addItem(tr("{name}, par défaut").format(name=system_name), "")
        else:
            combo.addItem(
                tr("{name}, par défaut — recommandée : {other}, non installée").format(
                    name=system_name, other=tr(role.install)
                ),
                "",
            )
        combo.addItem(tr("Application par défaut du système ({name})").format(name=system_name), SYSTEM)
        others = sorted(
            (
                a
                for a in self._applications
                # Windows: no categories, every application of the Start menu; an application
                # driven for this role by its own tools whatever its launcher says (MailCraft's:
                # « Graphics »)
                if (role.category in a.categories or os.name == "nt" or self._role_driven(role.key, a))
                and a.id != recommended
            ),
            key=lambda a: a.name.casefold(),
        )
        if role.key == "mail":  # not an application: Gmail in the browser chosen above
            combo.addItem(tr("Gmail (dans le navigateur)"), GMAIL)
        for app in others:
            driven = any(
                c.role == role.key and is_connector_app(c, app) for c in CONNECTORS
            ) or self._role_driven(role.key, app)
            combo.addItem(
                tr("{name} — piloté par ses propres outils").format(name=app.name) if driven else app.name,
                app.id,
            )
        return combo

    def chosen_app(self, role_key: str) -> App | None:
        """The application answering this role with the choice shown (None: none, or Gmail)."""
        role = ROLES_BY_KEY[role_key]
        data = self.app_choices[role_key].currentData()
        if data == GMAIL:
            return None
        installed = {a.id for a in self._applications}
        app_id = chosen_app(
            role, {role_key: data} if data else {}, installed, lambda: self._system_default(role.mime)
        )
        return next((a for a in self._applications if a.id == app_id), None)

    def role_status(self, role_key: str) -> str:
        """What the assistant does with the application chosen for this role (rich text): reads
        its windows, drives it through its own tools (a link to its card), only launches it."""
        role = ROLES_BY_KEY[role_key]
        lines: list[str] = []

        def say(ok: bool, text: str, link: tuple[str, str] | None = None) -> None:
            mark = "<span style='color:#2f9e44'>✔</span>" if ok else "<span style='color:#e8590c'>•</span>"
            more = f" <a href='{link[0]}'>{_html(link[1])}</a>" if link else ""
            lines.append(f"{mark} {_html(text)}{more}")

        if self.app_choices[role_key].currentData() == GMAIL:
            browser = self.chosen_app("browser")
            say(
                True,
                tr(
                    "L'assistant lit, envoie et répond aux mails dans Gmail, ouvert dans le navigateur "
                    "({browser}) ; « ouvre la messagerie » ouvre Gmail."
                ).format(browser=browser.name if browser else tr("aucun")),
            )
            return "<br>".join(lines)
        app = self.chosen_app(role_key)
        linux = os.name != "nt"
        if app is None:
            text = tr("Aucune application pour cet usage.")
            if linux:
                text += " " + tr("Recommandée : {name}, à installer.").format(name=tr(role.install))
            say(False, text)
            for connector in CONNECTORS:  # « WordCraft est installé : choisissez-le… »
                if connector.role == role_key and (found := status_for(connector, "", self._applications)):
                    say(*found)
            return "<br>".join(lines)
        readable = app.id in role.recommended
        if readable:
            say(True, tr("L'assistant lit ses fenêtres et agit dedans."))
        driven = False  # by its own tools, or offered them
        added = False  # its own tools added: another application's are not suggested
        for server in CATALOG:
            if role_key in server.roles and is_catalog_app(server, app):
                driven = True
                added = added or server.key in {spec.name for spec, _ in self._added_servers()}
                say(*self._catalog_status(server, app))
        for connector in CONNECTORS:
            if connector.role != role_key:
                continue
            box = self.app_windows.get(connector.key) if hasattr(self, "app_windows") else None
            found = status_for(
                connector, app.id, self._applications, window=box is not None and box.isChecked()
            )
            if found is not None and (found[0] or not added):  # « choisissez WordCraft… »: not then
                driven = driven or found[0]
                say(*found)
        if role_key == "mail" and driven:
            pass  # its own tools read and send (MailCraft): said above
        elif role_key == "mail":
            if readable or "thunderbird" in normalize(app.name):
                say(True, tr("Il lit, envoie et répond aux mails avec Thunderbird."))
            else:
                say(
                    False,
                    tr(
                        "L'assistant ne lit et n'envoie les mails qu'avec Thunderbird ou Gmail : "
                        "{name} sera seulement lancée."
                    ).format(name=app.name),
                )
        elif linux and not readable and not driven:
            text = tr("{name} : l'assistant la lance, mais ne lit peut-être pas ses fenêtres.").format(
                name=app.name
            )
            if recommended_installed(role, {a.id for a in self._applications}) is None:
                text += " " + tr("Recommandée : {name}, à installer.").format(name=tr(role.install))
            say(False, text)
        return "<br>".join(lines)

    @staticmethod
    def _role_driven(role_key: str, app: App) -> bool:
        """``app`` has its own tools for this role in the catalog (MailCraft for mail)."""
        return any(role_key in server.roles and is_catalog_app(server, app) for server in CATALOG)

    def _catalog_status(self, server: CatalogServer, app: App) -> tuple[bool, str, tuple[str, str]]:
        """(driven, what is said, its card's link) for an application of the catalog chosen."""
        link = f"catalog:{server.key}"
        added = {spec.name for spec, _ in self._added_servers()}
        if server.key in added:
            if not self.server_state(catalog_spec(server))[1]:
                return (
                    False,
                    tr("Les outils de {name} sont ajoutés, en attente de votre accord.").format(
                        name=server.name
                    ),
                    (link, tr("Voir")),
                )
            ready, plugin = plugin_state(server, app=app)  # VS Code: its extension, not VSCodium's
            if not ready:
                return (
                    False,
                    tr("Les outils de {name} sont ajoutés, mais : {plugin}.").format(
                        name=server.name, plugin=plugin
                    ),
                    (link, tr("Voir")),
                )
            return (
                True,
                tr("{name} est piloté par ses propres outils.").format(name=server.name),
                (link, tr("Voir")),
            )
        return (
            False,
            tr("{name} a ses propres outils pour l'assistant, qui le piloterait plus sûrement.").format(
                name=server.name
            ),
            (link, tr("Les ajouter…")),
        )

    def show_catalog_card(self, link: str) -> None:
        """« Applications pilotées » shown on the card of a catalog's application (``catalog:<key>``)."""
        key = link.removeprefix("catalog:")
        self._tabs.setCurrentWidget(self._servers_page)
        frame = self._catalog_frames.get(key)
        if frame is None:
            return
        self._catalog_list.select(key)
        frame.setObjectName("shown-card")  # the card only, not its labels (QFrames too)
        frame.setStyleSheet("QFrame#shown-card { border: 2px solid #4dabf7; border-radius: 4px; }")

        def unmark() -> None:
            with contextlib.suppress(RuntimeError):  # rebuilt meanwhile
                frame.setStyleSheet("")

        QTimer.singleShot(2500, unmark)

    def _chosen_roles(self, server: CatalogServer) -> list[str]:
        """The roles of « Bureau » whose chosen application is this one of the catalog."""
        roles = []
        for role in ROLES:
            app = self.chosen_app(role.key) if role.key in getattr(self, "app_choices", {}) else None
            if app is not None and role.key in server.roles and is_catalog_app(server, app):
                roles.append(tr(role.label).lower())
        return roles

    def _chosen_line(self, server: CatalogServer) -> list[str]:
        roles = self._chosen_roles(server)
        if not roles:
            return []
        return [_html(tr("Choisi dans l'onglet « Bureau » : {roles}.").format(roles=", ".join(roles)))]

    def _update_connectors(self) -> None:
        """Under each choice, what the assistant does with it; the Gmail account's line shown
        when Gmail is chosen; the cards of « Applications pilotées » that say so too."""
        for connector in CONNECTORS:
            box = getattr(self, "app_windows", {}).get(connector.key)
            if box is not None:
                found = status_for(
                    connector, self.app_choices[connector.role].currentData() or "", self._applications
                )
                box.setVisible(found is not None and found[0])
        self._apps_form.setRowVisible(self._gmail_box_widget, self.gmail_chosen())
        self._fill_servers()  # their lines in « Applications pilotées », then those under the choices

    def _system_default(self, mime: str) -> str | None:
        if self._system_defaults is not None:
            return self._system_defaults.get(mime)
        return default_app_id(mime)

    def _update_desktop_widgets(self) -> None:
        on = self.read_windows.isChecked()
        for widget in (self.confirm_reading, self.hide_tabs, self.buttons_only):
            widget.setEnabled(on)
        self.never_read.setEnabled(on or self.window_context.isChecked())  # titles left out too

    def add_profile(self, model: str, profile: dict, *, edit: bool = False) -> int:
        """Add a row; the profile's other settings (categories, tools) are kept with it."""
        row = self.profiles.rowCount()
        self.profiles.insertRow(row)
        name = QTableWidgetItem(model)
        name.setData(Qt.ItemDataRole.UserRole, dict(profile))
        if model in BUILTIN_PROFILES:
            name.setFlags(name.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.profiles.setItem(row, 0, name)
        for col, key, fallback in ((1, "safe", self.perm_safe), (2, "risky", self.perm_risky)):
            combo = _combo(list(PERMISSION_LEVELS))
            _select(combo, profile.get(key, fallback.currentData()))
            self.profiles.setCellWidget(row, col, combo)
            combo.currentIndexChanged.connect(self._update_fallback_note)
        self._update_fallback_note()
        if edit:
            self.profiles.setCurrentCell(row, 0)
            self.profiles.editItem(name)
        return row

    def _remove_profile(self) -> None:
        row = self.profiles.currentRow()
        if row >= 0 and self.profiles.item(row, 0).text() not in BUILTIN_PROFILES:
            self.profiles.removeRow(row)
            self._update_fallback_note()

    def _update_profile_buttons(self) -> None:
        row = self.profiles.currentRow()
        removable = row >= 0 and self.profiles.item(row, 0).text().strip() not in BUILTIN_PROFILES
        self.remove_profile_button.setEnabled(removable)

    def _profiles_result(self) -> dict[str, dict]:
        globals_ = {"safe": self.perm_safe.currentData(), "risky": self.perm_risky.currentData()}
        result = {}
        for row in range(self.profiles.rowCount()):
            item = self.profiles.item(row, 0)
            model = item.text().strip()
            if not model:
                continue
            original = item.data(Qt.ItemDataRole.UserRole) or {}
            profile = {k: v for k, v in original.items() if k not in ("safe", "risky")}
            for col, key in ((1, "safe"), (2, "risky")):
                value = self.profiles.cellWidget(row, col).currentData()
                if key in original or value != globals_[key]:  # unset and equal: keep following the global
                    profile[key] = value
            result[model] = profile
        return result

    # --- config <-> widgets --------------------------------------------------------------

    def _load(self, c: Config) -> None:
        _select(self.language, c.language)
        (self.punct_dictee if c.dictation.punctuation == "dictee" else self.punct_auto).setChecked(True)
        self.nonbreaking.setChecked(c.dictation.nonbreaking_spaces)
        self.apostrophe.setChecked(c.dictation.typographic_apostrophe)
        _select(self.translate_to, c.dictation.translate_to)
        self.vocabulary.setPlainText("\n".join(c.dictation.vocabulary))
        self.replacements.setPlainText("\n".join(c.dictation.replacements))

        self.update_check.setChecked(c.update.check)

        _select(self.engine, c.stt.engine)
        _select(self.model, c.stt.model)
        _select(self.device, c.stt.device)
        self.api_base_url.setText(c.stt.api_base_url)
        self.api_model.setText(c.stt.api_model)

        _select(self.microphone, c.audio.input_device)
        self.keep_mic_open.setChecked(c.audio.keep_open)
        _select(self.hotkey, c.hotkey.dictation_key)
        _select(self.command_key, c.hotkey.command_key)
        self.min_hold.setValue(c.hotkey.min_hold_s)
        self.wake_enabled.setChecked(c.wake.enabled)
        self.wake_name.setText(c.wake.name)
        self.wake_end_finished.setValue(c.wake.end_finished_s)
        self.wake_end_unfinished.setValue(c.wake.end_unfinished_s)
        self.wake_follow_up.setValue(round(c.wake.follow_up_s))
        self.wake_tone.setChecked(c.wake.wake_tone)
        self.wake_bare.setChecked(c.wake.bare_commands == "on")
        for keys, field in self.bare_phrases.items():
            phrases = c.wake.bare_phrases.get(keys) or []
            field.setText(phrases if isinstance(phrases, str) else ", ".join(phrases))
        self._update_bare_widgets()
        self._update_voice_status()
        for widget in (
            self.wake_name, self.wake_end_finished, self.wake_end_unfinished, self.wake_follow_up,
            self.voice_record, self.wake_tone, self.wake_bare,
        ):  # fmt: skip
            widget.setEnabled(c.wake.enabled)

        self.llm_api_base_url.setText(c.llm.api_base_url)
        self.llm_models.setPlainText("\n".join(c.llm.models))
        self.llm_eu.setChecked(c.llm.eu_servers)
        self.max_turns.setValue(c.llm.max_turns)
        self.context_exchanges.setValue(c.llm.context_exchanges)
        self.context_minutes.setValue(round(c.llm.context_minutes))
        self.speech.setChecked(c.tts.enabled)
        _select(self.voice, c.tts.voice)
        self.azure_region.setText(c.tts.azure_region)
        self._update_voice_widgets()
        self.filler_delay.setValue(round(c.tts.filler_delay_s))
        self.filler_delay.setEnabled(c.tts.enabled)
        _select(self.perm_safe, c.permissions.safe)
        _select(self.perm_risky, c.permissions.risky)
        for model, profile in c.permissions.models.items():
            self.add_profile(model, profile)
        self.read_windows.setChecked(c.desktop.read_windows)
        self.confirm_reading.setChecked(c.permissions.tools.get("read_window", "allow") != "allow")
        self.confirm_clipboard.setChecked(c.permissions.tools.get("get_clipboard", "allow") != "allow")
        self.confirm_power.setChecked(c.permissions.tools.get("power_action", "allow") != "allow")
        self.confirm_stop.setChecked(c.permissions.tools.get("signal_process", "allow") != "allow")
        self.confirm_irreversible.setChecked(c.permissions.confirm_irreversible)
        self.claude_code.setChecked(c.claude_code.enabled)
        _select(self.claude_code_mode, c.claude_code.mode)
        self.claude_code_mode.setEnabled(c.claude_code.enabled)
        self._update_fallback_note()
        self.hide_tabs.setChecked(c.desktop.hide_background_tabs)
        self.window_context.setChecked(c.desktop.window_context)
        self.tidy_up.setChecked(c.desktop.tidy_up)
        self.show_activity.setChecked(c.desktop.show_activity)
        self.never_read.setText(", ".join(c.desktop.never_read))
        self.buttons_only.setText(", ".join(c.desktop.buttons_only))
        for key, combo in self.app_choices.items():
            gmail = key == "mail" and bool(c.desktop.gmail.strip())  # the address chooses Gmail
            _select(combo, GMAIL if gmail else c.desktop.apps.get(key, ""))
        for key, box in self.app_windows.items():
            box.setChecked(key in c.desktop.app_windows)
        self.gmail.setText(c.desktop.gmail)
        self._update_desktop_widgets()
        self._update_connectors()
        self._update_engine_page()
        self._update_language_note()

    def result_config(self) -> Config:
        c = copy.deepcopy(self._config)
        c.language = self.language.currentData()
        d = c.dictation
        d.punctuation = "dictee" if self.punct_dictee.isChecked() else "auto"
        d.nonbreaking_spaces = self.nonbreaking.isChecked()
        d.typographic_apostrophe = self.apostrophe.isChecked()
        d.translate_to = self.translate_to.currentData() or ""
        d.vocabulary = [t.strip() for t in self.vocabulary.toPlainText().splitlines() if t.strip()]
        d.replacements = [t.strip() for t in self.replacements.toPlainText().splitlines() if t.strip()]

        c.update.check = self.update_check.isChecked()

        c.stt.engine = self.engine.currentData()
        c.stt.model = self.model.currentData()
        c.stt.device = self.device.currentData()
        c.stt.api_base_url = self.api_base_url.text().strip()
        c.stt.api_model = self.api_model.text().strip()

        c.audio.input_device = self.microphone.currentData()
        c.audio.keep_open = self.keep_mic_open.isChecked()
        c.hotkey.dictation_key = self.hotkey.currentData()
        c.hotkey.command_key = self.command_key.currentData()
        c.hotkey.min_hold_s = round(self.min_hold.value(), 1)
        c.wake.enabled = self.wake_enabled.isChecked()
        c.wake.name = " ".join(self.wake_name.text().split()) or c.wake.name
        c.wake.wake_tone = self.wake_tone.isChecked()
        if self.wake_bare.isChecked():
            c.wake.bare_commands = "on"
        elif c.wake.bare_commands == "on":  # ("observe", for measurements, kept)
            c.wake.bare_commands = "off"
        c.wake.bare_phrases = {**c.wake.bare_phrases, **self._bare_result()}
        c.wake.end_finished_s = round(self.wake_end_finished.value(), 1)
        c.wake.end_unfinished_s = max(c.wake.end_finished_s, round(self.wake_end_unfinished.value(), 1))
        # One cue doubts: in between (kept when it already is)
        if not c.wake.end_finished_s <= c.wake.end_doubt_s <= c.wake.end_unfinished_s:
            c.wake.end_doubt_s = round((c.wake.end_finished_s + c.wake.end_unfinished_s) / 2, 1)
        if self.wake_follow_up.value() != round(c.wake.follow_up_s):  # keeps a fractional value
            c.wake.follow_up_s = float(self.wake_follow_up.value())

        c.llm.api_base_url = self.llm_api_base_url.text().strip()
        c.llm.models = [m.strip() for m in self.llm_models.toPlainText().splitlines() if m.strip()]
        c.llm.eu_servers = self.llm_eu.isChecked()
        c.llm.max_turns = self.max_turns.value()
        c.llm.context_exchanges = self.context_exchanges.value()
        c.llm.context_minutes = float(self.context_minutes.value())
        c.tts.enabled = self.speech.isChecked()
        c.tts.voice = self.voice.currentData()
        c.tts.azure_region = self.azure_region.text().strip().lower()
        if self.filler_delay.value() != round(c.tts.filler_delay_s):  # keeps a fractional value
            c.tts.filler_delay_s = float(self.filler_delay.value())
        c.permissions.safe = self.perm_safe.currentData()
        c.permissions.risky = self.perm_risky.currentData()
        c.permissions.models = self._profiles_result()
        c.desktop.read_windows = self.read_windows.isChecked()
        c.permissions.tools = dict(c.permissions.tools)
        c.permissions.tools["read_window"] = "confirm" if self.confirm_reading.isChecked() else "allow"
        c.permissions.tools["get_clipboard"] = "confirm" if self.confirm_clipboard.isChecked() else "allow"
        c.permissions.tools["power_action"] = "confirm" if self.confirm_power.isChecked() else "allow"
        c.permissions.tools["signal_process"] = "confirm" if self.confirm_stop.isChecked() else "allow"
        c.permissions.confirm_irreversible = self.confirm_irreversible.isChecked()
        c.claude_code.enabled = self.claude_code.isChecked()
        c.claude_code.mode = self.claude_code_mode.currentData()
        c.desktop.hide_background_tabs = self.hide_tabs.isChecked()
        c.desktop.window_context = self.window_context.isChecked()
        c.desktop.tidy_up = self.tidy_up.isChecked()
        c.desktop.show_activity = self.show_activity.isChecked()
        c.desktop.never_read = [p.strip() for p in self.never_read.text().split(",") if p.strip()]
        c.desktop.buttons_only = [p.strip() for p in self.buttons_only.text().split(",") if p.strip()]
        c.desktop.apps = {
            key: combo.currentData()
            for key, combo in self.app_choices.items()
            if combo.currentData() and combo.currentData() != GMAIL
        }
        if self.gmail_chosen():  # the mail application chosen before stays for Gmail's undoing
            if kept := self._config.desktop.apps.get("mail"):
                c.desktop.apps["mail"] = kept
            c.desktop.gmail = self.gmail.text().strip().lower()
        else:
            c.desktop.gmail = ""  # only Gmail uses its account
        shown = set(self.app_windows)
        c.desktop.app_windows = [
            *(k for k in c.desktop.app_windows if k not in shown),
            *(k for k, box in self.app_windows.items() if box.isChecked()),
        ]
        unknown = [k for k in c.mcp.catalog if k not in CATALOG_BY_KEY]  # of a later version: kept
        c.mcp.catalog = [*unknown, *self._catalog]
        deleted = {n for n, (decision, _) in self.trust_decisions.items() if decision == "delete"}
        kept = [e for e in c.mcp.servers if str(e.get("name", "")) not in deleted]
        c.mcp.servers = [self._chosen_entry(e) for e in kept]
        return c

    def new_api_key(self) -> str | None:
        """The API key typed in the window, if any (to be stored by the caller)."""
        return self.api_key.text().strip() or None

    def new_llm_api_key(self) -> str | None:
        """The language model's API key typed in the window, if any."""
        return self.llm_api_key.text().strip() or None

    def new_tts_api_key(self) -> str | None:
        """The online voice's API key typed in the window, if any."""
        return self.tts_api_key.text().strip() or None

    def _voice_test_key(self) -> str | None:
        """The key typed in the window that the voice test reads with: the language model's
        for an OpenRouter voice, Azure's otherwise."""
        if openrouter.is_openrouter_voice(self.voice.currentData() or ""):
            return self.new_llm_api_key()
        return self.new_tts_api_key()

    # --- behaviour -----------------------------------------------------------------------

    def _update_engine_page(self) -> None:
        self.engine_pages.setCurrentIndex(0 if self.engine.currentData() == "local" else 1)
        self._look_at_computer()
        env_set = tr("La variable d'environnement {name} est définie : elle est prioritaire.")
        stored = tr("Une clé est déjà enregistrée ; laisser vide pour la conserver.")
        if os.environ.get(API_KEY_ENV):
            text = env_set.format(name=API_KEY_ENV)
        elif self._has_stored_key():
            text = stored
        else:
            text = tr("Aucune clé enregistrée.")
        self.api_key_note.setText(text)
        if os.environ.get(LLM_API_KEY_ENV):
            text = env_set.format(name=LLM_API_KEY_ENV)
        elif self._has_stored_llm_key():
            text = stored
        else:
            text = tr("Aucune clé enregistrée : les commandes vocales ne fonctionneront pas.")
        self.llm_api_key_note.setText(text)

    def _update_voice_widgets(self) -> None:
        voice = self.voice.currentData() or ""
        online = azure.is_azure_voice(voice)
        for widget in (self.azure_region, self.tts_api_key, self.tts_api_key_note):
            widget.setEnabled(online and self.speech.isChecked())
        by_openrouter = openrouter.is_openrouter_voice(voice)
        self.openrouter_note.setVisible(by_openrouter)
        self.openrouter_note.setEnabled(self.speech.isChecked())
        if by_openrouter and not openrouter.is_openrouter(self.llm_api_base_url.text()):
            self.openrouter_note.setStyleSheet("color:#e8590c")
            self.openrouter_note.setText(
                tr(
                    "Le modèle de langage ne passe pas par OpenRouter : cette voix lit avec sa clé, "
                    "elle ne marchera pas (Pocket TTS lira les réponses)."
                )
            )
        elif by_openrouter:
            self.openrouter_note.setStyleSheet("")
            self.openrouter_note.setText(
                tr(
                    "Lue avec la clé OpenRouter du modèle de langage : rien à créer. Le texte des "
                    "réponses est envoyé à OpenRouter et au fournisseur de la voix (Fish Audio ou "
                    "HeyGen). Voix gratuite, quota non publié : si elle est refusée, Pocket TTS lit "
                    "la réponse."
                )
            )
        if os.environ.get(TTS_API_KEY_ENV):
            text = tr("La variable d'environnement {name} est définie : elle est prioritaire.").format(
                name=TTS_API_KEY_ENV
            )
        elif self._has_stored_tts_key():
            text = tr("Une clé est déjà enregistrée ; laisser vide pour la conserver.")
        else:
            text = tr("Aucune clé enregistrée : nécessaire pour les voix en ligne (Azure).")
        self.tts_api_key_note.setText(
            text
            + tr(
                " Ressource Speech gratuite (niveau F0, 500 000 caractères par mois) ; "
                "le texte des réponses est envoyé à Microsoft."
            )
        )

    def _has_stored_tts_key(self) -> bool:
        try:
            return bool(resolve_tts_api_key(self._config.tts))
        except OSError:
            return False

    def _has_stored_key(self) -> bool:
        try:
            return bool(resolve_api_key(self._config.stt))
        except OSError:
            return False

    def _has_stored_llm_key(self) -> bool:
        try:
            return bool(resolve_llm_api_key(self._config.llm))
        except OSError:
            return False

    def _update_language_note(self) -> None:
        from orapheo.config import SUPPORTED_LANGUAGES

        language = self.language.currentData()
        self.language_note.setVisible(language not in SUPPORTED_LANGUAGES)
        self.nonbreaking.setVisible(language == "fr")  # French typography

    def _follow_language_voice(self) -> None:
        """The voice of the language chosen, when the voice is another language's own
        (« estelle » for French, an English voice for English)."""
        from orapheo.config import LANGUAGE_VOICES

        voice = LANGUAGE_VOICES.get(self.language.currentData() or "", LANGUAGE_VOICES["en"])
        own = {*LANGUAGE_VOICES.values(), "anna"}  # « anna »: the first-launch guide's, in English
        if self.voice.currentData() in own and self.voice.currentData() != voice:
            _select(self.voice, voice)

    def _capture_hotkey(self, combo: QComboBox | None = None) -> None:
        dialog = KeyCaptureDialog(self)
        if dialog.exec() and dialog.key_name:
            _select(combo or self.hotkey, dialog.key_name, key_label(dialog.key_name))


class _EuSignals(QObject):
    done = Signal(object)  # (models asked about, each one's European servers: agent/eu.lookup_now)


class _SpeedSignals(QObject):
    facts = Signal(object)  # speed.Facts
    downloading = Signal()
    done = Signal(object)  # ((model, on the card), speed.Speed or an Exception)


class _GmailSignals(QObject):
    done = Signal(object)  # (ok, account's name or what went wrong)


class _CaptureSignals(QObject):
    done = Signal(object)  # key name, None (nothing pressed) or an Exception


class KeyCaptureDialog(QDialog):
    """Waits for a key press read from the keyboards (as the hotkey backend sees it)."""

    TIMEOUT_S = 10.0

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(tr("Choix de la touche"))
        self.key_name: str | None = None
        self._cancel = threading.Event()
        self._signals = _CaptureSignals()
        self._signals.done.connect(self._finished)

        self.label = QLabel(
            tr("Appuyez sur la touche à utiliser…\n({seconds} s)").format(seconds=int(self.TIMEOUT_S))
        )
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cancel = QPushButton(tr("Annuler"))
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(self.label)
        layout.addWidget(cancel, alignment=Qt.AlignmentFlag.AlignRight)
        self.finished.connect(lambda _: self._cancel.set())
        threading.Thread(target=self._wait, name="key-capture", daemon=True).start()

    def _wait(self) -> None:
        from orapheo.platform import capture_hotkey

        try:
            result: object = capture_hotkey(self.TIMEOUT_S, self._cancel)
        except Exception as exc:
            result = exc
        self._signals.done.emit(result)

    def _finished(self, result: object) -> None:
        if self._cancel.is_set():
            return
        if isinstance(result, Exception):
            self.label.setText(tr("Impossible de lire le clavier :\n{error}").format(error=result))
        elif result is None:
            self.label.setText(tr("Aucune touche détectée."))
        else:
            self.key_name = str(result)
            self.accept()
