import os
import time
from typing import ClassVar

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from orapheo.config import Config, load_config  # noqa: E402
from orapheo.dictation.pipeline import Stage, Status  # noqa: E402
from orapheo.ui.icons import TrayState, make_icon  # noqa: E402
from orapheo.ui.settings import SettingsDialog  # noqa: E402
from orapheo.ui.tray import TrayApp  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture(autouse=True)
def no_system_applications(monkeypatch):
    """The settings window lists the installed applications: none here, unless a test gives some."""
    from orapheo.ui import settings

    monkeypatch.setattr(settings, "installed_apps", lambda: [])
    monkeypatch.setattr(settings, "default_app_id", lambda mime: None)


@pytest.fixture(autouse=True)
def no_user_macros(monkeypatch, tmp_path):
    """The tray lists the macros: those of the test, never the user's file."""
    from orapheo.agent import macros

    monkeypatch.setattr(macros, "default_macros_path", lambda: tmp_path / "macros.toml")


class FakeNotifier:
    def __init__(self):
        self.failed = False
        self.shown: list[tuple[str, str]] = []
        self.closed: list[int] = []

    def show(self, summary, body="", *, timeout_ms=0, lasting=False):
        import concurrent.futures

        self.shown.append((summary, body))
        future = concurrent.futures.Future()
        future.set_result(len(self.shown))
        return future

    def close(self, shown):
        self.closed.append(shown.result())

    def shutdown(self):
        pass


@pytest.fixture(autouse=True)
def no_desktop_notifications(monkeypatch):
    """The « je réfléchis » notices go over D-Bus: never to the real desktop from the tests."""
    from orapheo.ui import tray

    monkeypatch.setattr(tray, "Notifier", FakeNotifier)


def test_every_state_has_an_icon(qapp):
    for state in TrayState:
        assert not make_icon(state).isNull()


# --- settings window -------------------------------------------------------------------------


def test_settings_roundtrip_keeps_custom_values(qapp):
    c = Config()
    c.stt.model = "my-custom-model"  # not in the list
    c.audio.input_device = "Razer"  # not among the detected microphones
    c.hotkey.dictation_key = "KEY_F13"
    c.dictation.vocabulary = ["Orapheo", "Jean"]
    c.dictation.replacements = ["gite hub = GitHub"]
    dialog = SettingsDialog(c, microphones=["Built-in"])
    assert dialog.result_config() == c
    assert dialog.new_api_key() is None


def test_settings_changes_are_returned(qapp):
    dialog = SettingsDialog(Config(), microphones=["Built-in", "USB mic"])
    dialog.language.setCurrentIndex(dialog.language.findData("en"))
    dialog.punct_auto.setChecked(True)
    dialog.nonbreaking.setChecked(False)
    dialog.vocabulary.setPlainText(" pytest \n\nVS Code\n")
    dialog.engine.setCurrentIndex(dialog.engine.findData("openai"))
    dialog.api_key.setText(" sk-123 ")
    dialog.microphone.setCurrentIndex(dialog.microphone.findData("USB mic"))
    dialog.hotkey.setCurrentIndex(dialog.hotkey.findData("KEY_PAUSE"))
    c = dialog.result_config()
    assert c.language == "en"
    assert c.dictation.punctuation == "auto" and not c.dictation.nonbreaking_spaces
    assert c.dictation.vocabulary == ["pytest", "VS Code"]
    assert c.stt.engine == "openai" and dialog.engine_pages.currentIndex() == 1
    assert c.audio.input_device == "USB mic" and c.hotkey.dictation_key == "KEY_PAUSE"
    assert dialog.new_api_key() == "sk-123"
    assert dialog.language_note.isHidden()  # English is supported
    assert c.tts.voice == "cosette"  # the voice of the language chosen
    dialog.language.setCurrentIndex(dialog.language.findData("de"))
    assert not dialog.language_note.isHidden()


# --- tray ------------------------------------------------------------------------------------


class FakeService:
    instances: ClassVar[list["FakeService"]] = []

    def __init__(self, config, on_status, *, engine=None, confirm=None):
        self.config, self.on_status, self.confirm = config, on_status, confirm
        self.engine = engine
        self.fail = None
        self.paused = False
        self.punctuation = config.dictation.punctuation
        self.translation = config.dictation.translate_to
        self.started = self.stopped = False
        FakeService.instances.append(self)

    def load(self):
        if self.fail:
            raise self.fail
        if self.engine is None:
            self.engine = object()

    def start(self):
        self.started = True

    def stop(self, *, keep_engine=False):
        self.stopped, self.kept_engine = True, keep_engine

    def set_paused(self, paused):
        self.paused = paused

    def set_punctuation(self, mode):
        self.punctuation = mode

    def set_translation(self, target):
        self.translation = target

    @property
    def wake_active(self):
        return getattr(self, "_wake", self.config.wake.enabled)

    def set_wake(self, enabled, *, close_mic=False):
        self._wake = enabled
        return ""


@pytest.fixture
def tray(qapp, tmp_path):
    FakeService.instances = []
    app = TrayApp(tmp_path / "config.toml", service_factory=FakeService, load_in_thread=False)
    app.start()
    qapp.processEvents()
    yield app
    app.tray.hide()


def test_started_with_the_transcription_of_the_guide(qapp, tmp_path):
    FakeService.instances = []
    engine = object()
    app = TrayApp(tmp_path / "config.toml", service_factory=FakeService, load_in_thread=False)
    app.start(engine)
    qapp.processEvents()
    assert app.service.engine is engine  # not loaded a second time
    app.tray.hide()


def test_update_result_said_by_the_tray_at_start(qapp, tmp_path, monkeypatch):
    """Said once the tray icon exists: said before, it stopped the version put back."""
    from orapheo import update_install

    update_install.state_dir().mkdir(parents=True, exist_ok=True)
    (update_install.state_dir() / update_install.FAILED_FILE).write_text("99.0.0\nstart-exit\n")
    said = []
    monkeypatch.setattr(TrayApp, "_announce", lambda self, title, body: said.append((title, self.tray)))
    app = TrayApp(tmp_path / "config.toml", service_factory=FakeService, load_in_thread=False)
    app.start()
    deadline = time.monotonic() + 5
    while not said and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    assert said == [("La mise à jour vers Orapheo 99.0.0 a échoué", app.tray)]
    app.tray.hide()
    app.updater.stop()


def test_tray_starts_the_service(tray):
    assert tray.state is TrayState.READY
    assert tray.service is FakeService.instances[0] and tray.service.started


def test_tray_follows_dictation_status(qapp, tray):
    tray.service.on_status(Status(Stage.LISTENING))
    qapp.processEvents()
    assert tray.state is TrayState.LISTENING
    tray.service.punctuation = "auto"  # switched by voice, before the status is sent
    tray.service.on_status(Status(Stage.TYPED, text="Bonjour.", message="ponctuation automatique"))
    qapp.processEvents()
    assert tray.state is TrayState.READY and tray.last_text == "Bonjour."
    assert tray.punct_actions["auto"].isChecked()
    tray.service.on_status(Status(Stage.ERROR, error="micro débranché"))
    qapp.processEvents()
    assert tray.state is TrayState.ERROR and "micro débranché" in tray.tray.toolTip()


def test_pause_and_punctuation_menu(tray):
    tray.active_action.setChecked(False)
    assert tray.service.paused and tray.state is TrayState.PAUSED
    tray.active_action.setChecked(True)
    assert not tray.service.paused and tray.state is TrayState.READY
    tray.punct_actions["auto"].trigger()
    assert tray.service.punctuation == "auto"


