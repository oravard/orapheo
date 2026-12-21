"""Looking for new versions from the tray, the window that offers one, and its installation.

Every 30 minutes the tray asks whether the last look is 12 hours old (also after a suspend,
which stops the timer but not the clock); the look runs in a thread. A newer version is shown
in the menu (« Mise à jour 0.2.0 disponible… ») and announced once; its window gives the notes
in the user's language and three choices: install, later, set this version aside. Nothing is
installed without the user.

« Installer » (Linux, ``update_install.py``): the archive is downloaded and checked, then the
assistant waits to be free (no dictation, request, conversation, question or voice, no task
due soon, no settings window open: ``is_free``) and hands over to the installing script, which
starts it again. Where it cannot (``install_problem``), the release's page is opened instead.
After the restart, the new version says it was installed, or the previous one that it failed.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from enum import Enum
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from orapheo import update, update_install
from orapheo.translations import tr
from orapheo.update import Release, UpdateError
from orapheo.version import build_info, version_label

log = logging.getLogger(__name__)

TICK_MS = 30 * 60 * 1000
FIRST_LOOK_MS = 2 * 60 * 1000  # after the start: the models load first
FREE_POLL_MS = 5000
FREE_TIMES = 2  # free at two polls in a row: not between a request and its answer
CONFIRM_MS = 3000  # the new version runs: told to the installing script


class Phase(Enum):
    OFFERED = "offered"
    DOWNLOADING = "downloading"
    WAITING = "waiting"  # ready, waiting for the assistant to be free
    HANDED_OVER = "handed_over"


class Updater(QObject):
    changed = Signal()  # ``available`` changed: the menu entry follows
    progress = Signal(int, int)  # bytes downloaded, total
    phase_changed = Signal(str)  # the text to show in the window
    _result = Signal(object, object, object)  # (release or None, error or None, reply), from the thread
    _prepared = Signal(object, object)  # (sources or None, error or None), from the thread

    def __init__(
        self,
        enabled: Callable[[], bool],
        language: Callable[[], str],
        announce: Callable[[str, str], None],
        *,
        is_free: Callable[[], bool] = lambda: True,
        quit: Callable[[], None] = lambda: None,
        fetch: Callable[[], Release | None] = update.fetch_latest,
        state_path: Path | None = None,
        automatic: bool | None = None,
        parent: QObject | None = None,
    ) -> None:
        """``enabled``: the setting ``[update] check``; ``announce(title, body)``: a notification;
        ``is_free``: nothing would be cut by a restart; ``quit``: stop the assistant;
        ``automatic``: looks by the timer (default: not from the repository nor in tests)."""
        super().__init__(parent)
        self._enabled = enabled
        self._language = language
        self._announce = announce
        self._is_free = is_free
        self._quit = quit
        self._fetch = fetch
        self._path = state_path
        self.installer = update_install  # replaced in tests
        self.state = update.load_state(state_path)
        self.available: Release | None = None
        if self.state.latest:  # found before a restart
            release = update.newer(update.release_from_dict(self.state.latest))
            if release is not None and release.version != self.state.skipped:
                self.available = release
        self.phase = Phase.OFFERED
        self.phase_text = ""
        self._sources: Path | None = None
        self._free_count = 0
        self._looking = False
        self._window: UpdateWindow | None = None
        self._result.connect(self._on_result)
        self._prepared.connect(self._on_prepared)
        self._free_timer = QTimer(self)
        self._free_timer.setInterval(FREE_POLL_MS)
        self._free_timer.timeout.connect(self._poll_free)
        self._timer = QTimer(self)
        # Once the event loop runs: the tray, which says it, does not exist yet (a failure said
        # here stopped the previous version put back, and the new one before it confirmed)
        QTimer.singleShot(0, self._after_start)
        if update.automatic_checks_allowed() if automatic is None else automatic:
            self._timer.timeout.connect(self.tick)
            self._timer.start(TICK_MS)
            QTimer.singleShot(FIRST_LOOK_MS, self.tick)

    def stop(self) -> None:
        self._timer.stop()
        self._free_timer.stop()

    # --- after an installation ---------------------------------------------------------------

    def _after_start(self) -> None:
        running = build_info().version
        failure = self.installer.take_failure()
        if failure is not None:
            version, reason = failure
            self._say(
                tr("La mise à jour vers Orapheo {version} a échoué").format(version=version),
                tr("La version précédente a été remise ({reason}). Détails : update.log.").format(
                    reason=reason
                ),
            )
        elif self.state.installing and self.state.installing == running:
            QTimer.singleShot(CONFIRM_MS, lambda: self.installer.confirm_started(running))
            self._say(tr("Orapheo mis à jour en version {version}").format(version=running), "")
        if self.state.installing:
            self.state.installing = ""
            update.save_state(self.state, self._path)
        self.installer.clean_downloads(keep=running)

    def _say(self, title: str, body: str) -> None:
        try:
            self._announce(title, body)
        except Exception:  # never a reason to stop: the installation depends on this start
            log.exception("Update announcement failed")

    # --- looking -----------------------------------------------------------------------------

    def tick(self) -> None:
        if self._enabled() and self.state.due():
            self.look()

    def look(self, reply: Callable[[str], None] | None = None) -> None:
        """Ask GitHub, in a thread. ``reply``: a look asked by the user, told the result (and shown
        the window even for a version set aside)."""
        if self._looking:
            if reply:
                reply(tr("Recherche déjà en cours…"))
            return
        self._looking = True

        def run() -> None:
            try:
                self._result.emit(self._fetch(), None, reply)
            except UpdateError as exc:
                self._result.emit(None, exc, reply)
            except Exception as exc:  # never kill the thread silently
                log.exception("Update look failed")
                self._result.emit(None, exc, reply)

        threading.Thread(target=run, name="update-look", daemon=True).start()

    def _on_result(self, latest: Release | None, error: Exception | None, reply) -> None:
        self._looking = False
        if error is not None:
            log.warning("New versions not looked for: %s", error)
            if reply:
                reply(tr("GitHub n'a pas pu être joint : {error}").format(error=error))
            return
        self.state.last_check = time.time()
        release = update.newer(latest)
        self.state.latest = update.release_to_dict(release) if release else {}
        before = self.available
        if self.phase is Phase.OFFERED:  # an installation under way keeps its version
            self.available = release if release and (reply or release.version != self.state.skipped) else None
        if release and not reply and release.version != self.state.announced and self.available:
            self.state.announced = release.version
            self._announce(
                tr("Orapheo {version} est disponible").format(version=release.version),
                tr("Menu de l'icône › « Mise à jour {version} disponible… »").format(version=release.version),
            )
        update.save_state(self.state, self._path)
        if (before and before.version) != (self.available and self.available.version):
            self.changed.emit()
        if reply:
            if release:
                reply(tr("Version {version} disponible.").format(version=release.version))
                self.open_window()
            else:
                reply(tr("Orapheo est à jour."))

    # --- window ------------------------------------------------------------------------------

    def open_window(self) -> None:
        if self.available is None:
            return
        if self._window is not None:
            self._window.raise_()
            self._window.activateWindow()
            return
        self._window = UpdateWindow(self, self.available, self._language())
        self._window.finished.connect(self._window_closed)
        self._window.show()

    def _window_closed(self, _result: int = 0) -> None:
        if self._window is not None:
            self._window.deleteLater()
        self._window = None

    def skip(self) -> None:
        """« Ignorer cette version »: not offered again until a newer one."""
        if self.available is None or self.phase is not Phase.OFFERED:
            return
        self.state.skipped = self.available.version
        self.available = None
        update.save_state(self.state, self._path)
        self.changed.emit()

    def menu_text(self) -> str:
        if self.available is None:
            return ""
        if self.phase is Phase.WAITING:
            return tr("Mise à jour {version} : redémarrage dès que possible…").format(
                version=self.available.version
            )
        return tr("Mise à jour {version} disponible…").format(version=self.available.version)

    # --- installing --------------------------------------------------------------------------

    def _set_phase(self, phase: Phase, text: str = "") -> None:
        self.phase, self.phase_text = phase, text
        self.phase_changed.emit(text)
        self.changed.emit()

    def install(self) -> None:
        """Download and check, then wait to be free and hand over (``install_problem`` empty)."""
        release = self.available
        if release is None or self.phase is not Phase.OFFERED:
            return
        self._set_phase(Phase.DOWNLOADING, tr("Téléchargement…"))

        def run() -> None:
            try:
                sources = self.installer.prepare(release, self.progress.emit)
                self._prepared.emit(sources, None)
            except UpdateError as exc:
                self._prepared.emit(None, exc)
            except Exception as exc:
                log.exception("Update download failed")
                self._prepared.emit(None, exc)

        threading.Thread(target=run, name="update-download", daemon=True).start()

    def _on_prepared(self, sources: Path | None, error: Exception | None) -> None:
        if error is not None or sources is None:
            self._set_phase(Phase.OFFERED, tr("Échec : {error}").format(error=error))
            return
        self._sources = sources
        self._free_count = 0
        self._set_phase(
            Phase.WAITING,
            tr(
                "Prêt. L'assistant redémarrera dès qu'il sera libre (dictée, commande ou "
                "conversation terminée) ; il sera indisponible une minute environ."
            ),
        )
        self._free_timer.start()
        self._poll_free()

    def cancel(self) -> None:
        """« Annuler l'installation » while it waits to be free."""
        if self.phase is Phase.WAITING:
            self._free_timer.stop()
            self._sources = None
            self._set_phase(Phase.OFFERED, tr("Installation annulée."))

    def _poll_free(self) -> None:
        if self.phase is not Phase.WAITING:
            self._free_timer.stop()
            return
        self._free_count = self._free_count + 1 if self._is_free() else 0
        if self._free_count >= FREE_TIMES:
            self._free_timer.stop()
            self._hand_over()

    def _hand_over(self) -> None:
        release, sources = self.available, self._sources
        if release is None or sources is None:
            return
        self.state.installing = release.version  # before the script: the new version reads it
        update.save_state(self.state, self._path)
        try:
            self.installer.hand_over(release, sources)
        except (UpdateError, OSError) as exc:
            log.exception("Update not handed over")
            self.state.installing = ""
            update.save_state(self.state, self._path)
            self._set_phase(Phase.OFFERED, tr("Échec : {error}").format(error=exc))
            return
        self._set_phase(Phase.HANDED_OVER)
        self._announce(
            tr("Installation d'Orapheo {version}").format(version=release.version),
            tr("L'assistant redémarre dans une minute environ."),
        )
        self._quit()


