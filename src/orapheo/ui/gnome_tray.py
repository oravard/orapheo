"""The windows offering GNOME's extensions: the one for tray icons, when the desktop shows none
(platform/linux/gnome_tray.py), and the one giving the open windows
(platform/linux/gnome_windows.py)."""

from __future__ import annotations

import contextlib
import logging
import threading

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from orapheo.platform.linux import gnome_tray, gnome_windows
from orapheo.translations import tr

log = logging.getLogger(__name__)


def wanted() -> bool:
    """GNOME without tray icons, and the user did not ask to be left alone."""
    return gnome_tray.is_gnome() and not gnome_tray.refused() and gnome_tray.tray_shown() is False


def windows_wanted() -> bool:
    """GNOME without the extension giving its windows, and the user did not refuse it."""
    return (
        gnome_tray.is_gnome()
        and not gnome_tray.refused(gnome_windows.OFFER)
        and gnome_windows.known() is False
    )


class GnomeTrayWindow(QDialog):
    """The tray's extension; the other one changes the texts and what is turned on."""

    # (turned on, refused in GNOME's window: False, failed: None), reason, no version for this GNOME
    _finished = Signal(object, str, bool)
    uuids = (gnome_tray.UUID, gnome_tray.UBUNTU_UUID)
    offer = "no-tray-offer"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.title())
        self.setMinimumWidth(560)
        installed = broken = False
        try:
            installed = gnome_tray.installed_extension(*self.uuids) is not None
            broken = not installed and gnome_tray.broken(self.uuids[0])
        except Exception as exc:  # said when the button is pressed
            log.info("GNOME extensions not read: %s", exc)

        problem, extension, without = self.texts()
        if installed:
            how = tr("Elle est déjà installée, il reste à l'activer.")
            action = tr("Activer l'extension")
        elif broken:  # GNOME was updated
            how = tr("Elle est installée, mais ne fonctionne pas avec votre version de GNOME.")
            action = tr("Chercher une version à jour")
        else:
            how = tr("GNOME la télécharge (extensions.gnome.org) après votre accord.")
            action = tr("Installer l'extension")
        text = QLabel(f"{problem}<br><br>{extension} {how}<br><br>{without}")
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
        self.install_button = QPushButton(action)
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

    def title(self) -> str:
        return tr("Orapheo — Icône invisible sous GNOME")

    def texts(self) -> tuple[str, str, str]:
        """The problem, the extension, and what happens without it."""
        return (
            tr(
                "Orapheo fonctionne, mais GNOME n'affiche pas les icônes de la barre système : "
                "vous ne voyez ni son état, ni son menu."
            ),
            tr(
                'L\'extension GNOME <a href="{page}">AppIndicator and KStatusNotifierItem Support</a> '
                "les ajoute."
            ).format(page=gnome_tray.PAGE),
            tr(
                "Sans elle, lancer de nouveau Orapheo depuis le menu des applications ouvre sa "
                "configuration, où se trouve aussi « Quitter Orapheo »."
            ),
        )

    def done_text(self) -> str:
        return tr("C'est fait : l'icône d'Orapheo est dans la barre du haut.")

    def without_text(self) -> str:
        """Told when the extension has no version for this GNOME."""
        return tr("En attendant, lancer de nouveau Orapheo ouvre sa configuration.")

    def turn_on(self) -> bool:
        return gnome_tray.turn_on()

    def by_hand(self) -> str:
        return gnome_tray.by_hand()

    def install(self) -> None:
        self.install_button.setEnabled(False)
        self._say(tr("Répondez à la question de GNOME, puis patientez…"))
        threading.Thread(target=self._work, name="gnome-tray", daemon=True).start()

    def _work(self) -> None:
        on, reason, no_version = None, "", False
        try:
            on = self.turn_on()
        except gnome_tray.TrayError as exc:
            reason, no_version = str(exc), isinstance(exc, gnome_tray.NotForThisGnome)
        except Exception as exc:  # never kill the thread silently
            log.exception("GNOME extension not turned on")
            reason = str(exc)
        with contextlib.suppress(RuntimeError):  # the window was closed meanwhile
            self._finished.emit(on, reason, no_version)

    def _done(self, on: bool | None, reason: str, no_version: bool) -> None:
        if on or no_version:
            if on:
                self._say(self.done_text())
            else:  # not asked at each start: again after GNOME's next update, or in a month
                self._say(f"{reason[:1].upper()}{reason[1:]}. {self.without_text()}")
                self._keep_refused(for_this_gnome=True)
            self.install_button.hide()
            self.never_button.hide()
            self.later_button.setText(tr("Fermer"))
            return
        self.install_button.setEnabled(True)
        if on is None:
            failed = tr("Échec : {error}").format(error=reason)
            self._say(f"{failed}\n\n{self.by_hand()}")
        else:
            self._say(tr("Installation annulée."))

    def _say(self, text: str) -> None:
        self.note.setText(text)
        self.note.show()

    def _keep_refused(self, *, for_this_gnome: bool = False) -> None:
        try:
            gnome_tray.refuse(self.offer, gnome_tray.shell_version() if for_this_gnome else "")
        except Exception:
            log.exception("Choice not kept")

    def _never(self) -> None:
        self._keep_refused()
        self.reject()


class GnomeWindowsWindow(GnomeTrayWindow):
    """The extension giving the open windows."""

    uuids = (gnome_windows.UUID,)
    offer = gnome_windows.OFFER

    def title(self) -> str:
        return tr("Orapheo — Fenêtres inconnues sous GNOME")

    def texts(self) -> tuple[str, str, str]:
        return (
            tr(
                "GNOME ne dit pas à Orapheo quelles fenêtres sont ouvertes. Il se renseigne auprès des "
                "applications (accessibilité), mais certaines ne répondent pas, comme VSCodium, et il ne "
                "peut pas passer d'une fenêtre à l'autre (« passe à Firefox »)."
            ),
            tr(
                'L\'extension GNOME <a href="{page}">Window Calls</a> lui donne toutes les fenêtres et lui '
                "permet d'en changer."
            ).format(page=gnome_windows.PAGE),
            tr(
                "À savoir : les autres programmes de votre session pourront aussi lire les titres des "
                "fenêtres, les déplacer et les fermer."
            ),
        )

    def done_text(self) -> str:
        return tr("C'est fait : Orapheo voit les fenêtres ouvertes.")

    def without_text(self) -> str:
        return tr(
            "En attendant, Orapheo se renseigne auprès des applications : « ce document » est compris "
            "dans LibreOffice, Firefox et les applications de GNOME, mais il ne change pas de fenêtre."
        )

    def turn_on(self) -> bool:
        return gnome_windows.turn_on()

    def by_hand(self) -> str:
        return gnome_windows.by_hand()
