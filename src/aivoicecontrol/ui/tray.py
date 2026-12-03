"""Tray application: icon showing the state, menu, settings; runs the dictation service.

The service works on its own threads (hotkey, dictation worker, model loading); everything
reaches the interface through Qt signals, so widgets are only touched on the GUI thread.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QAction, QActionGroup
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from aivoicecontrol.config import Config, load_config, save_config, store_api_key
from aivoicecontrol.dictation.pipeline import Stage, Status
from aivoicecontrol.dictation.service import DictationService, engine_reusable
from aivoicecontrol.ui.icons import LABELS, TrayState, make_icon

log = logging.getLogger(__name__)

ServiceFactory = Callable[..., DictationService]

STAGE_STATES = {
    Stage.LISTENING: TrayState.LISTENING,
    Stage.PROCESSING: TrayState.PROCESSING,
    Stage.ERROR: TrayState.ERROR,
}
PUNCTUATION_LABELS = {"dictee": "ponctuation dictée", "auto": "ponctuation automatique"}
NOTIFY_MS = 4000


class _Signals(QObject):
    status = Signal(object)  # Status, from the dictation threads
    loaded = Signal(object, object)  # (service, exception or None), from the loading thread


class TrayApp(QObject):
    def __init__(
        self,
        config_path: Path | None = None,
        *,
        service_factory: ServiceFactory = DictationService,
        load_in_thread: bool = True,
    ) -> None:
        super().__init__()
        self.config_path = config_path
        self.config: Config = load_config(config_path)
        self.service: DictationService | None = None
        self.state = TrayState.LOADING
        self.last_text = ""
        self.last_error = ""
        self._factory = service_factory
        self._load_in_thread = load_in_thread
        self._loading: DictationService | None = None
        self._pending: Config | None = None  # configuration applied while a load was running
        self._paused = False
        self._settings = None
        self._journal = None

        self._signals = _Signals()
        self._signals.status.connect(self._on_status)
        self._signals.loaded.connect(self._on_loaded)

        self.tray = QSystemTrayIcon()
        self.tray.setContextMenu(self._build_menu())
        self.tray.activated.connect(self._on_activated)
        self._refresh()
        self.tray.show()

    # --- menu --------------------------------------------------------------------------

    def _build_menu(self) -> QMenu:
        menu = QMenu()
        self.state_action = menu.addAction("")
        self.state_action.setEnabled(False)
        menu.addSeparator()

        self.active_action = menu.addAction("Dictée active")
        self.active_action.setCheckable(True)
        self.active_action.setChecked(True)
        self.active_action.toggled.connect(self.set_active)

        punct = menu.addMenu("Ponctuation")
        group = QActionGroup(punct)
        self.punct_actions: dict[str, QAction] = {}
        for mode, label in (("dictee", "Dictée (« virgule », « point »…)"), ("auto", "Automatique")):
            action = punct.addAction(label)
            action.setCheckable(True)
            action.triggered.connect(lambda _=False, m=mode: self.set_punctuation(m))
            group.addAction(action)
            self.punct_actions[mode] = action

        menu.addAction("Configuration…").triggered.connect(self.open_settings)
        menu.addAction("Journal des actions…").triggered.connect(self.open_journal)
        self.restart_action = menu.addAction("Relancer")
        self.restart_action.triggered.connect(
            lambda: self.apply_config(self.config, save=False, reuse_engine=False)
        )
        menu.addSeparator()
        menu.addAction("Quitter").triggered.connect(self.quit)
        self._menu = menu
        return menu

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.open_settings()

    # --- service lifecycle -------------------------------------------------------------

    def start(self) -> None:
        self._launch(self.config, engine=None)

    def _launch(self, config: Config, engine) -> None:
        if self._loading is not None:  # a load is in progress: apply once it is done
            self._pending = config
            return
        self.config = config
        self.last_error = ""
        self._set_state(TrayState.LOADING)
        service = self._factory(config, self._signals.status.emit, engine=engine)
        self._loading = service
        if self._load_in_thread:
            threading.Thread(target=self._load, args=(service,), name="service-load", daemon=True).start()
        else:
            self._load(service)

    def _load(self, service: DictationService) -> None:
        try:
            service.load()
            error = None
        except Exception as exc:
            log.exception("Dictation service failed to start")
            error = exc
        self._signals.loaded.emit(service, error)

    def _on_loaded(self, service: DictationService, error: Exception | None) -> None:
        self._loading = None
        if error is None:
            try:
                service.start()
            except Exception as exc:
                log.exception("Dictation service failed to start")
                error = exc
        if self._pending is not None:  # settings changed meanwhile
            config, self._pending = self._pending, None
            engine = service.engine if error is None and engine_reusable(service.config, config) else None
            service.stop()
            self._launch(config, engine)
            return
        if error is not None:
            service.stop()
            self.service = None
            self._fail(f"Démarrage impossible : {error}")
            return
        self.service = service
        service.set_paused(self._paused)
        self._set_state(TrayState.PAUSED if self._paused else TrayState.READY)

    def apply_config(self, config: Config, *, save: bool = True, reuse_engine: bool = True) -> None:
        """Save the configuration and restart the service (keeping the loaded model if possible)."""
        if save:
            save_config(config, self.config_path)
        engine = None
        old = self.service
        if old is not None:
            if reuse_engine and engine_reusable(old.config, config):
                engine = old.engine
            old.stop()
            self.service = None
        self._launch(config, engine)

    def quit(self) -> None:
        if self.service is not None:
            self.service.stop()
            self.service = None
        self.tray.hide()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    # --- controls ----------------------------------------------------------------------

    def set_active(self, active: bool) -> None:
        self._paused = not active
        if self.service is not None:
            self.service.set_paused(self._paused)
        if self.state in (TrayState.READY, TrayState.PAUSED):
            self._set_state(TrayState.PAUSED if self._paused else TrayState.READY)
        else:
            self._refresh()

    def set_punctuation(self, mode: str) -> None:
        if self.service is not None:
            self.service.set_punctuation(mode)
        self._refresh()

    def open_settings(self) -> None:
        from aivoicecontrol.ui.settings import SettingsDialog

        if self._settings is not None:
            self._settings.raise_()
            self._settings.activateWindow()
            return
        dialog = SettingsDialog(self.config)
        self._settings = dialog

        def done(result: int) -> None:
            self._settings = None
            if result:
                config = dialog.result_config()
                if key := dialog.new_api_key():
                    store_api_key(config.stt, key)
                self.apply_config(config)
            dialog.deleteLater()

        dialog.finished.connect(done)
        dialog.show()

    def open_journal(self) -> None:
        from aivoicecontrol.ui.journal import JournalWindow

        if self._journal is None:
            self._journal = JournalWindow()
        else:
            self._journal.reload()
        self._journal.show()
        self._journal.raise_()
        self._journal.activateWindow()

    # --- status ------------------------------------------------------------------------

    def _on_status(self, status: Status) -> None:
        if status.stage is Stage.TYPED and status.text:
            self.last_text = status.text
        message = status.message or (status.text if status.stage is Stage.COMMAND else "")
        if message:
            self.tray.showMessage("AIVoiceControl", message, make_icon(TrayState.READY), NOTIFY_MS)
        if status.stage is Stage.ERROR:
            self._fail(status.error)
            return
        state = STAGE_STATES.get(status.stage)
        if state is None:  # dictation over
            state = TrayState.PAUSED if self._paused else TrayState.READY
        self.last_error = ""
        self._set_state(state)

    def _fail(self, error: str) -> None:
        self.last_error = error
        self._set_state(TrayState.ERROR)
        self.tray.showMessage("AIVoiceControl", error, QSystemTrayIcon.MessageIcon.Warning, NOTIFY_MS * 2)

    def _set_state(self, state: TrayState) -> None:
        self.state = state
        self._refresh()

    def _refresh(self) -> None:
        punctuation = self.service.punctuation if self.service else self.config.dictation.punctuation
        for mode, action in self.punct_actions.items():
            action.setChecked(mode == punctuation)
        self.state_action.setText(f"{LABELS[self.state]} — {PUNCTUATION_LABELS[punctuation]}")
        self.restart_action.setVisible(self.state is TrayState.ERROR)
        self.tray.setIcon(make_icon(self.state))
        lines = [f"AIVoiceControl — {LABELS[self.state]}"]
        if self.state is TrayState.ERROR and self.last_error:
            lines.append(self.last_error)
        else:
            lines.append(f"Touche : {self.config.hotkey.dictation_key} · {PUNCTUATION_LABELS[punctuation]}")
        if self.last_text:
            lines.append(f"Dernière dictée : {self.last_text[:80]}")
        self.tray.setToolTip("\n".join(lines))


def run(config_path: Path | None = None) -> int:
    import signal
    import sys

    from PySide6.QtCore import QTimer

    from aivoicecontrol.instance import acquire_instance_lock, running_pid

    app = QApplication(sys.argv)
    app.setApplicationName("AIVoiceControl")
    app.setDesktopFileName("aivoicecontrol")  # matches the launcher installed by ``aivc setup``
    app.setQuitOnLastWindowClosed(False)
    if not acquire_instance_lock():
        from PySide6.QtWidgets import QMessageBox

        message = f"AIVoiceControl est déjà lancé (processus {running_pid() or '?'})."
        print(message, file=sys.stderr)
        QMessageBox.information(None, "AIVoiceControl", message)
        return 1
    from aivoicecontrol.ui.theme import SystemTheme

    SystemTheme(app)  # parented to the application: follows the desktop's light/dark theme
    if not QSystemTrayIcon.isSystemTrayAvailable():
        log.warning("No system tray found: the icon may not be visible")
    tray = TrayApp(config_path)
    tray.start()

    # Ctrl+C in the terminal: Qt's event loop must wake up regularly for Python to see it.
    signal.signal(signal.SIGINT, lambda *_: tray.quit())
    signal.signal(signal.SIGTERM, lambda *_: tray.quit())
    timer = QTimer()
    timer.start(500)
    timer.timeout.connect(lambda: None)
    return app.exec()