def test_translation_menu_kept_in_the_configuration(tray):
    from orapheo.config import load_config

    tray.config.language = "fr"
    tray.translate_actions["en"].trigger()
    assert tray.service.translation == "en" and tray.translate_actions["en"].isChecked()
    assert load_config(tray.config_path).dictation.translate_to == "en"
    assert "traduite en anglais" in tray.state_action.text()
    tray.translate_actions[""].trigger()
    assert tray.service.translation == "" and "traduite" not in tray.state_action.text()


def test_apply_config_saves_and_keeps_the_engine(qapp, tray):
    first = tray.service
    new = Config()
    new.dictation.vocabulary = ["Jean"]
    tray.apply_config(new)
    qapp.processEvents()
    assert first.stopped
    assert tray.service is not first and tray.service.engine is first.engine
    assert first.kept_engine
    assert load_config(tray.config_path).dictation.vocabulary == ["Jean"]
    other = Config()
    other.stt.model = "small"
    tray.apply_config(other)
    qapp.processEvents()
    assert tray.service.engine is not first.engine
    assert not FakeService.instances[-2].kept_engine  # its memory freed before the next one loads


def test_failed_start_shows_error_and_can_restart(qapp, tmp_path):
    FakeService.instances = []

    def factory(*args, **kw):
        service = FakeService(*args, **kw)
        if len(FakeService.instances) == 1:
            service.fail = RuntimeError("no /dev/uinput")
        return service

    app = TrayApp(tmp_path / "c.toml", service_factory=factory, load_in_thread=False)
    app.start()
    qapp.processEvents()
    assert app.state is TrayState.ERROR and app.service is None
    assert "uinput" in app.last_error and app.restart_action.isVisible()
    app.restart_action.trigger()
    qapp.processEvents()
    assert app.state is TrayState.READY and app.service is not None
    app.tray.hide()


def test_settings_applied_during_load_are_kept(qapp, tray):
    tray._loading = object()  # a load is running
    new = Config()
    new.hotkey.dictation_key = "KEY_PAUSE"
    tray._launch(new, None)
    assert tray._pending is new
    tray._loading = None


def test_voice_command_states_and_answer(qapp, tray, monkeypatch):
    shown = []
    monkeypatch.setattr(tray.tray, "showMessage", lambda *args: shown.append(args))
    send = tray.service.on_status
    send(Status(Stage.LISTENING, command=True))
    qapp.processEvents()
    assert tray.state is TrayState.COMMAND
    send(Status(Stage.REQUEST, text="ouvre Documents", command=True))
    qapp.processEvents()
    assert tray.state is TrayState.THINKING
    send(Status(Stage.LISTENING))  # a dictation while the agent works
    send(Status(Stage.TYPED, text="Bonjour."))
    qapp.processEvents()
    assert tray.state is TrayState.THINKING and shown == []
    body = "C'est ouvert.\n✓ ouverture « ~/Documents » : fait"
    send(Status(Stage.ANSWER, text="C'est ouvert.", message=body, raw="ouvre Documents", command=True))
    qapp.processEvents()
    assert tray.state is TrayState.READY
    ((title, message, _icon, _ms),) = shown
    assert title == "« ouvre Documents »" and message == body
    assert "Dernière commande : « ouvre Documents » → C'est ouvert." in tray.tray.toolTip()
    assert "Commandes : Maj droite" in tray.tray.toolTip()
    assert tray._notifier.shown == [("Je réfléchis…", "« ouvre Documents »")]
    assert tray._notifier.closed == [1]  # withdrawn when the answer came


def test_thinking_notices_follow_each_request(qapp, tray, monkeypatch):
    shown = []
    monkeypatch.setattr(tray.tray, "showMessage", lambda *args: shown.append(args))
    send = tray.service.on_status
    send(Status(Stage.REQUEST, text="a", command=True))
    send(Status(Stage.REQUEST, text="b", command=True))
    send(Status(Stage.ANSWER, text="B.", raw="b", command=True))
    assert tray._notifier.closed == [2]
    tray._notifier.failed = True  # no notification daemon: a short tray message instead
    send(Status(Stage.REQUEST, text="c", command=True))
    assert shown[-1][:2] == ("Je réfléchis…", "« c »")
    tray.quit()
    assert tray._notifier.closed == [2, 1]  # what was still shown is withdrawn


def test_lasting_notice_does_not_vanish(qapp, tray, monkeypatch):
    messages = []
    monkeypatch.setattr(tray.tray, "showMessage", lambda *args: messages.append(args))
    notice = Status(Stage.NOTICE, raw="Transcription ralentie", message="Carte.", lasting=True)
    tray.service.on_status(notice)
    assert tray._notifier.shown == [("Transcription ralentie", "Carte.")] and not messages
    tray._notifier.failed = True  # no notification daemon: a tray message instead
    tray.service.on_status(notice)
    assert messages[0][:2] == ("Transcription ralentie", "Carte.")


def test_lasting_notification_sent_as_critical(monkeypatch):
    from types import SimpleNamespace

    from orapheo.ui import notify

    notifier, calls = notify.Notifier(), []
    monkeypatch.setattr(notifier, "_call", lambda *a: calls.append(a) or SimpleNamespace(body=[1]))
    notifier._notify("a", "b", 4000, True)
    notifier._notify("a", "b", 4000)
    (*_, hints, timeout), (*_, usual, usual_timeout) = calls[0][2], calls[1][2]
    assert timeout == 0 and hints["urgency"] == ("y", 2) and hints["transient"] == ("b", False)
    assert usual_timeout == 4000 and usual["urgency"] == ("y", 0)


def test_thinking_icon_is_animated(qapp, tray):
    tray.service.on_status(Status(Stage.REQUEST, text="a", command=True))
    assert tray._animation.isActive()
    phase = tray._phase
    tray._animate()
    assert tray._phase == phase + 1
    tray.service.on_status(Status(Stage.ANSWER, text="A.", raw="a", command=True))
    assert not tray._animation.isActive() and tray.state is TrayState.READY


def test_failed_command_does_not_put_the_tray_in_error(qapp, tray, monkeypatch):
    monkeypatch.setattr(tray.tray, "showMessage", lambda *args: None)
    tray.service.on_status(Status(Stage.REQUEST, text="x", command=True))
    tray.service.on_status(Status(Stage.ANSWER, error="No language model answered", raw="x", command=True))
    qapp.processEvents()
    assert tray.state is TrayState.READY and "No language model" in tray.last_command


def _ask_confirmation(qapp, tray):
    from orapheo.agent.agent import Action
    from orapheo.agent.tools import Tool

    action = Action("trash_path", {"path": "~/Documents/a.txt"}, model="nvidia/x")
    future = tray.service.confirm("jette a.txt", action, Tool("trash_path", "", {}, "files"))
    qapp.processEvents()
    (dialog,) = tray._confirmations.values()
    return future, dialog


def test_confirmation_window(qapp, tray):
    future, dialog = _ask_confirmation(qapp, tray)
    assert dialog.isVisible() and dialog.refuse_button.isDefault()
    dialog.session_button.click()
    qapp.processEvents()
    assert future.result(timeout=1) == "session" and tray._confirmations == {}

    future, dialog = _ask_confirmation(qapp, tray)
    dialog.reject()  # Escape or window closed
    assert future.result(timeout=1) == "no"


def test_unanswered_confirmation_window_closes(qapp, tray):
    future, dialog = _ask_confirmation(qapp, tray)
    future.cancel()  # the agent gave up waiting
    qapp.processEvents()
    assert not dialog.isVisible() and tray._confirmations == {}


