"""Tray application: icon showing the state, menu, settings; runs the dictation service.

The service works on its own threads (hotkey, dictation worker, model loading, agent);
everything reaches the interface through Qt signals, so widgets are only touched on the GUI
thread. While the agent works, a « Je réfléchis… » notification shows the request and the
icon's dots move; the answer replaces it. Actions needing a confirmation open a window
(:class:`ConfirmDialog`).
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import copy
import logging
import os
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from orapheo.config import (
    Config,
    key_label,
    load_config,
    save_config,
    store_api_key,
    store_llm_api_key,
    store_tts_api_key,
)
from orapheo.dictation.pipeline import Stage, Status
from orapheo.dictation.service import DictationService, engine_reusable
from orapheo.translations import N_, set_language, tr
from orapheo.ui.icons import LABELS, TrayState, make_icon
from orapheo.ui.notify import Notifier
from orapheo.ui.update import Updater
from orapheo.version import version_label

log = logging.getLogger(__name__)

ServiceFactory = Callable[..., DictationService]

STAGE_STATES = {
    Stage.LISTENING: TrayState.LISTENING,
    Stage.PROCESSING: TrayState.PROCESSING,
    Stage.REQUEST: TrayState.THINKING,
    Stage.ERROR: TrayState.ERROR,
    Stage.FOLLOW_UP: TrayState.FOLLOW_UP,
    Stage.DICTATING: TrayState.DICTATING,
}
PUNCTUATION_LABELS = {"dictee": N_("ponctuation dictée"), "auto": N_("ponctuation automatique")}
NOTIFY_MS = 4000
ANSWER_MS = 10000
TASKS_REFRESH_MS = 60000
TRAY_CHECK_MS = 5000  # after the start: at login, GNOME's extensions may come after us
TASK_MARGIN_S = 300  # no restart for an update when a scheduled task is due this soon
THINKING_MS = 120000  # the « je réfléchis » notice: withdrawn at the answer, or expires
ANIMATION_MS = 400
ANIMATED = (TrayState.LOADING, TrayState.THINKING)


class _Signals(QObject):
    status = Signal(object)  # Status, from the dictation threads
    loaded = Signal(object, object)  # (service, exception or None), from the loading thread
    confirm = Signal(object, object, object, object)  # (request, action, tool, future), from the agent
    confirm_done = Signal(object)  # future answered or abandoned (timeout, stop)
    settings = Signal()  # settings changed by voice, from the agent
    help = Signal()  # the cheat sheet asked by voice
    show_window = Signal(str)  # Orapheo started again: the desktop's activation token, or ""


class TrayApp(QObject):
    def __init__(
        self,
        config_path: Path | None = None,
        *,
        service_factory: ServiceFactory = DictationService,
        load_in_thread: bool = True,
        notifier: Notifier | None = None,
    ) -> None:
        super().__init__()
        self.config_path = config_path
        self.config: Config = load_config(config_path)
        self._adopt_catalog_servers()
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
        self._macros_window = None
        self._tasks_window = None
        self._help = None
        self._guide = None  # the guide opened again: the service is stopped meanwhile
        self._gnome_tray = None
        self._gnome_offered = 0  # GNOME extensions offered since the start: tray, then windows
        self._thinking = 0  # voice commands handed to the agent and not answered yet
        self.last_command = ""
        self._notifier = notifier if notifier is not None else Notifier()
        self._notices: dict[str, list[concurrent.futures.Future]] = {}  # request -> « je réfléchis »
        self._phase = 0
        self._animation = QTimer(self)
        self._animation.setInterval(ANIMATION_MS)
        self._animation.timeout.connect(self._animate)
        self._confirmations: dict[concurrent.futures.Future[str], object] = {}  # future -> dialog

        self._signals = _Signals()
        self._signals.status.connect(self._on_status)
        self._signals.loaded.connect(self._on_loaded)
        self._signals.confirm.connect(self._on_confirm)
        self._signals.confirm_done.connect(self._on_confirm_done)
        self._signals.settings.connect(self._on_settings_changed)
        self._signals.help.connect(self.open_help)
        self._signals.show_window.connect(self._started_again)

        self.updater = Updater(
            lambda: self.config.update.check,
            lambda: self.config.language,
            self._announce,
            is_free=self.free_for_restart,
            quit=self.quit,
            parent=self,
        )
        self.updater.changed.connect(self._refresh)

        self.tray = QSystemTrayIcon()
        self.tray.setContextMenu(self._build_menu())
        self.tray.activated.connect(self._on_activated)
        self._refresh()
        self.tray.show()

    # --- menu --------------------------------------------------------------------------

    def _adopt_catalog_servers(self) -> None:
        """A server added by hand that is a catalog's (Symbolical's relay, added before its card
        existed) made its card, once, in the file too (catalog.adopt_own)."""
        from orapheo.catalog import adopt_own

        try:
            if adopt_own(self.config):
                save_config(self.config, self.config_path)
        except Exception:  # the assistant starts all the same
            log.exception("Servers added by hand not compared with the catalog")

    def _build_menu(self) -> QMenu:
        menu = QMenu()
        self.state_action = menu.addAction("")
        self.state_action.setEnabled(False)
        self.update_action = menu.addAction("")  # shown only when a newer version is found
        self.update_action.triggered.connect(self.updater.open_window)
        menu.addSeparator()

        self.active_action = menu.addAction(tr("Dictée et commandes actives"))
        self.active_action.setCheckable(True)
        self.active_action.setChecked(True)
        self.active_action.toggled.connect(self.set_active)

        punct = menu.addMenu(tr("Ponctuation"))
        group = QActionGroup(punct)
        self.punct_actions: dict[str, QAction] = {}
        for mode, label in (("dictee", tr("Dictée (« virgule », « point »…)")), ("auto", tr("Automatique"))):
            action = punct.addAction(label)
            action.setCheckable(True)
            action.triggered.connect(lambda _=False, m=mode: self.set_punctuation(m))
            group.addAction(action)
            self.punct_actions[mode] = action

        from orapheo.dictation.translate import TARGETS

        translation = menu.addMenu(tr("Dictée traduite"))
        group = QActionGroup(translation)
        self.translate_actions: dict[str, QAction] = {}
        for target, label in TARGETS:
            text = tr(label)
            action = translation.addAction(text[:1].upper() + text[1:])
            action.setCheckable(True)
            action.triggered.connect(lambda _=False, t=target: self.set_translation(t))
            group.addAction(action)
            self.translate_actions[target] = action

        menu.addAction(tr("Configuration…")).triggered.connect(self.open_settings)
        menu.addAction(tr("Journal des actions…")).triggered.connect(self.open_journal)
        menu.addAction(tr("Aide-mémoire…")).triggered.connect(self.open_help)
        menu.addAction(tr("Guide de démarrage…")).triggered.connect(self.open_guide)
        menu.addAction(tr("Nouvelle conversation")).triggered.connect(self.new_conversation)
        # the tasks listed and told in full in their window: COSMIC's tray opens no submenu of
        # a submenu and cuts long lines
        self.tasks_action = menu.addAction("")
        self.tasks_action.triggered.connect(self.open_tasks)
        menu.aboutToShow.connect(self._tasks_changed)
        if not hasattr(self, "_tasks_timer"):  # the menu is made again when the language changes
            self._tasks_timer = QTimer(self)  # a repetition reaching its end goes silently
            self._tasks_timer.timeout.connect(self._tasks_changed)
            self._tasks_timer.start(TASKS_REFRESH_MS)
        self._tasks_changed()
        # the macros listed in their window, not here: the menu stays short however many there are
        self.macros_action = menu.addAction(tr("Macros…"))
        self.macros_action.triggered.connect(self.open_macros)
        self.wake_action = menu.addAction("")
        self.wake_action.setCheckable(True)
        self.wake_action.setChecked(self.config.wake.enabled)
        self.wake_action.toggled.connect(self.set_wake)
        self.speech_action = menu.addAction(tr("Réponses à voix haute"))
        self.speech_action.setCheckable(True)
        self.speech_action.setChecked(self.config.tts.enabled)
        self.speech_action.toggled.connect(self.set_speech)
        self.restart_action = menu.addAction(tr("Relancer"))
        self.restart_action.triggered.connect(
            lambda: self.apply_config(self.config, save=False, reuse_engine=False)
        )
        menu.addSeparator()
        menu.addAction(tr("Quitter")).triggered.connect(self.quit)
        self._menu = menu
        return menu

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.open_settings()

    # --- service lifecycle -------------------------------------------------------------

    def start(self, engine=None) -> None:
        """``engine``: the transcription already loaded, by the guide of the first launch."""
        self._launch(self.config, engine)

    def _launch(self, config: Config, engine) -> None:
        if self._loading is not None:  # a load is in progress: apply once it is done
            self._pending = config
            return
        self.config = config
        self.speech_action.blockSignals(True)  # follows the settings, without acting twice
        self.speech_action.setChecked(config.tts.enabled)
        self.speech_action.blockSignals(False)
        self._show_wake(config.wake.enabled)
        self.last_error = ""
        self._thinking = 0  # requests in progress die with the previous service
        self._close_notices()
        self._set_state(TrayState.LOADING)
        service = self._factory(
            config, self._signals.status.emit, engine=engine, confirm=self.request_confirmation
        )
        service.on_settings_changed = self._signals.settings.emit
        service.on_open_help = self._signals.help.emit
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
            service.stop(keep_engine=engine is not None)
            self._launch(config, engine)
            return
        if error is not None:
            service.stop()
            self.service = None
            self._fail(tr("Démarrage impossible : {error}").format(error=error))
            return
        self.service = service
        service.set_paused(self._paused)
        self._show_wake(service.wake_active)
        self._set_state(TrayState.PAUSED if self._paused else TrayState.READY)

    def apply_config(self, config: Config, *, save: bool = True, reuse_engine: bool = True) -> None:
        """Save the configuration and restart the service (keeping the loaded model if possible)."""
        if save:
            save_config(config, self.config_path)
        if config.language != self.config.language:  # the menu in the new language
            set_language(config.language)
            self.tray.setContextMenu(self._build_menu())
        engine = None
        old = self.service
        if old is not None:
            if reuse_engine and engine_reusable(old.config, config):
                engine = old.engine
            old.stop(keep_engine=engine is not None)
            self.service = None
        self._launch(config, engine)

    def quit(self) -> None:
        if self._guide is not None:
            window, self._guide = self._guide, None
            window.interrupted = True
            window.close()
        for dialog in list(self._confirmations.values()):
            dialog.reject()  # pending questions: refused
        self._close_notices()
        self._animation.stop()
        self.updater.stop()
        if self.service is not None:
            self.service.stop()
            self.service = None
        self.tray.hide()
        self._notifier.shutdown()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    # --- controls ----------------------------------------------------------------------

    def set_active(self, active: bool) -> None:
        self._paused = not active
        if self.service is not None:
            self.service.set_paused(self._paused)
        if self.state in (TrayState.READY, TrayState.PAUSED):
            self._set_state(self._idle_state())
        else:
            self._refresh()

    def set_speech(self, enabled: bool) -> None:
        """Read the answers aloud or not; kept in the configuration, without restarting."""
        if self.config.tts.enabled != enabled:
            self.config.tts.enabled = enabled
            save_config(self.config, self.config_path)
        problem = self.service.set_speech(enabled) if self.service is not None else ""
        if problem:
            self.tray.showMessage("Orapheo", problem, QSystemTrayIcon.MessageIcon.Warning, NOTIFY_MS)

    def set_wake(self, enabled: bool) -> None:
        """Hands-free mode on or off; kept in the configuration, without restarting."""
        if self.config.wake.enabled != enabled:
            self.config.wake.enabled = enabled
            save_config(self.config, self.config_path)
        problem = self.service.set_wake(enabled) if self.service is not None else ""
        if problem:
            self.tray.showMessage("Orapheo", problem, QSystemTrayIcon.MessageIcon.Warning, NOTIFY_MS)
            self._show_wake(False)
        self._refresh()

    def _on_settings_changed(self) -> None:
        """Settings changed by voice (already applied): saved, and the menu follows."""
        save_config(self.config, self.config_path)
        self.speech_action.blockSignals(True)
        self.speech_action.setChecked(self.config.tts.enabled)
        self.speech_action.blockSignals(False)
        self._refresh()

    def _show_wake(self, active: bool) -> None:
        """The menu entry follows the service (« arrête d'écouter » turns it off by voice)."""
        self.wake_action.blockSignals(True)
        self.wake_action.setChecked(active)
        self.wake_action.blockSignals(False)

    def new_conversation(self) -> None:
        """Forget the recent voice commands: the next one is understood on its own."""
        agent = self.service.agent if self.service is not None else None
        if agent is not None:
            agent.forget()
        self.tray.showMessage(
            "Orapheo",
            tr("Nouvelle conversation : les commandes précédentes sont oubliées."),
            make_icon(TrayState.READY),
            NOTIFY_MS,
        )

    def _tasks_changed(self) -> None:
        """A task made, run, cancelled: its count in the menu, the window brought up to date."""
        scheduler = getattr(self.service, "scheduler", None)
        count = len(scheduler.tasks()) if scheduler is not None else 0
        self.tasks_action.setText(
            tr("Tâches programmées ({count})…").format(count=count) if count else tr("Tâches programmées…")
        )
        if self._tasks_window is not None and self._tasks_window.isVisible():
            self._tasks_window.refresh()

    def set_punctuation(self, mode: str) -> None:
        if self.service is not None:
            self.service.set_punctuation(mode)
        self._refresh()

    def set_translation(self, target: str) -> None:
        """Translated dictation on or off; kept in the configuration, without restarting."""
        if self.config.dictation.translate_to != target:
            self.config.dictation.translate_to = target
            save_config(self.config, self.config_path)
        if self.service is not None:
            self.service.set_translation(target)
        self._refresh()

    def open_guide(self) -> None:
        """The guide of the first launch, again. It uses the microphone, the transcription and the
        dictation itself: the service is stopped, and starts again once the guide is closed."""
        if self._guide is not None:
            self._show_guide()
            return
        if self._loading is not None or self._occupied():
            self._announce(
                "Orapheo", tr("Je suis occupé : rouvrez le guide de démarrage quand j'aurai fini.")
            )
            return
        from orapheo.ui.wizard import WizardWindow

        if self.service is not None:
            self.service.stop()
            self.service = None
        self._guide = window = WizardWindow(copy.deepcopy(self.config), self.config_path, again=True)
        window.finished.connect(self._guide_closed)
        menu = QMenu()  # nothing else can be changed meanwhile
        menu.addAction(tr("Revenir au guide de démarrage")).triggered.connect(self._show_guide)
        menu.addSeparator()
        menu.addAction(tr("Quitter")).triggered.connect(self.quit)
        self._guide_menu = menu
        self.tray.setContextMenu(menu)
        self._set_state(TrayState.PAUSED)
        window.show()

    def _show_guide(self) -> None:
        self._guide.raise_()
        self._guide.activateWindow()

    def _guide_closed(self, _result: int) -> None:
        if self._guide is None:  # Orapheo is quitting
            return
        from orapheo.ui.wizard import engine_for_orapheo

        window, self._guide = self._guide, None
        engine = engine_for_orapheo(window, self.config_path)
        window.deleteLater()
        self.config = load_config(self.config_path)  # what the guide changed; its language
        self.tray.setContextMenu(self._build_menu())
        self._launch(self.config, engine)

    def open_settings(self) -> None:
        if self._guide is not None:
            self._show_guide()
            return
        from orapheo.ui.settings import SettingsDialog

        if self._settings is not None:
            self._settings.raise_()
            self._settings.activateWindow()
            return
        dialog = SettingsDialog(
            self.config,
            on_voice_recording=self._voice_recording,
            transcribe=self._transcribe_sample,
            running_engine=lambda: self.service.engine if self.service is not None else None,
            look_for_update=self.updater.look,
            on_quit=self.quit,
        )
        self._settings = dialog

        def done(result: int) -> None:
            self._settings = None
            if result:
                config = dialog.result_config()
                if key := dialog.new_api_key():
                    store_api_key(config.stt, key)
                if key := dialog.new_llm_api_key():
                    store_llm_api_key(config.llm, key)
                if key := dialog.new_tts_api_key():
                    store_tts_api_key(config.tts, key)
                renamed = config.wake.name != self.config.wake.name
                try:
                    dialog.apply_trust()  # before the restart: the servers approved are started
                except OSError:
                    log.exception("Approvals of the tool servers not saved")
                self.apply_config(config)
                if renamed and config.wake.enabled and config.wake.voice:
                    self._warn_name_not_recorded(config.wake.name)
            dialog.deleteLater()

        dialog.finished.connect(done)
        dialog.show()

    def started_again(self, token: str) -> None:
        """Orapheo started while it runs (any thread): its settings open."""
        self._signals.show_window.emit(token)

    def _started_again(self, token: str) -> None:
        if token and sys.platform == "linux":
            # Read by Qt when it brings the window forward, then removed. putenv: os.environ,
            # which Qt does not clean, would keep it for the programs started later.
            os.putenv("XDG_ACTIVATION_TOKEN", token)
        self.open_settings()
        if self._settings is not None:
            self._settings.raise_()
            self._settings.activateWindow()

    def offer_gnome_tray(self) -> None:
        """GNOME shows no tray icon by itself, and does not give the open windows: offer the
        extensions that do, one after the other."""
        if sys.platform != "linux" or self._gnome_tray is not None or self._guide is not None:
            return
        from orapheo.ui.gnome_tray import GnomeTrayWindow, GnomeWindowsWindow, wanted, windows_wanted

        # each one once per start: « Plus tard » means the next start
        if not self._gnome_offered and wanted():
            window = GnomeTrayWindow()
        elif self._gnome_offered < 2 and windows_wanted():
            window = GnomeWindowsWindow()
        else:
            return
        self._gnome_offered = 2 if isinstance(window, GnomeWindowsWindow) else 1
        self._gnome_tray = window

        def closed(_result: int) -> None:
            self._gnome_tray = None
            window.deleteLater()
            self.offer_gnome_tray()

        window.finished.connect(closed)
        window.show()

    def _warn_name_not_recorded(self, name: str) -> None:
        """A new name the user's voice is not recorded for: said, the wake is slower."""
        from orapheo.ui.voice import name_not_recorded

        if warning := name_not_recorded(name):
            self.tray.showMessage(
                "Orapheo",
                warning + " " + tr("Réglages › Écoute › « Enregistrer ma voix… »."),
                QSystemTrayIcon.MessageIcon.Warning,
                NOTIFY_MS * 2,
            )

    def _transcribe_sample(self, audio) -> str:
        """The microphone test of the settings: what the running dictation hears (any thread)."""
        service = self.service
        if service is None:
            raise RuntimeError(tr("l'assistant n'est pas lancé"))
        return service.transcribe_sample(audio)

    def _voice_recording(self, active: bool) -> None:
        """The user records the name: the listening pauses (it would wake up), then starts again
        with the new recording."""
        service = self.service
        if service is None:
            return
        if active:
            self._wake_before_recording = service.wake_active
            if self._wake_before_recording:
                service.set_wake(False)
        elif getattr(self, "_wake_before_recording", False):
            self._wake_before_recording = False
            service.set_wake(True)

    def open_journal(self) -> None:
        from orapheo.ui.journal import JournalWindow

        if self._journal is None:
            self._journal = JournalWindow()
        else:
            self._journal.reload()
        self._journal.show()
        self._journal.raise_()
        self._journal.activateWindow()

    def open_macros(self) -> None:
        from orapheo.ui.macros import MacrosWindow

        if self._macros_window is None:
            self._macros_window = MacrosWindow()
        else:
            self._macros_window.refresh()
        self._macros_window.show()
        self._macros_window.raise_()
        self._macros_window.activateWindow()

    def open_tasks(self) -> None:
        from orapheo.ui.tasks import TasksWindow

        if self._tasks_window is None:
            self._tasks_window = TasksWindow(lambda: getattr(self.service, "scheduler", None))
        else:
            self._tasks_window.refresh()
        self._tasks_window.show()
        self._tasks_window.raise_()
        self._tasks_window.activateWindow()

    def open_help(self) -> None:
        from orapheo.help import catalog_for
        from orapheo.ui.help import HelpWindow

        catalog = self.service.help_catalog() if self.service is not None else catalog_for(self.config)
        if self._help is None:
            self._help = HelpWindow(catalog)
        else:
            self._help.set_catalog(catalog)
        self._help.present()

    # --- confirmations (asked by the agent's thread) -------------------------------------

    def request_confirmation(self, request: str, action, tool) -> concurrent.futures.Future[str]:
        """Called on the agent's thread: the answer comes later, from the window."""
        future: concurrent.futures.Future[str] = concurrent.futures.Future()
        self._signals.confirm.emit(request, action, tool, future)
        return future

    def _on_confirm(self, request: str, action, tool, future: concurrent.futures.Future[str]) -> None:
        from orapheo.ui.confirm import ConfirmDialog

        if future.done():  # abandoned before the window could open
            return
        dialog = ConfirmDialog(request, action, tool)
        self._confirmations[future] = dialog

        def finished(_result: int) -> None:
            self._confirmations.pop(future, None)
            if not future.done():
                # abandoned at the same moment: nothing to answer
                with contextlib.suppress(concurrent.futures.InvalidStateError):
                    future.set_result(dialog.answer)
            dialog.deleteLater()

        dialog.finished.connect(finished)
        future.add_done_callback(self._signals.confirm_done.emit)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _on_confirm_done(self, future: concurrent.futures.Future[str]) -> None:
        dialog = self._confirmations.get(future)
        if dialog is not None:  # no answer in time, or answered by voice: close the question
            dialog.reject()

    # --- status ------------------------------------------------------------------------

    def _on_status(self, status: Status) -> None:
        if status.stage is Stage.NOTICE:  # a scheduled task: the state of the icon stays
            if status.lasting and not self._notifier.failed:
                self._notifier.show(status.raw, status.message, lasting=True)
                return
            icon = make_icon(TrayState.READY)
            self.tray.showMessage(status.raw or "Orapheo", status.message or status.text, icon, ANSWER_MS)
            self._tasks_changed()
            return
        if status.stage is Stage.RETRACTED:  # taken back: capture goes on, no answer to wait for
            self._thinking = max(0, self._thinking - 1)
            self._close_notice(status.raw)
            return
        if status.stage in (Stage.SLEEP, Stage.STANDBY):  # listening may have been switched by voice
            self._show_wake(self.service is not None and self.service.wake_active)
        if status.command:
            self._on_command_status(status)
        else:
            if status.stage in (Stage.TYPED, Stage.DICTATING) and status.text:
                self.last_text = status.text
            message = status.message or (status.text if status.stage is Stage.COMMAND else "")
            if message:
                self.tray.showMessage("Orapheo", message, make_icon(TrayState.READY), NOTIFY_MS)
        if status.stage is Stage.ERROR:
            self._fail(status.error)
            return
        state = STAGE_STATES.get(status.stage)
        if state is TrayState.LISTENING and status.command:
            state = TrayState.COMMAND
        if state is None:  # capture over
            state = self._idle_state()
        self.last_error = ""
        self._set_state(state)

    def _on_command_status(self, status: Status) -> None:
        if status.stage is Stage.REQUEST:
            self._thinking += 1
            self._show_notice(status.text)
        elif status.stage is Stage.ANSWER:
            self._thinking = max(0, self._thinking - 1)
            request = status.raw
            self._close_notice(request)
            self.last_command = f"« {request} » → {status.text or status.error}"
            icon = QSystemTrayIcon.MessageIcon.Warning if status.error else make_icon(TrayState.READY)
            title = f"« {request[:60]}{'…' if len(request) > 60 else ''} »"
            self.tray.showMessage(title, status.message, icon, ANSWER_MS)
            self._tasks_changed()  # the request may have scheduled or cancelled a task

    def free_for_restart(self) -> bool:
        """Nothing the user does or waits for would be cut by a restart (update): no dictation,
        request, conversation, question or voice, no task due soon, no settings being changed."""
        if self.state not in (TrayState.READY, TrayState.PAUSED, TrayState.ERROR):
            return False  # loading, listening, dictating, thinking, follow-up of a conversation
        if self._guide is not None or self._occupied():
            return False
        scheduler = getattr(self.service, "scheduler", None)
        if scheduler is not None:
            soon = time.time() + TASK_MARGIN_S
            if any(task.next_run <= soon for task in scheduler.tasks()):
                return False
        return True

    def _occupied(self) -> bool:
        """Something the user does or waits for would be lost with the service."""
        if self._thinking or self._confirmations or self._settings is not None:
            return True
        if self._macros_window is not None and self._macros_window.isVisible():
            return True
        service = self.service
        if service is not None and service.busy():
            return True
        works = getattr(service, "works", None)
        return works is not None and works.running  # Claude Code would be stopped

    def _announce(self, title: str, body: str) -> None:
        self.tray.showMessage(title, body, make_icon(TrayState.READY), NOTIFY_MS)

    def _show_notice(self, request: str) -> None:
        """Tell the user the request was heard and is being worked on."""
        body = f"« {request[:120]}{'…' if len(request) > 120 else ''} »"
        if self._notifier.failed:  # no notification daemon reachable over D-Bus: a tray message
            self.tray.showMessage(tr("Je réfléchis…"), body, make_icon(TrayState.THINKING), NOTIFY_MS)
            return
        self._notices.setdefault(request, []).append(
            self._notifier.show(tr("Je réfléchis…"), body, timeout_ms=THINKING_MS)
        )

    def _close_notice(self, request: str) -> None:
        notices = self._notices.get(request)
        if notices:
            self._notifier.close(notices.pop(0))
            if not notices:
                del self._notices[request]

    def _close_notices(self) -> None:
        for notices in self._notices.values():
            for notice in notices:
                self._notifier.close(notice)
        self._notices.clear()

    def _animate(self) -> None:
        self._phase += 1
        self.tray.setIcon(make_icon(self.state, self._phase))

    def _idle_state(self) -> TrayState:
        if self._thinking:  # a dictation ended while the agent still works
            return TrayState.THINKING
        return TrayState.PAUSED if self._paused else TrayState.READY

    def _fail(self, error: str) -> None:
        self.last_error = error
        self._set_state(TrayState.ERROR)
        self.tray.showMessage("Orapheo", error, QSystemTrayIcon.MessageIcon.Warning, NOTIFY_MS * 2)

    def _set_state(self, state: TrayState) -> None:
        self.state = state
        self._refresh()

    def _refresh(self) -> None:
        punctuation = self.service.punctuation if self.service else self.config.dictation.punctuation
        for mode, action in self.punct_actions.items():
            action.setChecked(mode == punctuation)
        from orapheo.dictation.translate import TARGET_LABELS

        target = self.service.translation if self.service else self.config.dictation.translate_to
        if target == self.config.language:
            target = ""
        for key, action in self.translate_actions.items():
            action.setChecked(key == target)
        label = TARGET_LABELS.get(target) if target else None
        translated = ", " + tr("traduite {target}").format(target=tr(label)) if label else ""
        self.state_action.setText(f"{self._label()} — {tr(PUNCTUATION_LABELS[punctuation])}{translated}")
        name = self.config.wake.name
        self.wake_action.setText(tr("Mains libres (dire « {name} »)").format(name=name))
        self.restart_action.setVisible(self.state is TrayState.ERROR)
        self.update_action.setText(self.updater.menu_text())
        self.update_action.setVisible(self.updater.available is not None)
        if self.state in ANIMATED:
            if not self._animation.isActive():
                self._phase = 0
                self._animation.start()
            self.tray.setIcon(make_icon(self.state, self._phase))
        else:
            self._animation.stop()
            self.tray.setIcon(make_icon(self.state))
        lines = [f"Orapheo {version_label()} — {self._label()}"]
        if self.state is TrayState.ERROR and self.last_error:
            lines.append(self.last_error)
        else:
            keys = self.config.hotkey
            command = key_label(keys.command_key) if keys.command_key else tr("désactivées")
            lines.append(
                tr("Dictée : {key} · {punctuation}").format(
                    key=key_label(keys.dictation_key), punctuation=tr(PUNCTUATION_LABELS[punctuation])
                )
            )
            lines.append(tr("Commandes : {key}").format(key=command))
            if self._wake_active():
                lines.append(
                    tr("Mains libres : dites « {name} » suivi de la demande").format(
                        name=self.config.wake.name
                    )
                )
        if self.last_text:
            lines.append(tr("Dernière dictée : {text}").format(text=self.last_text[:80]))
        if self.last_command:
            lines.append(tr("Dernière commande : {text}").format(text=self.last_command[:100]))
        self.tray.setToolTip("\n".join(lines))

    def _wake_active(self) -> bool:
        return self.service is not None and self.service.wake_active and not self._paused

    def _label(self) -> str:
        if self._guide is not None:
            return tr("Guide de démarrage ouvert")
        if self.state is TrayState.READY and self._wake_active():
            return tr("Veille (« {name} »)").format(name=self.config.wake.name)
        return tr(LABELS[self.state])


def run(config_path: Path | None = None) -> int:
    from orapheo.instance import acquire_instance_lock, ask_to_show, running_pid

    token = os.environ.pop("XDG_ACTIVATION_TOKEN", "")  # for one window: not for our children
    app = QApplication(sys.argv)
    app.setApplicationName("Orapheo")
    app.setDesktopFileName("orapheo")  # matches the launcher installed by ``orapheo setup``
    if not acquire_instance_lock():
        if ask_to_show(token):
            return 0
        from PySide6.QtWidgets import QMessageBox

        message = tr("Orapheo est déjà lancé (processus {pid}).").format(pid=running_pid() or "?")
        print(message, file=sys.stderr)
        QMessageBox.information(None, "Orapheo", message)
        return 1
    from orapheo.install import startup_problem

    if problem := startup_problem():  # before anything loads onnxruntime
        from PySide6.QtWidgets import QMessageBox

        print(problem, file=sys.stderr)
        QMessageBox.critical(None, "Orapheo", problem)
        return 1
    from orapheo.ui.theme import SystemTheme

    SystemTheme(app)  # parented to the application: follows the desktop's light/dark theme
    from orapheo.wizard import state as wizard_state

    engine = None
    if wizard_state.opening() is not wizard_state.Opening.NO:
        from orapheo.ui.wizard import first_launch

        if token and sys.platform == "linux":
            os.putenv("XDG_ACTIVATION_TOKEN", token)  # the guide's window (as _started_again)
        try:
            start, engine = first_launch(app, config_path)
        except Exception:  # Orapheo starts all the same
            log.exception("The guide of the first launch failed")
            start = True
        if not start:
            return 0
    return serve(app, config_path, engine)


def serve(app: QApplication, config_path: Path | None = None, engine=None) -> int:
    """The icon and the service, until « Quitter ». The instance's lock is held already."""
    import signal

    from orapheo.instance import listen_to_show

    app.setQuitOnLastWindowClosed(False)
    if not QSystemTrayIcon.isSystemTrayAvailable():
        log.warning("No system tray found: the icon may not be visible")
    tray = TrayApp(config_path)
    channel = None
    try:
        channel = listen_to_show(tray.started_again)
    except OSError:
        log.exception("Starting Orapheo again will not open its settings")
    tray.start(engine)
    QTimer.singleShot(TRAY_CHECK_MS, tray.offer_gnome_tray)

    # Ctrl+C in the terminal: Qt's event loop must wake up regularly for Python to see it.
    signal.signal(signal.SIGINT, lambda *_: tray.quit())
    signal.signal(signal.SIGTERM, lambda *_: tray.quit())
    timer = QTimer()
    timer.start(500)
    timer.timeout.connect(lambda: None)
    code = app.exec()
    if channel is not None:
        channel.stop()
    return code
