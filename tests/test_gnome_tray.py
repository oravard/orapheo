"""GNOME without tray icons: the extension offered, and Orapheo started again."""

import sys
import threading
import time
from types import SimpleNamespace

import pytest

from orapheo import install, instance
from orapheo.platform.linux import gnome_tray

linux_only = pytest.mark.skipif(sys.platform != "linux", reason="GNOME")


class FakeShell:
    """The session bus, as ``gnome_tray._call`` sees it."""

    def __init__(self, extensions=(), *, allowed=True, answer="successful", enables=True):
        self.extensions = dict(extensions)  # uuid -> state
        self.allowed, self.answer, self.enables = allowed, answer, enables
        self.shown = False
        self.calls = []

    def __call__(self, bus_name, path, interface, method, signature, body, timeout):
        if method == "NameHasOwner":
            return (self.shown,)
        if method == "Get":
            return (("b", self.allowed),)
        if method == "GetExtensionInfo":
            state = self.extensions.get(body[0])
            return ({"state": ("d", float(state))} if state else {},)
        self.calls.append((method, body[0]))
        if isinstance(self.answer, Exception):
            raise self.answer
        self.shown = self.enables and self.answer != "cancelled"
        return (self.answer,) if method == "InstallRemoteExtension" else (self.enables,)


@pytest.fixture
def shell(monkeypatch):
    def use(*args, **kwargs):
        fake = FakeShell(*args, **kwargs)
        monkeypatch.setattr(gnome_tray, "_call", fake)
        monkeypatch.setattr(gnome_tray, "APPEAR_TIMEOUT_S", 0.0)
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "GNOME")
        return fake

    return use


@pytest.mark.parametrize(
    ("desktop", "gnome"), [("GNOME", True), ("ubuntu:GNOME", True), ("COSMIC", False), ("", False)]
)
def test_gnome_recognized(monkeypatch, desktop, gnome):
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", desktop)
    assert gnome_tray.is_gnome() is gnome


def test_missing_extension_installed(shell):
    fake = shell()
    assert gnome_tray.turn_on() is True
    assert fake.calls == [("InstallRemoteExtension", gnome_tray.UUID)]


@pytest.mark.parametrize("uuid", [gnome_tray.UUID, gnome_tray.UBUNTU_UUID])
def test_extension_already_there_only_turned_on(shell, uuid):
    fake = shell({uuid: 2})
    assert gnome_tray.turn_on() is True
    assert fake.calls == [("EnableExtension", uuid)]


def test_extension_out_of_date_installed_again(shell):
    fake = shell({gnome_tray.UUID: gnome_tray.OUT_OF_DATE})
    gnome_tray.turn_on()
    assert fake.calls == [("InstallRemoteExtension", gnome_tray.UUID)]


def test_refused_in_gnome_window(shell):
    shell(answer="cancelled")
    assert gnome_tray.turn_on() is False


def test_failures_told(shell):
    error = RuntimeError("x")
    error.data = ("Impossible de se connecter au serveur mandataire",)  # as jeepney gives them
    shell(answer=error)
    with pytest.raises(gnome_tray.TrayError, match="serveur mandataire"):
        gnome_tray.turn_on()
    shell(enables=False)  # installed, no icon yet
    with pytest.raises(gnome_tray.TrayError, match="installée"):
        gnome_tray.turn_on()


def test_all_extensions_off_left_to_the_user(shell):
    fake = shell(allowed=False)
    with pytest.raises(gnome_tray.TrayError, match="désactivées"):
        gnome_tray.turn_on()
    assert fake.calls == []


def test_other_means_by_the_package(monkeypatch):
    monkeypatch.setattr(gnome_tray.shutil, "which", lambda name: name == "apt")
    assert "sudo apt install gnome-shell-extension-appindicator" in gnome_tray.by_hand()
    monkeypatch.setattr(gnome_tray.shutil, "which", lambda name: None)
    assert gnome_tray.PAGE in gnome_tray.by_hand()


def test_setup_check(shell, monkeypatch):
    fake = shell()
    check = install._tray_check()
    assert not check.ok and not check.required and "AppIndicator" in check.fix
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "sway")
    assert "Quitter Orapheo" in install._tray_check().fix
    fake.shown = True
    assert install._tray_check().ok
    monkeypatch.delenv("XDG_CURRENT_DESKTOP")  # over ssh: nothing to say
    assert install._tray_check() is None