def test_confirmation_window_closes_when_answered_by_voice(qapp, tray):
    future, dialog = _ask_confirmation(qapp, tray)
    future.set_result("yes")  # « oui » heard
    qapp.processEvents()
    assert not dialog.isVisible() and tray._confirmations == {}
    assert future.result() == "yes"  # the window did not change the answer


def test_quit_refuses_pending_confirmations(qapp, tray, monkeypatch):
    monkeypatch.setattr(QtWidgets.QApplication, "quit", lambda *args: None)
    future, _dialog = _ask_confirmation(qapp, tray)
    tray.quit()
    assert future.result(timeout=1) == "no"


def test_settings_voice_commands_and_permissions(qapp):
    c = Config()
    c.hotkey.command_key = ""
    c.llm.models = ["a/b:free", "c/d"]
    c.permissions.models["vendor/*"] = {"risky": "allow", "tools": {"trash_path": "deny"}}
    dialog = SettingsDialog(c, microphones=[])
    assert dialog.result_config() == c  # nothing added to profiles that follow the global levels
    assert dialog.new_llm_api_key() is None

    dialog.command_key.setCurrentIndex(dialog.command_key.findData("KEY_RIGHTSHIFT"))
    dialog.llm_models.setPlainText(" x/y \n\n")
    dialog.llm_api_key.setText(" sk-or ")
    dialog.max_turns.setValue(4)
    dialog.perm_risky.setCurrentIndex(dialog.perm_risky.findData("confirm"))
    row = dialog.add_profile("", {})
    dialog.profiles.item(row, 0).setText("ollama/*")
    dialog.profiles.cellWidget(row, 1).setCurrentIndex(1)  # safe: avec confirmation
    r = dialog.result_config()
    assert r.hotkey.command_key == "KEY_RIGHTSHIFT"
    assert r.llm.models == ["x/y"] and r.llm.max_turns == 4
    assert dialog.new_llm_api_key() == "sk-or"
    assert r.permissions.risky == "confirm"
    assert r.permissions.models["ollama/*"] == {"safe": "confirm"}  # risky follows the global level
    assert r.permissions.models["vendor/*"] == {"risky": "allow", "tools": {"trash_path": "deny"}}


def test_settings_always_asked_and_stricter_fallbacks(qapp):
    c = Config()
    c.llm.models = ["a/main", "b/fallback"]
    c.permissions.models["a/main"] = {"risky": "allow"}
    c.permissions.models["b/fallback"] = {"risky": "confirm"}
    dialog = SettingsDialog(c, microphones=[])
    assert dialog.confirm_power.isChecked() and dialog.confirm_stop.isChecked()  # default: asked
    assert "b/fallback (à risque : avec confirmation)" in dialog.fallback_note.text()
    assert not dialog.fallback_note.isHidden()
    dialog.llm_models.setPlainText("b/fallback\na/main")  # the restricted one first: nothing to say
    assert dialog.fallback_note.isHidden()
    dialog.confirm_power.setChecked(False)
    r = dialog.result_config()
    assert r.permissions.tools["power_action"] == "allow"
    assert r.permissions.tools["signal_process"] == "confirm"
    assert dialog.confirm_irreversible.isChecked() and r.permissions.confirm_irreversible
    dialog.confirm_irreversible.setChecked(False)
    assert not dialog.result_config().permissions.confirm_irreversible


def test_settings_claude_code_off_until_asked(qapp):
    dialog = SettingsDialog(Config(), microphones=[])
    assert not dialog.claude_code.isChecked() and not dialog.claude_code_mode.isEnabled()
    dialog.claude_code.setChecked(True)
    assert dialog.claude_code_mode.isEnabled()
    r = dialog.result_config().claude_code
    assert r.enabled and r.mode == "auto"


def test_confirm_dialog_says_why_and_hides_the_session_button_when_it_holds_once(qapp):
    from orapheo.agent.agent import Action
    from orapheo.agent.tools import Tool
    from orapheo.ui.confirm import ConfirmDialog

    tool = Tool("power_action", "", {}, server="session")
    action = Action("power_action", {"action": "poweroff"}, model="m", why="Éteindre… est demandé.")
    dialog = ConfirmDialog("éteins", action, tool)
    texts = [label.text() for label in dialog.findChildren(QtWidgets.QLabel)]
    assert "Éteindre… est demandé." in texts
    assert dialog.session_button.isHidden()
    action.for_session = True
    assert not ConfirmDialog("éteins", action, tool).session_button.isHidden()


def test_builtin_profiles_cannot_be_removed(qapp):
    dialog = SettingsDialog(Config(), microphones=[])
    dialog.profiles.setCurrentCell(0, 0)
    assert not dialog.remove_profile_button.isEnabled()
    row = dialog.add_profile("mine/*", {})
    dialog.profiles.setCurrentCell(row, 0)
    assert dialog.remove_profile_button.isEnabled()
    dialog.remove_profile_button.click()
    assert "mine/*" not in dialog.result_config().permissions.models


@pytest.mark.skipif(os.name == "nt", reason="recommended applications: Linux only for now")
def test_settings_desktop(qapp):
    from orapheo.desktop.applications import App

    applications = [
        App("org.mozilla.firefox.desktop", None, "Firefox", categories=["Network", "WebBrowser"]),
        App("wavebox.desktop", None, "Wavebox", categories=["Network", "WebBrowser"]),
        App("chromium.desktop", None, "Chromium", categories=["WebBrowser"]),
    ]
    defaults = {"x-scheme-handler/https": "wavebox.desktop"}
    c = Config()
    dialog = SettingsDialog(c, microphones=[], applications=applications, system_defaults=defaults)
    assert dialog.result_config() == c
    browser = dialog.app_choices["browser"]
    assert [browser.itemText(i) for i in range(browser.count())] == [
        "Firefox (recommandée)",
        "Application par défaut du système (Wavebox)",
        "Chromium",
        "Wavebox",
    ]
    spreadsheet = dialog.app_choices["spreadsheet"].itemText(0)
    assert spreadsheet == "aucune, par défaut — recommandée : LibreOffice Calc, non installée"
    browser.setCurrentIndex(browser.findData("system"))
    dialog.confirm_reading.setChecked(False)
    dialog.never_read.setText("keepassxc, , Bitwarden ")
    dialog.read_windows.setChecked(False)
    assert dialog.never_read.isEnabled()  # also for the window in front given with a request
    dialog.window_context.setChecked(False)
    dialog.show_activity.setChecked(False)
    assert not dialog.never_read.isEnabled()
    r = dialog.result_config()
    assert r.desktop.apps == {"browser": "system"} and not r.desktop.read_windows
    assert not r.desktop.window_context and not r.desktop.show_activity
    assert r.desktop.never_read == ["keepassxc", "Bitwarden"]
    assert r.permissions.tools["read_window"] == "allow"
    assert "L'assistant lit ses fenêtres et agit dedans" not in dialog.app_status["browser"].text()
    assert "Wavebox : l'assistant la lance, mais ne lit peut-être pas" in dialog.app_status["browser"].text()
    browser.setCurrentIndex(0)
    assert "L'assistant lit ses fenêtres et agit dedans" in dialog.app_status["browser"].text()
    spreadsheet_line = dialog.app_status["spreadsheet"].text()
    assert "Aucune application pour cet usage" in spreadsheet_line
    assert "Recommandée : LibreOffice Calc, à installer" in spreadsheet_line


