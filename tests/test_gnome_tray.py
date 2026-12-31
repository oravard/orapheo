"""GNOME without tray icons nor window list: the extensions offered, and Orapheo started again."""

import asyncio
import json
import os
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from orapheo import install, instance
from orapheo.desktop import atspi, wayland
from orapheo.platform.linux import gnome_tray, gnome_windows

linux_only = pytest.mark.skipif(sys.platform != "linux", reason="GNOME")


class FakeShell:
    """The session bus, as ``gnome_tray._call`` sees it."""

    def __init__(self, extensions=(), *, allowed=True, answer="successful", enables=True):
        self.extensions = dict(extensions)  # uuid -> state
        self.allowed, self.answer, self.enables = allowed, answer, enables
        self.shown = False
        self.version = "50.6"
        self.accepted = {"45", "50"}  # the GNOME versions with a release; None: no network
        self.calls = []

    def __call__(self, bus_name, path, interface, method, signature, body, timeout):
        if method == "NameHasOwner":
            return (self.shown,)
        if method == "Get":
            return (("s", self.version) if body[1] == "ShellVersion" else ("b", self.allowed),)
        if method == "GetExtensionInfo":
            state = self.extensions.get(body[0])
            return ({"state": ("d", float(state))} if state else {},)
        self.calls.append((method, body[0]))
        if isinstance(self.answer, Exception):
            raise self.answer
        self.shown = self.enables and self.answer != "cancelled"
        if method == "InstallRemoteExtension" and self.answer == "successful":
            fits = self.accepted is None or "50" in self.accepted
            self.extensions[body[0]] = 1 if fits and self.version == "50.6" else gnome_tray.OUT_OF_DATE
        return (self.answer,) if method == "InstallRemoteExtension" else (self.enables,)


@pytest.fixture
def shell(monkeypatch):
    def use(*args, **kwargs):
        fake = FakeShell(*args, **kwargs)
        monkeypatch.setattr(gnome_tray, "_call", fake)
        monkeypatch.setattr(gnome_tray, "_accepted_versions", lambda uuid: fake.accepted)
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


def test_no_version_for_this_gnome(shell):
    fake = shell()
    fake.version = "52.0"
    with pytest.raises(gnome_tray.NotForThisGnome, match="GNOME 52"):
        gnome_tray.turn_on()
    assert fake.calls == []  # nothing useless downloaded
    fake.accepted = None  # the site did not answer: tried, then GNOME tells
    with pytest.raises(gnome_tray.NotForThisGnome, match="GNOME 52"):
        gnome_tray.turn_on()
    fake.version = "3.38.4"
    assert gnome_tray.shell_version() == "3.38"


def test_versions_read_from_the_site(monkeypatch):
    import httpx

    answers = [httpx.Response(200, json={"shell_version_map": {"49": {}, "50": {}}}), httpx.Response(400)]

    def get(url, **kwargs):
        answer = answers.pop(0)
        answer.request = httpx.Request("GET", url)
        return answer

    monkeypatch.setattr(httpx, "get", get)
    assert gnome_tray._accepted_versions("x@y") == {"49", "50"}
    assert gnome_tray._accepted_versions("x@y") is None


def test_offer_put_off_until_gnome_changes(shell):
    fake = shell()
    gnome_tray.refuse("an-offer", "50")
    assert gnome_tray.refused("an-offer") and not gnome_tray.refused()
    fake.version = "51.0"
    assert not gnome_tray.refused("an-offer")
    fake.version = "50.7"
    old = time.time() - gnome_tray.ASK_AGAIN_S - 1
    os.utime(gnome_tray._refused_path("an-offer"), (old, old))
    assert not gnome_tray.refused("an-offer")  # a version may have come since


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


# --- the open windows ------------------------------------------------------------------------


