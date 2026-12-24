"""The window offering GNOME's extension for tray icons, when the desktop shows none
(platform/linux/gnome_tray.py)."""

from __future__ import annotations

import contextlib
import logging
import threading

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from orapheo.platform.linux import gnome_tray
from orapheo.translations import tr

log = logging.getLogger(__name__)


def wanted() -> bool:
    """GNOME without tray icons, and the user did not ask to be left alone."""
    return gnome_tray.is_gnome() and not gnome_tray.refused() and gnome_tray.tray_shown() is False


class GnomeTrayWindow(QDialog):
    _finished = Signal(object, str)  # (turned on, refused in GNOME's window: False, failed: None), reason

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Orapheo — Icône invisible sous GNOME"))
        self.setMinimumWidth(560)
        try:
            installed = gnome_tray.installed_extension() is not None
        except Exception as exc:  # said when the button is pressed
            log.info("GNOME extensions not read: %s", exc)
            installed = False

        text = QLabel(
            tr(
                "Orapheo fonctionne, mais GNOME n'affiche pas les icônes de la barre système : "
                "vous ne voyez ni son état, ni son menu."
            )
            + "<br><br>"
            + tr(
                'L\'extension GNOME <a href="{page}">AppIndicator and KStatusNotifierItem Support</a> '
                "les ajoute."
            ).format(page=gnome_tray.PAGE)
            + " "
            + (
                tr("Elle est déjà installée, il reste à l'activer.")
                if installed
                else tr("GNOME la télécharge (extensions.gnome.org) après votre accord.")
            )
            + "<br><br>"
            + tr(
                "Sans elle, lancer de nouveau Orapheo depuis le menu des applications ouvre sa "
                "configuration, où se trouve aussi « Quitter Orapheo »."
            )
        )
        text.setWordWrap(True)
        text.setTextFormat(Qt.TextFormat.RichText)
        text.setOpenExternalLinks(True)
        self.note = QLabel()
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        self.note.setWordWrap(True)
        self.note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.note.hide()

        self.never_button = QPushButton(tr("Ne plus demander"))
        self.never_button.clicked.connect(self._never)
        self.later_button = QPushButton(tr("Plus tard"))
        self.later_button.clicked.connect(self.reject)
        self.install_button = QPushButton(
            tr("Activer l'extension") if installed else tr("Installer l'extension")
        )
        self.install_button.clicked.connect(self.install)
        self.install_button.setDefault(True)
        buttons = QHBoxLayout()
        buttons.addWidget(self.never_button)
        buttons.addStretch()
        buttons.addWidget(self.later_button)
        buttons.addWidget(self.install_button)

        layout = QVBoxLayout(self)
        layout.addWidget(text)
        layout.addWidget(self.note)
        layout.addLayout(buttons)
        self.install_button.setFocus()  # not « Ne plus demander », first in the row
        self._finished.connect(self._done)

    def install(self) -> None:
        self.install_button.setEnabled(False)
        self._say(tr("Répondez à la question de GNOME, puis patientez…"))
        threading.Thread(target=self._work, name="gnome-tray", daemon=True).start()

    def _work(self) -> None:
        on, reason = None, ""
        try:
            on = gnome_tray.turn_on()
        except gnome_tray.TrayError as exc:
            reason = str(exc)
        except Exception as exc:  # never kill the thread silently
            log.exception("GNOME extension not turned on")
            reason = str(exc)
        with contextlib.suppress(RuntimeError):  # the window was closed meanwhile
            self._finished.emit(on, reason)

    def _done(self, on: bool | None, reason: str) -> None:
        if on:
            self._say(tr("C'est fait : l'icône d'Orapheo est dans la barre du haut."))
            self.install_button.hide()
            self.never_button.hide()
            self.later_button.setText(tr("Fermer"))
            return
        self.install_button.setEnabled(True)
        if on is None:
            failed = tr("Échec : {error}").format(error=reason)
            self._say(f"{failed}\n\n{gnome_tray.by_hand()}")
        else:
            self._say(tr("Installation annulée."))

    def _say(self, text: str) -> None:
        self.note.setText(text)
        self.note.show()

    def _never(self) -> None:
        try:
            gnome_tray.refuse()
        except OSError:
            log.exception("Choice not kept")
        self.reject()