def test_settings_mail_with_gmail(qapp, monkeypatch):
    from mcp.server.mcpserver.exceptions import ToolError

    from orapheo import gmailweb
    from orapheo.desktop.applications import App

    thunderbird = App("org.mozilla.Thunderbird.desktop", None, "Thunderbird", categories=["Email"])
    geary = App("org.gnome.Geary.desktop", None, "Geary", categories=["Email"])
    firefox = App("org.mozilla.firefox.desktop", None, "Firefox", categories=["WebBrowser"])
    c = Config()
    dialog = SettingsDialog(c, microphones=[], applications=[thunderbird, geary, firefox])
    mail = dialog.app_choices["mail"]
    assert mail.itemText(mail.findData("gmail")) == "Gmail (dans le navigateur)"
    assert dialog._gmail_box_widget.isHidden()  # no account asked for Thunderbird
    assert "avec Thunderbird" in dialog.app_status["mail"].text()
    mail.setCurrentIndex(mail.findData(geary.id))
    assert "qu'avec Thunderbird ou Gmail : Geary sera seulement lancée" in dialog.app_status["mail"].text()
    mail.setCurrentIndex(mail.findData("gmail"))
    assert not dialog._gmail_box_widget.isHidden()
    assert "dans Gmail, ouvert dans le navigateur (Firefox)" in dialog.app_status["mail"].text()
    assert dialog.desktop_problem()  # no address yet: not saved
    dialog.accept()
    assert dialog.result() == 0 and "donnez l'adresse du compte" in dialog.gmail_result.text()
    dialog.gmail.setText(" Nom@Gmail.com ")
    assert not dialog.desktop_problem()
    r = dialog.result_config()
    assert r.desktop.gmail == "nom@gmail.com" and "mail" not in r.desktop.apps

    async def signed_in(account):
        assert account == "nom@gmail.com"
        return "Nom Prénom"

    monkeypatch.setattr(gmailweb, "signed_in", signed_in)
    dialog.check_gmail()
    for _ in range(200):
        qapp.processEvents()
        if dialog.gmail_check.isEnabled():
            break
        time.sleep(0.01)
    assert "Compte connecté dans le navigateur : Nom Prénom" in dialog.gmail_result.text()

    async def login(account):
        raise ToolError(gmailweb.LOGIN)

    monkeypatch.setattr(gmailweb, "signed_in", login)
    dialog.check_gmail()
    for _ in range(200):
        qapp.processEvents()
        if dialog.gmail_check.isEnabled():
            break
        time.sleep(0.01)
    assert "pas connecté à ce compte" in dialog.gmail_result.text()

    # saved with Gmail: shown chosen again; Thunderbird chosen again: the address goes
    dialog = SettingsDialog(r, microphones=[], applications=[thunderbird, geary, firefox])
    assert dialog.app_choices["mail"].currentData() == "gmail" and dialog.result_config() == r
    dialog.app_choices["mail"].setCurrentIndex(0)
    assert dialog.result_config().desktop.gmail == ""


@pytest.mark.skipif(os.name == "nt", reason="Linux launchers")
def test_settings_desktop_links_to_the_catalog(qapp, monkeypatch):
    from pathlib import Path

    from PySide6.QtWidgets import QLabel

    from orapheo import catalog
    from orapheo.desktop.applications import App
    from orapheo.ui import settings

    plugins = {"gimp": (True, "greffon installé dans GIMP 3.0")}
    monkeypatch.setattr(settings, "plugin_state", lambda server, **_: plugins.get(server.key, (True, "")))

    gimp = App("org.gimp.GIMP.desktop", Path("/x/gimp.desktop"), "GIMP", categories=["RasterGraphics"])
    writer = App(
        "libreoffice-writer.desktop", Path("/x/w.desktop"), "LibreOffice Writer", categories=["WordProcessor"]
    )
    dialog = SettingsDialog(Config(), microphones=[], applications=[gimp, writer])
    line = dialog.app_status["image_editor"].text()
    assert "L'assistant lit ses fenêtres" in line
    assert "GIMP a ses propres outils pour l'assistant" in line and "href='catalog:gimp'" in line
    assert "LibreOffice a ses propres outils" in dialog.app_status["word_processor"].text()
    calc = App(
        "libreoffice-calc.desktop", Path("/x/c.desktop"), "LibreOffice Calc", categories=["Spreadsheet"]
    )
    impress = App(
        "libreoffice-impress.desktop",
        Path("/x/i.desktop"),
        "LibreOffice Impress",
        categories=["Presentation"],
    )
    dialog = SettingsDialog(Config(), microphones=[], applications=[gimp, writer, calc, impress])
    assert "LibreOffice a ses propres outils" in dialog.app_status["spreadsheet"].text()
    assert "LibreOffice a ses propres outils" in dialog.app_status["presentation"].text()
    assert (
        "traitement de texte, tableur, présentations."
        in dialog._catalog_frames["libreoffice"].findChild(QLabel).text()
    )
    assert (
        "Choisi dans l'onglet « Bureau » : retouche d'images."
        in dialog._catalog_frames["gimp"].findChild(QLabel).text()
    )
    dialog.show_catalog_card("catalog:libreoffice")
    dialog.show_catalog_card("catalog:gimp")
    assert dialog._tabs.currentWidget() is dialog._servers_page
    assert not dialog._catalog_list.frames["gimp"].isHidden()  # its card shown, chosen in the list
    assert dialog._catalog_list.keys[dialog._catalog_list.names.currentRow()] == "gimp"
    dialog._catalog.append("gimp")  # added, not yet approved
    dialog._fill_servers()
    assert (
        "Les outils de GIMP sont ajoutés, en attente de votre accord"
        in dialog.app_status["image_editor"].text()
    )
    dialog._decide("gimp", ("add", catalog.spec_of(catalog.GIMP)))
    assert "GIMP est piloté par ses propres outils" in dialog.app_status["image_editor"].text()
    plugins["gimp"] = (False, "greffon pas encore installé dans GIMP")  # approved, plugin missing
    dialog._fill_servers()
    assert (
        "Les outils de GIMP sont ajoutés, mais : greffon pas encore installé dans GIMP."
        in dialog.app_status["image_editor"].text()
    )


@pytest.mark.skipif(os.name == "nt", reason="Linux launchers")
def test_settings_vs_code_chosen_without_its_extension(qapp, monkeypatch):
    """VSCodium's extension is not VS Code's (asked by the user on 19 December 2026): VS Code
    chosen in « Bureau » is driven only once its own extension is installed."""
    from pathlib import Path

    from orapheo import catalog
    from orapheo.desktop.applications import App
    from orapheo.ui import settings

    def plugin_state(server, app=None, **_):
        if app is not None and "codium" not in app.name.lower():
            return False, "extension de l'assistant pas encore installée dans VS Code"
        return True, "extension de l'assistant 0.1.3 installée dans VSCodium"

    monkeypatch.setattr(settings, "plugin_state", plugin_state)
    code = App(
        "com.microsoft.VSCode.desktop",
        Path("/x/code.desktop"),
        "Visual Studio Code",
        categories=["TextEditor"],
    )
    codium = App(
        "com.visualstudio.CodeOSS.desktop", Path("/x/codium.desktop"), "VSCodium", categories=["TextEditor"]
    )
    dialog = SettingsDialog(Config(), microphones=[], applications=[code, codium])
    dialog._decide("vscode", ("add", catalog.spec_of(catalog.VSCODE)))
    box = dialog.app_choices["text_editor"]
    box.setCurrentIndex(box.findData(code.id))
    assert (
        "Les outils de VSCodium / VS Code sont ajoutés, mais : extension de l'assistant pas encore "
        "installée dans VS Code." in dialog.app_status["text_editor"].text()
    )
    box.setCurrentIndex(box.findData(codium.id))
    assert "VSCodium / VS Code est piloté par ses propres outils" in dialog.app_status["text_editor"].text()