class UpdateWindow(QDialog):
    def __init__(
        self, updater: Updater, release: Release, language: str, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.updater = updater
        self.release = release
        self.setWindowTitle(tr("Orapheo — Mise à jour"))
        self.resize(620, 480)

        title = QLabel(
            tr("<b>Orapheo {version}</b> est disponible (version installée : {current}).").format(
                version=release.version, current=version_label()
            )
        )
        title.setWordWrap(True)
        notes = QTextBrowser()
        notes.setOpenExternalLinks(True)
        notes.setMarkdown(release.notes(language) or tr("(pas de notes pour cette version)"))
        page = QLabel(f'<a href="{release.page}">{tr("Page de la version sur GitHub")}</a>')
        page.setOpenExternalLinks(True)
        page.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)

        self.problem = updater.installer.install_problem(release)
        self.note = QLabel(self.problem)
        self.note.setWordWrap(True)
        self.note.setVisible(bool(self.problem))
        self.bar = QProgressBar()
        self.bar.setVisible(False)

        layout = QVBoxLayout(self)
        layout.addWidget(title)
        layout.addWidget(QLabel(tr("Nouveautés :")))
        layout.addWidget(notes, 1)
        layout.addWidget(self.note)
        layout.addWidget(self.bar)
        layout.addWidget(page)

        buttons = QHBoxLayout()
        self.install_button = QPushButton(tr("Installer"))
        if self.problem:
            self.install_button.setToolTip(tr("Ouvre la page de la version : archive et installateur"))
        else:
            self.install_button.setToolTip(
                tr("Télécharge la version, puis redémarre l'assistant dès qu'il est libre")
            )
        self.install_button.clicked.connect(self.install)
        self.later_button = QPushButton(tr("Plus tard"))
        self.later_button.clicked.connect(self.reject)
        self.cancel_button = QPushButton(tr("Annuler l'installation"))
        self.cancel_button.clicked.connect(updater.cancel)
        self.skip_button = QPushButton(tr("Ignorer cette version"))
        self.skip_button.clicked.connect(self._skip)
        buttons.addWidget(self.skip_button)
        buttons.addStretch()
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.later_button)
        buttons.addWidget(self.install_button)
        self.install_button.setDefault(True)
        layout.addLayout(buttons)

        updater.progress.connect(self._progress)
        updater.phase_changed.connect(self._show_phase)
        self._show_phase(updater.phase_text)

    def install(self) -> None:
        if self.problem:
            QDesktopServices.openUrl(QUrl(self.release.page))
            self.accept()
            return
        self.updater.install()

    def _skip(self) -> None:
        self.updater.skip()
        self.reject()

    def _progress(self, done: int, total: int) -> None:
        self.bar.setVisible(True)
        self.bar.setMaximum(max(total, 1))
        self.bar.setValue(min(done, max(total, 1)))

    def _show_phase(self, text: str) -> None:
        phase = self.updater.phase
        if text or not self.problem:
            self.note.setText(text or self.problem)
            self.note.setVisible(bool(text or self.problem))
        self.bar.setVisible(phase is Phase.DOWNLOADING)
        offered = phase is Phase.OFFERED
        self.install_button.setEnabled(offered)
        self.skip_button.setEnabled(offered)
        self.cancel_button.setVisible(phase is Phase.WAITING)
        self.later_button.setText(tr("Plus tard") if offered else tr("Fermer"))