class FakeWindowCalls:
    """The extension « Window Calls », as ``gnome_windows._extension`` gives it."""

    def __init__(self):
        self.there = True
        self.calls = []
        self.windows = [
            {"id": 1, "wm_class": "org.mozilla.firefox", "title": "Météo", "window_type": 0, "focus": False},
            {"id": 2, "wm_class": "ding", "title": "Desktop Icons", "window_type": 1, "focus": False},
            {"id": 3, "wm_class": "libreoffice-writer", "title": "a.odt", "window_type": 0, "focus": True},
            {"id": 4, "wm_class": None, "title": None, "window_type": 3, "focus": False},
        ]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def call(self, method, *window):
        if not self.there:
            raise wayland.NotOffered("no extension")
        if method == "List":
            return json.dumps(self.windows)
        if method == "GetTitle":
            return "Sans titre 1"
        self.calls.append((method, *window))
        if method == "Details" and window == (4,):
            raise wayland.WindowsUnavailable("this window is closed")
        details = {"minimized": True, "x": 5, "y": 30, "width": 640, "height": 480}
        return json.dumps(details) if method == "Details" else None


class FakeAccessibility:
    """What the applications publish, when the extension is not there."""

    found = ()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def windows(self):
        return self.found


def published(app, title, active=False):
    return atspi.AppWindow(app, title, (f":{app}", "/window/1"), active)


@pytest.fixture
def window_calls(monkeypatch):
    """GNOME: a compositor without the window protocols, and the extension."""
    fake = FakeWindowCalls()

    class Compositor:
        def __init__(self, path=None):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

    def session(conn, **kwargs):
        raise wayland.NotOffered("window list not offered by this compositor")

    monkeypatch.setattr(wayland, "Connection", Compositor)
    monkeypatch.setattr(wayland, "_Session", session)
    monkeypatch.setattr(gnome_windows, "_extension", lambda: fake)
    monkeypatch.setattr(atspi, "Accessibility", FakeAccessibility)
    monkeypatch.setattr(FakeAccessibility, "found", [])
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "GNOME")
    return fake


@linux_only
def test_windows_given_by_the_extension(window_calls):
    front, firefox, untitled = wayland.list_windows()  # not the desktop's icons
    assert (front.id, front.label, front.title, front.active) == ("3", "libreoffice-writer", "a.odt", True)
    assert firefox.label == "firefox" and firefox.minimized and not firefox.active
    assert untitled.title == untitled.app_id == ""
    assert wayland.front_window().id == "3"
    # the watcher gives up: the extension is asked each time
    watcher = wayland.WindowWatcher()
    watcher.start()
    watcher._thread.join(2)
    assert wayland.front_window(watcher).id == "3"
    watcher.stop()


@linux_only
def test_where_the_windows_are(window_calls):
    front = wayland.list_windows(placed=True)[0]
    assert front.active and front.frame == (5, 30, 640, 480)


def test_windows_brought_forward_and_closed(window_calls):
    wayland.activate("1")
    wayland.close("3")
    assert window_calls.calls == [("Activate", 1), ("Close", 3)]


@linux_only
def test_windows_unknown_without_the_extension(window_calls, monkeypatch):
    window_calls.there = False
    with pytest.raises(wayland.NotOffered):
        wayland.list_windows()
    assert gnome_windows.known() is False
    window_calls.there = True
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "sway")  # another desktop: never asked
    with pytest.raises(wayland.NotOffered):
        wayland.list_windows()


@linux_only
def test_titles_asked_apart_on_older_gnome(window_calls):
    window_calls.windows = [{"id": 7, "wm_class": "soffice", "window_type": 0, "focus": True}]
    assert wayland.front_window().title == "Sans titre 1"


@linux_only
def test_applications_asked_without_the_extension(window_calls, monkeypatch):
    window_calls.there = False
    word = published("soffice", "a.odt — LibreOffice Writer", active=True)
    firefox, shell = published("Firefox", "Météo"), published("gnome-shell", "Main stage")
    monkeypatch.setattr(FakeAccessibility, "found", [shell, firefox, published("Orapheo", ""), word])
    windows = wayland.list_windows()
    assert [w.app_id for w in windows] == ["soffice", "Firefox"] and all(w.by_app for w in windows)
    front = wayland.front_window()
    assert front.title == "a.odt — LibreOffice Writer"
    wayland.activate(front.id)  # already there
    with pytest.raises(wayland.WindowsUnavailable, match="Window Calls"):
        wayland.activate(windows[1].id)
    with pytest.raises(wayland.WindowsUnavailable, match="Window Calls"):
        wayland.close(front.id)

    async def inside_a_loop():  # as the desktop server calls it
        return wayland.front_window().id

    assert asyncio.run(inside_a_loop()) == front.id
    # VSCodium in front never tells; two that both do: unknown, never « none » nor a guess
    for both in ([firefox], [word, published("Firefox", "Météo", active=True)]):
        monkeypatch.setattr(FakeAccessibility, "found", both)
        with pytest.raises(wayland.WindowsUnavailable, match="unknown"):
            wayland.front_window()