@pytest.mark.skipif(os.name == "nt", reason="Linux launchers")
def test_settings_word_processor_driven_by_its_tools(qapp, monkeypatch):
    from orapheo import connectors
    from orapheo.desktop.applications import App

    monkeypatch.setattr(connectors, "server_command", lambda connector, app: ["/x/wordcraft-cli"])
    wordcraft = App("ai.storyteller.wordcraft.desktop", None, "WordCraft", categories=["WordProcessor"])
    dialog = SettingsDialog(Config(), microphones=[], applications=[wordcraft])
    combo = dialog.app_choices["word_processor"]
    assert combo.itemText(combo.findData(wordcraft.id)) == "WordCraft — piloté par ses propres outils"
    combo.setCurrentIndex(combo.findData("system"))
    assert "choisissez-le comme traitement de texte" in dialog.app_status["word_processor"].text()
    combo.setCurrentIndex(combo.findData(wordcraft.id))
    status = dialog.app_status["word_processor"].text()
    assert "WordCraft piloté par ses outils ; il enregistre dans ~/" in status
    assert "ne lit peut-être pas" not in status  # driven by its tools
    assert dialog.result_config().desktop.apps == {"word_processor": wordcraft.id}


@pytest.mark.skipif(os.name == "nt", reason="Linux launchers")
def test_settings_no_other_tools_suggested_once_the_chosen_ones_are_added(qapp, monkeypatch):
    from pathlib import Path

    from orapheo import connectors
    from orapheo.desktop.applications import App

    monkeypatch.setattr(connectors, "server_command", lambda connector, app: ["/x/wordcraft-cli"])
    wordcraft = App("ai.storyteller.wordcraft.desktop", None, "WordCraft", categories=["WordProcessor"])
    writer = App(
        "libreoffice-writer.desktop", Path("/x/w.desktop"), "LibreOffice Writer", categories=["WordProcessor"]
    )
    dialog = SettingsDialog(Config(), microphones=[], applications=[wordcraft, writer])
    assert "choisissez-le comme traitement de texte" in dialog.app_status["word_processor"].text()
    config = Config()
    config.mcp.catalog = ["libreoffice"]  # LibreOffice's tools added: WordCraft no longer suggested
    dialog = SettingsDialog(config, microphones=[], applications=[wordcraft, writer])
    status = dialog.app_status["word_processor"].text()
    assert "WordCraft" not in status and "LibreOffice" in status


def test_settings_filler_delay(qapp):
    c = Config()
    dialog = SettingsDialog(c, microphones=[], applications=[])
    assert dialog.filler_delay.value() == 3 and dialog.result_config() == c
    dialog.filler_delay.setValue(0)
    assert dialog.result_config().tts.filler_delay_s == 0
    dialog.speech.setChecked(False)
    assert not dialog.filler_delay.isEnabled()


# --- theme -----------------------------------------------------------------------------------


def test_theme_switches_between_dark_and_light(qapp):
    from orapheo.ui.theme import SystemTheme

    theme = SystemTheme(qapp)
    try:
        theme.apply(1)
        assert theme.dark and qapp.palette().window().color().lightness() < 60
        theme.apply(2)
        assert theme.dark is False and qapp.palette().window().color().lightness() > 180
        theme.apply(0)  # no preference: light
        assert theme.dark is False
    finally:
        qapp.setPalette(qapp.style().standardPalette())


def test_portal_value_unwrapping():
    from orapheo.ui.theme import _unwrap

    class Variant:
        def __init__(self, value):
            self.value = value

        def variant(self):
            return self.value

    assert _unwrap(Variant(Variant(1))) == 1
    assert _unwrap(2) == 2
    assert _unwrap("dark") is None


# --- hands-free mode --------------------------------------------------------------------------


def test_settings_hands_free(qapp):
    dialog = SettingsDialog(Config())
    assert not dialog.wake_enabled.isChecked() and not dialog.wake_name.isEnabled()
    dialog.wake_enabled.setChecked(True)
    assert dialog.wake_name.isEnabled()
    dialog.wake_name.setText("  Poséidon ")
    dialog.wake_end_finished.setValue(1.5)
    dialog.wake_end_unfinished.setValue(8.0)
    dialog.wake_follow_up.setValue(0)
    c = dialog.result_config()
    assert c.wake.enabled and c.wake.name == "Poséidon"
    assert (c.wake.end_finished_s, c.wake.end_doubt_s, c.wake.end_unfinished_s) == (1.5, 2.5, 8.0)
    assert c.wake.follow_up_s == 0
    dialog.wake_end_finished.setValue(3.0)
    dialog.wake_end_unfinished.setValue(2.0)  # never shorter than a finished sentence's
    w = dialog.result_config().wake
    assert (w.end_finished_s, w.end_doubt_s, w.end_unfinished_s) == (3.0, 3.0, 3.0)
    dialog.wake_name.setText("")  # an empty name keeps the configured one
    assert dialog.result_config().wake.name == "Jason"
    assert SettingsDialog(c).result_config() == c


def test_tray_hands_free_menu(qapp, tray):
    assert not tray.wake_action.isChecked() and "Jason" in tray.wake_action.text()
    tray.wake_action.setChecked(True)
    assert tray.service.wake_active and load_config(tray.config_path).wake.enabled
    assert "Veille (« Jason »)" in tray.state_action.text()
    assert "dites « Jason »" in tray.tray.toolTip()


def test_tray_follows_hands_free_states(qapp, tray):
    tray.wake_action.setChecked(True)
    tray.service.on_status(Status(Stage.LISTENING, command=True, wake=True))
    qapp.processEvents()
    assert tray.state is TrayState.COMMAND
    tray.service.on_status(Status(Stage.FOLLOW_UP, command=True, wake=True))
    qapp.processEvents()
    assert tray.state is TrayState.FOLLOW_UP
    tray.service.on_status(Status(Stage.STANDBY, command=True, wake=True))
    qapp.processEvents()
    assert tray.state is TrayState.READY


def test_stop_listening_by_voice_unchecks_the_menu(qapp, tray):
    tray.wake_action.setChecked(True)
    tray.service.set_wake(False, close_mic=True)  # « Jason, arrête d'écouter »
    tray.service.on_status(Status(Stage.REQUEST, text="Arrête d'écouter.", command=True))
    tray.service.on_status(
        Status(
            Stage.ANSWER, text="Micro fermé…", message="Micro fermé…", raw="Arrête d'écouter.", command=True
        )
    )
    tray.service.on_status(Status(Stage.SLEEP, command=True))
    qapp.processEvents()
    assert not tray.wake_action.isChecked()
    assert tray._thinking == 0 and tray._notifier.closed == [1]  # « je réfléchis » withdrawn
    assert tray.state is TrayState.READY and "Veille" not in tray.state_action.text()
    assert load_config(tray.config_path).wake.enabled  # for this session only


