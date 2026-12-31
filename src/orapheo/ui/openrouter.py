"""« Se connecter à OpenRouter… »: the language model's key received from the browser, for the
settings window (the first-launch guide has a page of its own: ui/wizard_voices.py)."""

from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtCore import QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

from orapheo.openrouter_account import Connection, Step
from orapheo.translations import tr

log = logging.getLogger(__name__)

FOLLOW_MS = 300


class OpenRouterButton(QWidget):
    received = Signal(str)  # the key, not stored yet

    def __init__(
        self,
        connection_factory: Callable[[], Connection] = Connection,
        open_page: Callable[[str], object] = lambda url: QDesktopServices.openUrl(QUrl(url)),
    ) -> None:
        super().__init__()
        self._new_connection, self._open_page = connection_factory, open_page
        self._connection: Connection | None = None
        self.button = QPushButton(tr("Se connecter à OpenRouter…"))
        self.button.setAutoDefault(False)
        self.button.setToolTip(
            tr(
                "Ouvre votre navigateur : connectez-vous à OpenRouter (ou créez un compte) et donnez votre "
                "accord. La clé arrive toute seule, sans rien copier."
            )
        )
        self.button.clicked.connect(self._start)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.button)
        layout.addWidget(self.status, 1)
        self._timer = QTimer(self)
        self._timer.setInterval(FOLLOW_MS)
        self._timer.timeout.connect(self._follow)

    def _start(self) -> None:
        self.stop()
        try:
            self._connection = self._new_connection()
        except OSError as exc:  # no local port
            log.warning("OpenRouter connection not started: %s", exc)
            self.status.setText(str(exc))
            return
        self._open_page(self._connection.url)
        self.status.setText(tr("J'attends votre accord dans le navigateur…"))
        self._timer.start()

    def _follow(self) -> None:
        connection = self._connection
        if connection is None or connection.step in (Step.WAITING, Step.EXCHANGING):
            return
        self.stop()
        if connection.step is Step.DONE:
            self.status.setText("✔ " + tr("Clé reçue : cliquez sur OK pour l'enregistrer."))
            self.received.emit(connection.key)
        else:
            self.status.setText(connection.error)

    def stop(self) -> None:
        self._timer.stop()
        connection, self._connection = self._connection, None
        if connection is not None:
            connection.close()