@linux_only
def test_partial_list_told_as_such(window_calls, monkeypatch):
    from orapheo.agent import tidy
    from orapheo.mcp_servers import apps, desktop

    window_calls.there = False
    monkeypatch.setattr(FakeAccessibility, "found", [published("Firefox", "Météo")])
    monkeypatch.setattr(desktop, "_published_windows", lambda: asyncio.sleep(0, []))
    said = asyncio.run(desktop.list_windows())
    assert "d'autres peuvent être ouvertes" in said and "n'est pas connue" in said
    before = apps._window_ids()
    app = SimpleNamespace(id="codium.desktop", name="VSCodium")
    assert apps._observe_launch(app, before, wait_s=0.3) == ""  # not « aucune fenêtre apparue »
    assert tidy.Desktop().windows() is None  # nothing could be closed


def test_windows_without_session_bus():
    assert gnome_windows.known() is None  # nothing offered


@linux_only
def test_windows_setup_check(window_calls, monkeypatch):
    assert install._windows_check().ok
    window_calls.there = False
    check = install._windows_check()
    assert not check.ok and not check.required and "Window Calls" in check.fix
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "COSMIC")
    assert install._windows_check() is None


def test_windows_extension_offered(qapp, shell, window_calls):
    from orapheo.ui.gnome_tray import GnomeWindowsWindow, windows_wanted

    fake = shell()
    assert not windows_wanted()
    window_calls.there = False
    assert windows_wanted()
    window = GnomeWindowsWindow()
    window_calls.there = True  # as soon as GNOME has installed it
    window.install_button.click()
    wait(qapp, window.install_button.isHidden)
    assert fake.calls == [("InstallRemoteExtension", gnome_windows.UUID)]
    assert "voit les fenêtres" in window.note.text()
    window_calls.there = False
    window.never_button.click()
    assert not windows_wanted() and not gnome_tray.refused()


def test_extension_stopped_by_a_gnome_update(qapp, shell, window_calls):
    from orapheo.ui.gnome_tray import GnomeWindowsWindow, windows_wanted

    fake = shell({gnome_windows.UUID: gnome_tray.OUT_OF_DATE})
    fake.version = "52.0"
    window_calls.there = False
    assert windows_wanted()
    window = GnomeWindowsWindow()
    assert window.install_button.text() == "Chercher une version à jour"
    window.install_button.click()
    wait(qapp, window.install_button.isHidden)
    said = window.note.text()
    assert "pas encore de version pour GNOME 52" in said and "LibreOffice" in said and "Échec" not in said
    assert not windows_wanted()  # not at each start
    fake.version = "53.0"
    assert windows_wanted()


@linux_only
def test_extensions_offered_one_after_the_other(qapp, shell, window_calls):
    from orapheo.ui.gnome_tray import GnomeTrayWindow, GnomeWindowsWindow
    from orapheo.ui.tray import TrayApp

    shell()
    window_calls.there = False
    app = SimpleNamespace(_gnome_tray=None, _gnome_offered=0, _guide=None)
    app.offer_gnome_tray = lambda: TrayApp.offer_gnome_tray(app)
    app.offer_gnome_tray()
    assert type(app._gnome_tray) is GnomeTrayWindow
    app._gnome_tray.later_button.click()
    assert type(app._gnome_tray) is GnomeWindowsWindow
    app._gnome_tray.later_button.click()
    assert app._gnome_tray is None  # until the next start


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