def test_voice_recording_pauses_the_listening_and_shows_in_settings(qapp):
    import numpy as np

    from orapheo.ui.voice import VoiceDialog
    from orapheo.wake.voice import VoiceModel

    calls = []
    dialog = VoiceDialog("Jason", on_recording=calls.append)
    assert calls == [True]
    assert "1/4" in dialog.instruction.text() and "Jason" in dialog.instruction.text()
    assert not dialog.next.isEnabled()  # nothing recorded yet
    dialog._analysed(5)
    assert dialog.next.isEnabled()
    dialog._next()
    assert "2/4" in dialog.instruction.text()
    dialog._analysed(1)  # too few names heard: to record again
    assert not dialog.next.isEnabled()
    dialog.reject()
    assert calls == [True, False]

    settings = SettingsDialog(Config(), microphones=[])
    assert "Pas encore" in settings.voice_status.text()
    VoiceModel("Jason", [("near", np.ones((10, 512), np.float32))] * 6, created="2026-12-06 20:00").save()
    settings.wake_name.setText("Jason ")
    assert "6 prises" in settings.voice_status.text()
    settings.wake_name.setText("Orphéus")  # recorded for another name: the slower wake said
    assert "enregistrée pour « Jason », pas pour « Orphéus »" in settings.voice_status.text()


def test_the_macros_open_in_their_window(qapp, tmp_path):
    """One menu entry, however many macros: they are listed in their window."""
    from orapheo.agent import macros

    macros.MacroBook(macros.default_macros_path()).put(macros.Macro("prépare le TP", ["créer {n}"], ["n"]))
    FakeService.instances = []
    app = TrayApp(tmp_path / "config.toml", service_factory=FakeService, load_in_thread=False)
    app.start()
    try:
        assert "Macros…" in [a.text() for a in app.tray.contextMenu().actions()]
        app.macros_action.trigger()
        window = app._macros_window
        assert window.isVisible() and window.list.item(0).text() == "prépare le TP"
        window.close()
    finally:
        app.tray.hide()


def test_settings_servers_the_user_added_approved_there(qapp, monkeypatch):
    from orapheo.agent.tools import spec_from_entry
    from orapheo.agent.trust import TrustStore

    c = Config()
    entry = {"name": "gimp", "command": "uvx", "args": ["gimp3-mcp"], "env": {"TOKEN": "secret"}}
    c.mcp.servers = [entry]
    spec = spec_from_entry(entry)
    dialog = SettingsDialog(c, microphones=[])
    assert dialog.server_state(spec) == ("en attente de votre accord : pas lancé", False)
    text, details = dialog.trust_question(spec)
    assert "uvx gimp3-mcp" in text and "avec vos droits" in text and details == ""
    asked = []
    monkeypatch.setattr(dialog, "ask_trust", lambda s, server=None: asked.append(s.name) or False)
    dialog._confirm_trust(spec)  # declined: nothing changes
    assert asked == ["gimp"] and dialog.trust_decisions == {}
    monkeypatch.setattr(dialog, "ask_trust", lambda s, server=None: True)
    dialog._confirm_trust(spec)
    assert dialog.server_state(spec) == ("✔ approuvé (à l'enregistrement)", True)
    assert TrustStore().blocked(spec)  # only once the window is saved
    dialog.apply_trust()
    assert TrustStore().blocked(spec) == ""
    state, approved = SettingsDialog(c, microphones=[]).server_state(spec)
    assert approved and state.startswith("✔ approuvé le ")


def test_settings_the_tools_of_a_server_the_user_added_chosen_there(qapp, monkeypatch):
    from orapheo.agent.tools import spec_from_entry
    from orapheo.agent.trust import TrustStore, listing_entry

    entry = {"name": "blender", "command": "uvx", "args": ["blender-mcp"], "tools": ["a", "b", "c"]}
    entry |= {"hidden_tools": ["d"], "safe_tools": ["a"]}
    c = Config()
    c.mcp.servers = [entry]
    spec = spec_from_entry(entry)
    store = TrustStore()
    store.approve(spec)
    dialog = SettingsDialog(c, microphones=[])
    assert dialog.tool_table(spec) == []  # never started: listed after its first start
    servers = store._load()
    servers["blender"]["listing"] = {
        name: listing_entry(f"fp-{name}", f"outil {name}", None) for name in ("a", "b", "c", "d", "e")
    }
    servers["blender"]["tools"] = {n: f"fp-{n}" for n in ("a", "b", "c")}
    store._save(servers)
    dialog = SettingsDialog(c, microphones=[])
    table = dialog.tool_table(spec)
    assert [(n, offered, safe) for n, _, _, offered, safe in table] == [
        ("a", True, True), ("b", True, False), ("c", True, False), ("d", False, False), ("e", False, False),
    ]  # fmt: skip
    dialog.set_tools("blender", ["a", "d"], ["a", "c"])  # « c » not offered: not read-only either
    (chosen,) = dialog.result_config().mcp.servers
    assert chosen["tools"] == ["a", "d"] and chosen["safe_tools"] == ["a"] and "hidden_tools" not in chosen
    assert c.mcp.servers[0] == entry  # the configuration given is not changed
    dialog.set_tools("blender", ["a", "b", "c", "d", "e"], [])  # all: « tools » left out
    (chosen,) = dialog.result_config().mcp.servers
    assert not {"tools", "safe_tools", "hidden_tools"} & set(chosen)
    from orapheo.ui import settings

    monkeypatch.setattr(settings.QDialog, "exec", lambda self: 1)  # its table, accepted as it is
    dialog._choose_tools(spec)
    assert dialog.tool_choices["blender"] == (["a", "b", "c", "d", "e"], [])
    dialog.set_tools("blender", ["a", "d"], ["a"])
    dialog.apply_trust()  # « d » offered again: approved as listed, not « new »
    assert set(store.record("blender")["tools"]) == {"a", "d"} and dialog.tool_choices == {}


def test_settings_an_application_of_the_catalog_offered_and_added(qapp, monkeypatch, tmp_path):
    from pathlib import Path

    from orapheo import catalog
    from orapheo.agent.trust import TrustStore
    from orapheo.desktop.applications import App
    from orapheo.ui import settings

    monkeypatch.setattr(settings, "can_install", lambda server: True)  # GIMP 3 started once
    monkeypatch.setattr(
        settings, "plugin_state", lambda server, **_: (False, "greffon pas encore installé dans GIMP")
    )
    installed = []
    monkeypatch.setattr(settings, "install_plugin", lambda server: installed.append(server.key) or "ok")
    gimp = App("gimp.desktop", Path("/usr/share/applications/gimp.desktop"), "Éditeur d’image GIMP")
    dialog = SettingsDialog(Config(), microphones=[], applications=[gimp])
    assert dialog.offered_servers() == [catalog.GIMP]
    spec = catalog.spec_of(catalog.GIMP)
    text, _ = dialog.trust_question(spec, catalog.GIMP)
    assert "uvx gimp3-mcp==0.2.0" in text and "tifyr (licence GPL-3.0)" in text and "port local 9877" in text
    monkeypatch.setattr(dialog, "ask_trust", lambda s, server=None: True)
    dialog._confirm_trust(spec, catalog.GIMP)
    assert installed == ["gimp"]  # its plugin installed at once
    assert dialog.offered_servers() == [] and dialog.result_config().mcp.catalog == ["gimp"]
    dialog._undo("gimp")
    assert dialog.result_config().mcp.catalog == [] and dialog.offered_servers() == [catalog.GIMP]
    dialog._confirm_trust(spec, catalog.GIMP)
    dialog.apply_trust()
    assert TrustStore().blocked(spec) == ""
    c = dialog.result_config()
    dialog = SettingsDialog(c, microphones=[], applications=[gimp])
    dialog._decide("gimp", ("remove", spec))  # taken away: trust forgotten, offered again
    assert dialog.result_config().mcp.catalog == [] and dialog.offered_servers() == [catalog.GIMP]
    dialog.apply_trust()
    assert TrustStore().blocked(spec) == "jamais approuvé"


