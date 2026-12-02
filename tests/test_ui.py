import os
from typing import ClassVar

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from aivoicecontrol.config import Config, load_config  # noqa: E402
from aivoicecontrol.dictation.pipeline import Stage, Status  # noqa: E402
from aivoicecontrol.ui.icons import TrayState, make_icon  # noqa: E402
from aivoicecontrol.ui.settings import SettingsDialog  # noqa: E402
from aivoicecontrol.ui.tray import TrayApp  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def test_every_state_has_an_icon(qapp):
    for state in TrayState:
        assert not make_icon(state).isNull()


# --- settings window -------------------------------------------------------------------------


def test_settings_roundtrip_keeps_custom_values(qapp):
    c = Config()
    c.stt.model = "my-custom-model"  # not in the list
    c.audio.input_device = "Razer"  # not among the detected microphones
    c.hotkey.dictation_key = "KEY_F13"
    c.dictation.vocabulary = ["AIVoiceControl", "Jean"]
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
    assert not dialog.language_note.isHidden()


# --- tray ------------------------------------------------------------------------------------


class FakeService:
    instances: ClassVar[list["FakeService"]] = []

    def __init__(self, config, on_status, *, engine=None):
        self.config, self.on_status = config, on_status
        self.engine = engine
        self.fail = None
        self.paused = False
        self.punctuation = config.dictation.punctuation
        self.started = self.stopped = False
        FakeService.instances.append(self)

    def load(self):
        if self.fail:
            raise self.fail
        if self.engine is None:
            self.engine = object()

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def set_paused(self, paused):
        self.paused = paused

    def set_punctuation(self, mode):
        self.punctuation = mode


@pytest.fixture
def tray(qapp, tmp_path):
    FakeService.instances = []
    app = TrayApp(tmp_path / "config.toml", service_factory=FakeService, load_in_thread=False)
    app.start()
    qapp.processEvents()
    yield app
    app.tray.hide()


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


def test_apply_config_saves_and_keeps_the_engine(qapp, tray):
    first = tray.service
    new = Config()
    new.dictation.vocabulary = ["Jean"]
    tray.apply_config(new)
    qapp.processEvents()
    assert first.stopped
    assert tray.service is not first and tray.service.engine is first.engine
    assert load_config(tray.config_path).dictation.vocabulary == ["Jean"]
    other = Config()
    other.stt.model = "small"
    tray.apply_config(other)
    qapp.processEvents()
    assert tray.service.engine is not first.engine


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


# --- theme -----------------------------------------------------------------------------------


def test_theme_switches_between_dark_and_light(qapp):
    from aivoicecontrol.ui.theme import SystemTheme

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
    from aivoicecontrol.ui.theme import _unwrap

    class Variant:
        def __init__(self, value):
            self.value = value

        def variant(self):
            return self.value

    assert _unwrap(Variant(Variant(1))) == 1
    assert _unwrap(2) == 2
    assert _unwrap("dark") is None
