"""Open windows under KDE: asked to KWin by a script, its answer sent back over D-Bus. KWin
itself is played by a fake connection (tried on a real one: PLAN.md, « Bureau KDE »)."""

import json
import re
import sys

import pytest

if sys.platform != "linux":
    pytest.skip("KDE only", allow_module_level=True)

import jeepney.io.blocking
from jeepney import HeaderFields, MessageType

from orapheo.desktop import wayland
from orapheo.platform.linux import kwin_windows

WINDOWS = [
    {"id": "{1}", "title": "Météo", "app": "org.mozilla.firefox", "active": False, "minimized": True},
    {
        "id": "{2}",
        "title": "a.odt <2>\u200e",
        "app": "libreoffice-writer",
        "active": True,
        "fullscreen": True,
    },
    {"id": "{3}", "title": "", "app": "xwaylandvideobridge", "active": False},
]


class Message:
    def __init__(self, kind, body=(), sender=":1.35", error=""):
        self.body = body
        self.header = type("Header", (), {})()
        self.header.message_type = kind
        self.header.fields = {HeaderFields.sender: sender}
        if error:
            self.header.fields[HeaderFields.error_name] = error


class FakeKWin:
    """The session bus's connection, and KWin at the other end."""

    unique_name = ":1.99"

    def __init__(self):
        self.calls, self.scripts, self.waiting = [], [], []
        self.number, self.error = 0, ""
        self.answers = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def send_and_get_reply(self, message, timeout=None):
        method = message.header.fields[HeaderFields.member]
        self.calls.append(method)
        if method == "loadScript":
            if self.error:
                return Message(MessageType.error, ("no",), error=self.error)
            with open(message.body[0], encoding="utf-8") as script:
                self.scripts.append(script.read())
            return Message(MessageType.method_return, (self.number,))
        return Message(MessageType.method_return, (True,))

    def send(self, message):
        self.calls.append(message.header.fields[HeaderFields.path])
        given = dict(re.findall(r'^const ([A-Z_]+) = (".*");$', self.scripts[-1], re.M))
        action, window = json.loads(given["ACTION"]), json.loads(given["WINDOW"])
        assert json.loads(given["REPLY_TO"]) == self.unique_name
        known = any(w["id"] == window for w in WINDOWS)
        answer = json.dumps(WINDOWS) if action == "list" else "done" if known else "closed"
        self.asked = (action, window)
        self.waiting = [
            Message(MessageType.method_call, ("[]",), sender=":1.66"),  # another program: not believed
            Message(MessageType.method_return),
        ]
        if self.answers:
            self.waiting.append(Message(MessageType.method_call, (answer,)))

    def receive(self, timeout=None):
        if not self.waiting:
            raise TimeoutError
        return self.waiting.pop(0)


@pytest.fixture
def kwin(monkeypatch, tmp_path):
    fake = FakeKWin()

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
    monkeypatch.setattr(jeepney.io.blocking, "open_dbus_connection", lambda bus: fake)
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    fake.folder = tmp_path / "run"
    fake.folder.mkdir(exist_ok=True)
    yield fake
    assert not list(fake.folder.glob("*.js"))  # no script left behind


def test_windows_listed(kwin):
    front, firefox = wayland.list_windows()  # not the invisible helper
    assert (front.id, front.title, front.app_id) == ("{2}", "a.odt", "libreoffice-writer")
    assert front.states == {wayland.ACTIVATED, wayland.FULLSCREEN} and not front.by_app
    assert firefox.title == "Météo" and firefox.minimized and not firefox.active
    assert kwin.calls == ["loadScript", "/Scripting/Script0", "unloadScript"]
    assert wayland.front_window().id == wayland.active_window_id() == "{2}"


def test_where_the_windows_are(kwin, monkeypatch):
    """Without the title bar KWin draws (clientGeometry), for the numbers on the screen."""
    placed = [WINDOWS[0], {**WINDOWS[1], "frame": [10, 40.5, 800, 600]}]
    monkeypatch.setattr(f"{__name__}.WINDOWS", placed)
    front, other = wayland.list_windows(placed=True)
    assert front.frame == (10, 40.5, 800, 600) and other.frame is None
    assert "clientGeometry" in kwin.scripts[0]


def test_title_of_the_application_kept(kwin):
    assert kwin_windows.SAME_NAME.sub("", "Liste <b> <12>") == "Liste <b>"
    assert kwin_windows.SAME_NAME.sub("", "si a <3> alors") == "si a <3> alors"


def test_window_brought_forward_and_closed(kwin):
    kwin.number = 3  # other scripts are loaded
    wayland.activate("{1}")
    assert kwin.asked == ("activate", "{1}") and "/Scripting/Script3" in kwin.calls
    wayland.close("{1}")
    assert kwin.asked == ("close", "{1}")
    for ask in (wayland.activate, wayland.close):
        with pytest.raises(wayland.WindowsUnavailable, match="closed"):
            ask('{9}"; workspace.x("')  # an identifier is data, never script
    assert kwin.asked == ("close", '{9}"; workspace.x("')


def test_kwin_not_answering(kwin):
    kwin.answers = False
    with pytest.raises(wayland.WindowsUnavailable, match="TimeoutError"):
        wayland.list_windows()
    assert kwin.calls[-1] == "unloadScript"
    kwin.number = -1
    with pytest.raises(wayland.WindowsUnavailable, match="refused"):
        wayland.list_windows()
    kwin.error = "org.freedesktop.DBus.Error.ServiceUnknown"
    with pytest.raises(wayland.NotOffered):
        wayland.list_windows()


@pytest.mark.parametrize("desktop, asked", [("KDE", True), ("ubuntu:KDE", True), ("sway", False)])
def test_only_under_kde(kwin, monkeypatch, desktop, asked):
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", desktop)
    if asked:
        assert len(wayland.list_windows()) == 2
    else:
        with pytest.raises(wayland.NotOffered):
            wayland.list_windows()
        assert kwin.calls == []