def test_settings_the_whole_catalog_shown_missing_applications_greyed(qapp):
    from pathlib import Path

    from PySide6.QtWidgets import QLabel, QPushButton

    from orapheo import catalog
    from orapheo.desktop.applications import App

    def rows(dialog):
        found = []
        for lists in (dialog._catalog_list, dialog._own_list):
            for widget in lists.frames.values():
                text = " ".join(label.text() for label in widget.findChildren(QLabel))
                buttons = [b.text() for b in widget.findChildren(QPushButton)]
                found.append((text, widget.isEnabled(), buttons))
        return found

    def names(dialog):
        listed = dialog._catalog_list.names
        return [listed.item(i).text() for i in range(listed.count())]

    dialog = SettingsDialog(Config(), microphones=[], applications=[])
    missing = [
        catalog.GIMP,
        catalog.LIBREOFFICE,
        catalog.VSCODE,
        catalog.SYMBOLICAL,
        catalog.MAILCRAFT,
        catalog.BLENDER,
    ]
    assert dialog.offered_servers() == [] and dialog.missing_servers() == missing
    shown = rows(dialog)[1:]  # Blender first: the others' rows as before
    assert names(dialog) == [
        "Blender",
        "GIMP",
        "LibreOffice",
        "MailCraft",
        "Symbolical",
        "VSCodium / VS Code",
        "WordCraft",
    ]
    assert [enabled for _, enabled, _ in rows(dialog)] == [False] * 7
    assert "https://www.blender.org" in rows(dialog)[0][0]
    assert "GIMP" in shown[0][0] and "https://www.gimp.org" in shown[0][0]
    assert "Pas installé" in shown[1][0] and "https://vscodium.com" in shown[4][0]
    assert "gitlab.com/symbolical" in shown[3][0]
    assert "MailCraft" in shown[2][0] and "github.com/UCSLabs/mailcraft" in shown[2][0]
    assert "WordCraft" in shown[5][0] and "ArtCraft Launcher" in shown[5][0]
    assert dialog._own_list.names.isHidden() and dialog._own_list.keys == []

    wordcraft = App(
        "ai.storyteller.wordcraft.desktop", Path("/x/w.desktop"), "WordCraft", categories=["WordProcessor"]
    )
    gimp = App("gimp.desktop", Path("/x/gimp.desktop"), "GIMP")
    dialog = SettingsDialog(Config(), microphones=[], applications=[gimp, wordcraft])
    assert dialog.missing_servers() == [
        catalog.LIBREOFFICE,
        catalog.VSCODE,
        catalog.SYMBOLICAL,
        catalog.MAILCRAFT,
        catalog.BLENDER,
    ]
    shown = rows(dialog)
    # those installed first
    assert names(dialog) == [
        "GIMP",
        "WordCraft",
        "Blender",
        "LibreOffice",
        "MailCraft",
        "Symbolical",
        "VSCodium / VS Code",
    ]
    assert [enabled for _, enabled, _ in shown] == [True, True, False, False, False, False, False]
    assert "Ajouter…" in shown[0][2]
    assert shown[1][2] == ["Le choisir comme traitement de texte"]
    # the card of the name clicked shown, kept when the list is filled again
    assert not dialog._catalog_list.frames["gimp"].isHidden()
    dialog._catalog_list.names.setCurrentRow(1)
    assert not dialog._catalog_list.frames["wordcraft"].isHidden()
    assert dialog._catalog_list.frames["gimp"].isHidden()
    button = next(
        b for b in dialog.findChildren(QPushButton) if b.text() == "Le choisir comme traitement de texte"
    )
    button.click()
    assert dialog.app_choices["word_processor"].currentData() == wordcraft.id
    assert rows(dialog)[1][2] == []  # chosen: nothing more to do here
    assert not dialog._catalog_list.frames["wordcraft"].isHidden()


def test_settings_a_server_added_by_pasting_its_block(qapp, monkeypatch, tmp_path):
    from orapheo.agent.trust import TrustStore
    from orapheo.config import save_config

    dialog = SettingsDialog(Config(), microphones=[])
    asked = []
    monkeypatch.setattr(dialog, "ask_trust", lambda s, server=None: asked.append(s.name) or True)
    assert "transport (« sse »)" in dialog.add_pasted(
        '{"mcpServers": {"w": {"type": "sse", "url": "https://x"}}}'
    )
    assert dialog.add_pasted('{"mcpServers": {"files": {"command": "x"}}}').startswith("Le nom « files »")
    block = '{"mcpServers": {"calc": {"command": "uvx", "args": ["calc-mcp"], "env": {"KEY": "k1"}}}}'
    assert dialog.add_pasted(block, " tableur : feuilles de calcul ") == ""
    assert asked == ["calc"]  # its trust asked at once
    (entry,) = dialog.result_config().mcp.servers
    assert entry == {
        "name": "calc", "command": "uvx", "args": ["calc-mcp"], "env": {"KEY": "k1"},
        "description": "tableur : feuilles de calcul",
    }  # fmt: skip
    assert dialog.add_pasted(block).startswith("Le nom « calc » est déjà pris")
    dialog.apply_trust()
    path = save_config(dialog.result_config(), tmp_path / "config.toml")
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600  # its key readable by the user only
    dialog = SettingsDialog(dialog.result_config(), microphones=[])
    spec = dialog._added_servers()[0][0]
    assert TrustStore().blocked(spec) == ""
    dialog._decide("calc", ("delete", spec))
    assert dialog.server_state(spec)[0] == "supprimé (à l'enregistrement)"
    assert dialog.result_config().mcp.servers == []
    dialog.apply_trust()
    assert TrustStore().blocked(spec) == "jamais approuvé"


def test_settings_libreoffice_offered_its_extension_installed(qapp, monkeypatch):
    from pathlib import Path

    from orapheo import catalog
    from orapheo.desktop.applications import App
    from orapheo.ui import settings

    ready = []
    monkeypatch.setattr(settings, "can_install", lambda server: True)
    monkeypatch.setattr(
        settings,
        "plugin_state",
        lambda server, **_: (
            (True, "extension installée") if ready else (False, "extension pas encore installée")
        ),
    )
    monkeypatch.setattr(settings, "install_plugin", lambda server: ready.append(server.key) or "ok")
    writer = App("libreoffice-writer.desktop", Path("/x/libreoffice-writer.desktop"), "LibreOffice Writer")
    dialog = SettingsDialog(Config(), microphones=[], applications=[writer])
    assert dialog.offered_servers() == [catalog.LIBREOFFICE]
    spec = catalog.spec_of(catalog.LIBREOFFICE)
    text, _ = dialog.trust_question(spec, catalog.LIBREOFFICE)
    assert "se connectera au serveur de cette adresse" in text and spec.url in text
    assert "téléchargée depuis GitHub" in text and "LibreOffice, qui doit être fermé" in text
    monkeypatch.setattr(dialog, "ask_trust", lambda s, server=None: True)
    dialog._confirm_trust(spec, catalog.LIBREOFFICE)
    assert ready == ["libreoffice"] and dialog.result_config().mcp.catalog == ["libreoffice"]


def test_settings_a_pasted_block_of_a_catalog_server_adds_its_card(qapp, monkeypatch):
    from orapheo import catalog

    dialog = SettingsDialog(Config(), microphones=[])
    asked = []
    monkeypatch.setattr(dialog, "ask_trust", lambda s, server=None: asked.append(s.name) or True)
    # GIMP's server, under a name of the catalog: its card added
    block = '{"mcpServers": {"symbolical": {"command": "uvx", "args": ["gimp3-mcp==0.2.0"]}}}'
    assert dialog.add_pasted(block) == ""
    assert asked == ["gimp"] and dialog.result_config().mcp.servers == []
    assert dialog.result_config().mcp.catalog == ["gimp"] and catalog.GIMP.key == "gimp"
    # a name of the catalog, another program: still refused
    block = '{"mcpServers": {"symbolical": {"command": "uvx", "args": ["autre-mcp"]}}}'
    assert dialog.add_pasted(block).startswith("Le nom « symbolical » est déjà pris")