def test_setup_check_without_session_bus(monkeypatch):
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "GNOME")
    assert install._tray_check() is None


# --- the window ------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def qapp():
    widgets = pytest.importorskip("PySide6.QtWidgets")
    return widgets.QApplication.instance() or widgets.QApplication([])


def wait(qapp, condition):
    end = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < end
        qapp.processEvents()
        time.sleep(0.01)


def test_window_offered_until_refused(qapp, shell):
    from orapheo.ui.gnome_tray import GnomeTrayWindow, wanted

    fake = shell()
    assert wanted()
    window = GnomeTrayWindow()
    window.show()
    assert window.focusWidget() is window.install_button  # Enter never means « don't ask again »
    window.never_button.click()
    assert not wanted()
    gnome_tray._refused_path().unlink()
    fake.shown = True
    assert not wanted()


def test_window_installs(qapp, shell):
    from orapheo.ui.gnome_tray import GnomeTrayWindow

    shell()
    window = GnomeTrayWindow()
    window.install_button.click()
    assert not window.install_button.isEnabled()
    wait(qapp, window.install_button.isHidden)
    assert "C'est fait" in window.note.text()


def test_window_failure_gives_another_means(qapp, shell, monkeypatch):
    from orapheo.ui.gnome_tray import GnomeTrayWindow

    monkeypatch.setattr(gnome_tray, "package_command", lambda: "sudo dnf install x")
    shell({gnome_tray.UUID: 2}, answer=RuntimeError("pas de réseau"))
    window = GnomeTrayWindow()
    assert window.install_button.text() == "Activer l'extension"
    window.install_button.click()
    wait(qapp, window.install_button.isEnabled)  # may be tried again
    assert "pas de réseau" in window.note.text() and "sudo dnf install x" in window.note.text()


# --- Orapheo started again -------------------------------------------------------------------


def test_running_instance_told_to_show(tmp_path):
    shown = []
    channel = instance.listen_to_show(shown.append)
    try:
        assert instance.ask_to_show("token-1")
        assert instance.ask_to_show()
        assert shown == ["token-1", ""]
    finally:
        channel.stop()
    assert not instance.ask_to_show(wait_s=0)  # nobody listens (``orapheo run``)


def test_instance_still_starting_waited_for():
    shown, channels = [], []
    timer = threading.Timer(0.3, lambda: channels.append(instance.listen_to_show(shown.append)))
    timer.start()
    try:
        assert instance.ask_to_show(wait_s=5)
        assert shown == [""]
    finally:
        timer.join()
        channels[0].stop()


def test_quit_from_the_settings(qapp, monkeypatch):
    from orapheo.config import Config
    from orapheo.ui import settings

    monkeypatch.setattr(settings, "installed_apps", lambda: [])
    monkeypatch.setattr(settings, "default_app_id", lambda mime: None)
    quits, results = [], []
    dialog = settings.SettingsDialog(Config(), microphones=[], on_quit=lambda: quits.append(1))
    dialog.finished.connect(results.append)
    monkeypatch.setattr(dialog, "confirm_quit", lambda: False)
    dialog.quit_button.click()
    assert not quits and not results
    monkeypatch.setattr(dialog, "confirm_quit", lambda: True)
    dialog.quit_button.click()
    assert quits == [1] and results == [0]  # closed without saving
    assert not hasattr(settings.SettingsDialog(Config(), microphones=[]), "quit_button")


@linux_only
def test_started_again_opens_the_settings(qapp, monkeypatch):
    from orapheo.ui.tray import TrayApp

    seen, tokens = [], []
    window = SimpleNamespace(raise_=lambda: seen.append("raise"), activateWindow=lambda: seen.append("front"))
    app = SimpleNamespace(open_settings=lambda: seen.append("open"), _settings=window)
    monkeypatch.setattr("orapheo.ui.tray.os.putenv", lambda name, value: tokens.append((name, value)))
    TrayApp._started_again(app, "token-1")
    assert seen == ["open", "raise", "front"] and tokens == [("XDG_ACTIVATION_TOKEN", "token-1")]