def test_the_words_of_the_commands_without_the_name(qapp, tmp_path):
    from orapheo.config import load_config, save_config

    c = Config()
    c.wake.enabled = True
    dialog = SettingsDialog(c, microphones=[])
    up, down = dialog.bare_phrases["pageup"], dialog.bare_phrases["pagedown"]
    assert not down.isEnabled() and down.placeholderText() == "plus bas"
    assert dialog.result_config().wake == c.wake
    dialog.wake_bare.setChecked(True)
    assert down.isEnabled()
    down.setText(" descends,  page  suivante, ")
    up.setText("Plus haut")  # the language's own: nothing to save
    result = dialog.result_config()
    assert result.wake.bare_phrases == {"pageup": [], "pagedown": ["descends", "page suivante"]}
    path = tmp_path / "config.toml"
    save_config(result, path)
    assert load_config(path).wake.bare_phrases == result.wake.bare_phrases
    assert SettingsDialog(result, microphones=[]).bare_phrases["pagedown"].text() == "descends, page suivante"
    down.setText("")
    save_config(dialog.result_config(), path)  # back to the language's words
    assert "bare_phrases" not in path.read_text() and load_config(path).wake.bare_phrases["pagedown"] == []


def test_words_that_cannot_serve_are_refused(qapp):
    c = Config()
    c.wake.enabled, c.wake.bare_commands = True, "on"
    dialog = SettingsDialog(c, microphones=[])
    up, down = dialog.bare_phrases["pageup"], dialog.bare_phrases["pagedown"]
    assert dialog.bare_problem() == (False, "") and dialog.bare_note.isHidden()
    up.setText("Plus bas !")  # the other command's
    assert dialog.bare_problem()[0] and "mêmes mots" in dialog.bare_note.text()
    dialog.accept()
    assert dialog.result() == 0  # still open
    up.setText("Jason monte")
    assert dialog.bare_problem()[0]
    up.setText("va un peu plus haut dans la page")  # only a warning
    assert not dialog.bare_problem()[0] and dialog.bare_note.text()
    up.setText("monte")
    down.setText("descends")
    assert dialog.bare_problem() == (False, "")
    dialog.accept()
    assert dialog.result() == 1


def test_settings_window_never_squeezed_by_a_low_screen(qapp):
    """Laptop of the user, 24 December 2026: the window opened lower than its pages, whose lines
    were cut or drawn over each other. It keeps within the screen, and its pages scroll."""
    from PySide6.QtWidgets import QLabel

    dialog = SettingsDialog(Config(), microphones=[], applications=[])
    dialog.show()
    assert dialog.height() <= dialog.screen().availableGeometry().height() * dialog.SCREEN_SHARE
    dialog.resize(dialog.width(), 450)
    for index in range(dialog._tabs.count()):
        dialog._tabs.setCurrentIndex(index)
        qapp.processEvents()
        content = dialog._tabs.widget(index).widget()
        assert content.height() >= content.heightForWidth(content.width())
        for label in content.findChildren(QLabel):
            if label.isVisible() and label.wordWrap():
                assert label.height() >= label.heightForWidth(label.width()), label.text()
    dialog._show_field(dialog._listening_page, dialog.bare_phrases["pageup"])  # far down its page
    qapp.processEvents()
    assert not dialog.bare_phrases["pageup"].visibleRegion().isEmpty()
    dialog.close()


def test_settings_wheel_scrolls_the_page_not_the_values(qapp):
    from PySide6.QtCore import QPoint, QPointF
    from PySide6.QtTest import QTest

    dialog = SettingsDialog(Config(), microphones=["Built-in", "USB mic"], applications=[])
    dialog.show()
    dialog.resize(dialog.width(), 450)
    page = dialog._listening_page
    dialog._tabs.setCurrentWidget(page)
    qapp.processEvents()
    assert page.verticalScrollBar().value() == 0
    combo = dialog.microphone
    # through the window, as the mouse's: one sent to the combo is not passed on to its parents
    middle = QPointF(combo.mapTo(dialog, combo.rect().center()))
    QTest.wheelEvent(dialog.windowHandle(), middle, QPoint(0, -120))
    assert combo.currentIndex() == 0
    assert page.verticalScrollBar().value() > 0
    dialog.close()


# --- the guide of the first launch, again ---------------------------------------------------------


@pytest.fixture
def guide(monkeypatch):
    from PySide6.QtWidgets import QDialog

    from orapheo.ui import wizard

    class Guide(QDialog):
        made = []  # noqa: RUF012

        def __init__(self, config, config_path, *, again):
            super().__init__()
            assert again
            self.config, self.interrupted, self.engine_left = config, False, None
            Guide.made.append(self)

    monkeypatch.setattr(wizard, "WizardWindow", Guide)
    return Guide


def test_guide_opened_from_the_menu_takes_the_place_of_the_service(qapp, tray, guide):
    tray.service.busy = lambda: False
    before, menu = tray.service, tray.tray.contextMenu()
    assert "Guide de démarrage…" in [action.text() for action in menu.actions()]
    tray.open_guide()
    assert tray.service is None and tray.config is not guide.made[0].config
    assert [a.text() for a in tray.tray.contextMenu().actions() if a.text()] == [
        "Revenir au guide de démarrage",
        "Quitter",
    ]
    assert not tray.free_for_restart()  # no update meanwhile
    tray.open_guide()
    tray.open_settings()
    assert len(guide.made) == 1 and tray._settings is None
    guide.made[0].close()
    qapp.processEvents()
    assert tray.service is not before and tray.service.started and tray.state is TrayState.READY
    assert len(tray.tray.contextMenu().actions()) > 5


def test_guide_not_opened_while_a_request_is_answered(qapp, tray, guide):
    tray._thinking = 1
    tray.open_guide()
    assert guide.made == [] and tray.service is not None


def test_quitting_closes_the_guide(qapp, tray, guide, monkeypatch):
    tray.service.busy = lambda: False
    monkeypatch.setattr(QtWidgets.QApplication, "quit", lambda *_: None)
    tray.open_guide()
    tray.quit()
    assert guide.made[0].interrupted and not guide.made[0].isVisible() and tray.service is None


@pytest.mark.parametrize(
    ("guide", "served"),
    [((True, "engine"), ["engine"]), ((False, None), []), (OSError("no display"), [None])],
)
def test_first_launch_opens_the_guide_before_orapheo(qapp, monkeypatch, guide, served):
    from orapheo.ui import theme, wizard
    from orapheo.ui import tray as module

    def first_launch(app, config_path):
        if isinstance(guide, Exception):
            raise guide
        return guide

    started = []
    monkeypatch.setattr(module, "QApplication", lambda argv: qapp)
    monkeypatch.setattr("orapheo.instance.acquire_instance_lock", lambda: True)
    monkeypatch.setattr("orapheo.install.startup_problem", lambda: "")
    monkeypatch.setattr(theme, "SystemTheme", lambda app: None)
    monkeypatch.setattr(wizard, "first_launch", first_launch)
    monkeypatch.setattr(module, "serve", lambda app, path, engine=None: started.append(engine) or 0)
    assert module.run() == 0
    assert started == served  # a guide that fails does not prevent Orapheo from starting
