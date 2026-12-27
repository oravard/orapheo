"""The desktop seen by the assistant: windows (fake compositor), their content (accessibility
trees built by hand), recommended applications and the desktop tools."""

import asyncio
import contextlib
import json
import os
import socket
import struct
import threading
import time
import types
from typing import ClassVar

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from orapheo.desktop import wayland
from orapheo.desktop.atspi import (
    CHECKED,
    EDITABLE,
    ENABLED,
    FOCUSED,
    SELECTED,
    SHOWING,
    VISIBLE,
    AccessibilityUnavailable,
    AppWindow,
    Node,
)
from orapheo.desktop.context import describe_front
from orapheo.desktop.recommended import ROLES_BY_KEY, SYSTEM, chosen_app
from orapheo.desktop.tree import Numbers, changes, render

# --- fake compositor -----------------------------------------------------------------------------


def _string(text):
    data = text.encode() + b"\0"
    return struct.pack("=I", len(data)) + data + b"\0" * (-len(data) % 4)


class FakeCompositor:
    """Speaks just enough Wayland: the registry, the toplevel list, COSMIC's info (states sent a
    little later, on its own, as COSMIC does) and manager (activations recorded)."""

    GLOBALS: ClassVar = [("ext_foreign_toplevel_list_v1", 1), ("zcosmic_toplevel_info_v1", 3),
                         ("zcosmic_toplevel_manager_v1", 4), ("wl_seat", 9)]  # fmt: skip

    def __init__(self, path, windows):
        self.windows = windows  # (identifier, title, app_id, states)
        self.requests = []
        self.clients = []  # connections: what changes is sent to them
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(str(path))
        self.server.listen()
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self._client, args=(conn,), daemon=True).start()

    def _client(self, conn):
        objects, buffer, later = {1: "wl_display"}, b"", []
        handles = {}  # cosmic handle -> window index
        lock = threading.Lock()
        client = types.SimpleNamespace(handles=handles, info=None, toplevels=None)

        def send(oid, opcode, payload=b""):
            with lock, contextlib.suppress(OSError):  # the client may have gone
                conn.sendall(struct.pack("=II", oid, (8 + len(payload)) << 16 | opcode) + payload)

        client.send = send
        self.clients.append(client)
        while True:
            try:
                data = conn.recv(4096)
            except OSError:
                return
            if not data:
                return
            buffer += data
            while len(buffer) >= 8:
                oid, word = struct.unpack_from("=II", buffer)
                size, opcode = word >> 16, word & 0xFFFF
                if len(buffer) < size:
                    break
                payload, buffer = buffer[8:size], buffer[size:]
                iface = objects.get(oid)
                if iface == "wl_display" and opcode == 1:  # get_registry
                    (registry,) = struct.unpack("=I", payload)
                    objects[registry] = "wl_registry"
                    for name, (interface, version) in enumerate(self.GLOBALS, 1):
                        args = struct.pack("=I", name) + _string(interface) + struct.pack("=I", version)
                        send(registry, 0, args)
                elif iface == "wl_display" and opcode == 0:  # sync
                    (callback,) = struct.unpack("=I", payload)
                    send(callback, 0, struct.pack("=I", 0))
                elif iface == "wl_registry" and opcode == 0:  # bind
                    (length,) = struct.unpack_from("=I", payload, 4)
                    interface = payload[8 : 8 + length - 1].decode()
                    (new_id,) = struct.unpack_from("=I", payload, 8 + length + (-length % 4) + 4)
                    objects[new_id] = interface
                    if interface == "zcosmic_toplevel_info_v1":
                        client.info = new_id
                    if interface == "ext_foreign_toplevel_list_v1":
                        client.toplevels = new_id
                        for i in range(len(self.windows)):
                            self._announce(send, new_id, i)
                elif iface == "zcosmic_toplevel_info_v1" and opcode == 1:  # get_cosmic_toplevel
                    cosmic, handle = struct.unpack("=II", payload)
                    index = handle - 0xFF000000
                    handles[cosmic] = index
                    states = self.windows[index][3]

                    array = struct.pack(f"={len(states)}I", *states)
                    later.append((cosmic, 8, struct.pack("=I", len(array)) + array))
                    if index == len(self.windows) - 1:  # COSMIC's next update: states, then done
                        jobs = [*later, (oid, 2, b"")]
                        threading.Timer(0.05, lambda jobs=jobs: [send(*j) for j in jobs]).start()
                elif iface == "zcosmic_toplevel_manager_v1":
                    cosmic = struct.unpack_from("=I", payload)[0]
                    self.requests.append((opcode, self.windows[handles[cosmic]][0]))
                elif oid >= 0xFF000000 or oid in handles:  # destroy a handle
                    self.requests.append(("destroy", oid))

    def _announce(self, send, toplevels, index):
        ident, title, app_id, _states = self.windows[index]
        handle = 0xFF000000 + index
        send(toplevels, 0, struct.pack("=I", handle))
        send(handle, 2, _string(title))
        send(handle, 3, _string(app_id))
        send(handle, 4, _string(ident))
        send(handle, 1)

    def update(self, states):
        """COSMIC's next update to every connection: the new states (index -> states), then done."""
        for index, new in states.items():
            ident, title, app_id, _ = self.windows[index]
            self.windows[index] = (ident, title, app_id, new)
        for client in self.clients:
            for cosmic, index in list(client.handles.items()):
                if index in states:
                    array = struct.pack(f"={len(states[index])}I", *states[index])
                    client.send(cosmic, 8, struct.pack("=I", len(array)) + array)
            client.send(client.info, 2)

    def open(self, window):
        self.windows.append(window)
        for client in self.clients:
            if client.toplevels:
                self._announce(client.send, client.toplevels, len(self.windows) - 1)

    def close_window(self, index):
        for client in self.clients:
            client.send(0xFF000000 + index, 0)  # closed

    def close(self):
        self.server.close()


@pytest.fixture
def compositor(tmp_path, monkeypatch):
    if not hasattr(socket, "AF_UNIX"):
        pytest.skip("Wayland compositor: Unix socket")
    path = tmp_path / "wayland-test"
    fake = FakeCompositor(
        path,
        [
            ("w1", "Wikipédia — Mozilla Firefox", "org.mozilla.firefox", []),
            ("w2", "guide.odt — LibreOffice Writer", "libreoffice-writer", [wayland.ACTIVATED]),
            ("w3", "Fichiers", "com.system76.CosmicFiles", [wayland.MINIMIZED]),
        ],
    )
    monkeypatch.setenv("WAYLAND_DISPLAY", str(path))
    yield fake
    fake.close()


def test_window_list_from_the_compositor(compositor):
    windows = wayland.list_windows()
    assert [(w.id, w.app_id, w.active, w.minimized) for w in windows] == [
        ("w2", "libreoffice-writer", True, False),  # the active window first
        ("w1", "org.mozilla.firefox", False, False),
        ("w3", "com.system76.CosmicFiles", False, True),
    ]
    assert windows[1].title == "Wikipédia — Mozilla Firefox"


def test_activating_a_window(compositor):
    wayland.activate("w3")
    assert compositor.requests == [(6, "w3"), (2, "w3")]  # out of minimization, then activated
    with pytest.raises(wayland.WindowsUnavailable, match="closed"):
        wayland.activate("w9")


def wait_for(condition, timeout=2.0):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "not in time"
        time.sleep(0.01)


def test_windows_followed_on_one_connection(compositor):
    watcher = wayland.WindowWatcher()
    assert watcher.front() is None and not watcher.ready
    watcher.start()
    try:
        wait_for(lambda: watcher.ready)
        assert watcher.front().id == "w2"
        assert wayland.front_window(watcher).id == "w2"
        compositor.update({1: [], 0: [wayland.ACTIVATED]})  # the user clicks Firefox
        wait_for(lambda: watcher.front() is not None and watcher.front().id == "w1")
        assert len(compositor.clients) == 1  # nothing asked again
        compositor.open(("w4", "Coffre — KeePassXC", "org.keepassxc.KeePassXC", []))
        wait_for(lambda: len(watcher.windows()) == 4)
        compositor.update({0: [], 3: [wayland.ACTIVATED]})  # states of a window opened later
        wait_for(lambda: (front := watcher.front()) is not None and front.title == "Coffre — KeePassXC")
        compositor.close_window(3)
        wait_for(lambda: len(watcher.windows()) == 3)
        assert watcher.front() is None  # none in front until the compositor says which
        wait_for(lambda: ("destroy", 0xFF000003) in compositor.requests)
    finally:
        watcher.stop()
    assert not watcher.ready


def test_windows_followed_again_after_a_lost_connection(compositor, monkeypatch):
    monkeypatch.setattr(wayland.WindowWatcher, "RETRY_S", (0.05,))
    watcher = wayland.WindowWatcher()
    watcher.start()
    try:
        wait_for(lambda: watcher.ready)
        compositor.clients[0].send(1, 0, struct.pack("=I", 0) * 2 + _string("restart"))  # error
        wait_for(lambda: len(compositor.clients) == 2 and watcher.ready)
        assert watcher.front().id == "w2"
    finally:
        watcher.stop()


@pytest.mark.skipif(os.name == "nt", reason="Windows: the window in front is asked to Windows itself")
def test_no_window_followed_without_a_compositor(monkeypatch, tmp_path):
    monkeypatch.setenv("WAYLAND_DISPLAY", str(tmp_path / "none"))
    watcher = wayland.WindowWatcher()
    watcher.start()
    watcher.stop()
    assert watcher.windows() is None
    with pytest.raises(wayland.WindowsUnavailable):
        wayland.front_window(watcher)  # asked: no compositor either


def test_the_window_in_front_described_for_the_model(monkeypatch):
    monkeypatch.setattr("getpass.getuser", lambda: "olivia")
    monkeypatch.setattr("socket.gethostname", lambda: "portable.home")
    term = wayland.Window("t", "olivia@portable:~/projets", "com.system76.CosmicTerm", {wayland.ACTIVATED})
    expected = "Fenêtre au premier plan : CosmicTerm « utilisateur@ordinateur:~/projets »."
    assert describe_front(term, []) == expected
    vault = wayland.Window("k", "Banque.kdbx — KeePassXC", "org.keepassxc.KeePassXC")
    assert describe_front(vault, ["keepassxc"]) == "Fenêtre au premier plan : KeePassXC (titre non transmis)."
    assert describe_front(None, []) == "Fenêtre au premier plan : aucune (le bureau)."
    untitled = wayland.Window("u", "  ", "wordcraft")
    assert describe_front(untitled, []) == "Fenêtre au premier plan : wordcraft."
    long = wayland.Window("l", "x" * 500, "firefox")
    assert describe_front(long, []).endswith("x […] ».")


@pytest.mark.skipif(os.name == "nt", reason="Windows: the windows are asked to Windows itself")
def test_no_compositor(monkeypatch, tmp_path):
    monkeypatch.setenv("WAYLAND_DISPLAY", str(tmp_path / "none"))
    with pytest.raises(wayland.WindowsUnavailable):
        wayland.list_windows()


# --- accessibility trees, written for the model ------------------------------------------------

SHOWN = 1 << SHOWING | 1 << VISIBLE


def node(role, name="", text="", children=(), states=1 << ENABLED, actions=("click",), ref=None):
    global _refs
    _refs += 1
    return Node(ref or (":1.1", f"/n{_refs}"), role, name, states | SHOWN, [], text, list(actions),
                list(children), len(children))  # fmt: skip


_refs = 0


def window(*children, name="Document — Writer"):
    return node("frame", name, children=children, actions=())


def test_paragraph_links_are_numbered_in_the_text():
    link1, link2 = node("link", "ponts antiques", "ponts antiques"), node("link", "", "Loire")
    abbr = node("static", "1ᵉʳ siècle", "1ᵉʳ", actions=())
    para = node("paragraph", text="Les ￼ sur la ￼ datent du ￼ siècle.", children=[link1, link2, abbr],
                actions=())  # fmt: skip
    out = render(window(para))
    assert out.text.splitlines()[1] == (
        "  [2] paragraph : Les [3 ponts antiques] sur la [4 Loire] datent du 1ᵉʳ siècle."
    )
    assert out.refs[3] == link1.ref and out.refs[4] == link2.ref


def test_layout_and_repetitions_are_left_out():
    tree = window(
        node("filler", actions=(), children=[node("push button", "Enregistrer")]),
        node("list item", "Faire un don", text="￼", children=[node("link", "Faire un don")]),
        node("menu", "Fichier"),
        node("menu", "Fichier", actions=("",)),  # Writer lists its menus twice, without action
        node("radio button", "Clair", states=1 << CHECKED | 1 << ENABLED),
        node("label", "Clair", actions=()),  # the radio button's own label
        node("panel", "Propriétés", actions=(), children=[node("toggle button", "")]),
        node("push button", ""),  # without a name: cannot be designated
        node("static", "​", actions=()),  # an icon
        node("section", actions=()),  # layout
    )
    assert render(window()).text == "[1] frame « Document — Writer »"
    lines = render(tree).text.splitlines()
    assert lines == [
        "[1] frame « Document — Writer »",
        "  [2] push button « Enregistrer »",
        "  [3] link « Faire un don »",
        "  [4] menu « Fichier »",
        "  [5] radio button « Clair » (coché)",
        "  [6] toggle button « Propriétés »",
    ]


def test_a_field_without_a_name_takes_its_label():
    field = node("combo box", "", states=1 << EDITABLE | 1 << ENABLED)
    dialog = window(node("label", "Rechercher :", actions=()), field, name="Rechercher et remplacer")
    assert "[3] combo box « Rechercher » (modifiable)" in render(dialog).text


def test_states_hidden_parts_and_passwords():
    hidden = node("push button", "Invisible")
    hidden.states = 0
    tree = window(
        node("entry", "Adresse", "fr.wikipedia.org", states=1 << EDITABLE | 1 << FOCUSED | 1 << ENABLED),
        node("password text", "Mot de passe", "secret123", states=1 << EDITABLE | 1 << ENABLED),
        node("push button", "Suivant", states=0),  # neither enabled nor sensitive
        hidden,
    )
    lines = render(tree).text.splitlines()
    assert lines[1] == "  [2] entry « Adresse » : fr.wikipedia.org (focus, modifiable)"
    assert lines[2] == "  [3] password text « Mot de passe » (contenu non lu)"
    assert "secret123" not in render(tree).text
    assert lines[3] == "  [4] push button « Suivant » (inactif)"
    assert len(lines) == 4


def test_background_tabs_are_not_sent_unless_asked():
    tabs = node("page tab list", "Onglets", actions=(), children=[
        node("page tab", "Wikipédia", states=1 << SELECTED | 1 << ENABLED),
        node("page tab", "Ma banque — compte"),
        node("page tab", "Courriel"),
    ])  # fmt: skip
    out = render(window(tabs))
    assert "banque" not in out.text and out.hidden_tabs == 2
    assert "[3] page tab « Wikipédia » (affiché)" in out.text
    assert "2 autre(s) onglet(s)" in out.text
    found = render(window(tabs), query="banque")
    assert "page tab « Ma banque — compte »" in found.text and found.hidden_tabs == 1
    assert render(window(tabs), hide_background_tabs=False).hidden_tabs == 0


def test_query_keeps_matches_with_their_containers():
    tree = window(
        node("tool bar", "Navigation", actions=(), children=[node("push button", "Actualiser")]),
        node("section", "Accueil", actions=(), children=[
            node("heading", "Comment contribuer ?", actions=()),
            node("paragraph", text="Rien à voir.", actions=()),
        ]),
    )  # fmt: skip
    assert render(tree, query="CONTRIBUER").text.splitlines() == [
        "[1] frame « Document — Writer »",
        "  [2] section « Accueil »",
        "    [3] heading « Comment contribuer ? »",
    ]


def test_long_windows_are_read_in_parts():
    tree = window(*[node("push button", f"Bouton numéro {i}") for i in range(200)])
    numbers = Numbers()
    first = render(tree, max_chars=500, numbers=numbers)
    assert len(first.text) < 600 and first.parts > 10
    assert first.text.endswith(f"(partie 1/{first.parts} : la suite avec part=2)")
    second = render(tree, max_chars=500, numbers=numbers, part=2)
    assert "Bouton numéro 0 »" not in second.text and set(first.refs).isdisjoint(second.refs)
    last = render(tree, max_chars=500, numbers=numbers, part=99)
    assert "Bouton numéro 199" in last.text and last.text.endswith("fin de la fenêtre)")


def test_pages_are_read_beyond_the_screen():
    below = node("paragraph", text="Plus bas dans la page.", actions=())
    below.states = 1 << VISIBLE  # scrolled out of view
    hidden = node("paragraph", text="Masqué.", actions=())
    hidden.states = 0
    for n in (below, hidden):
        n.in_document = True
    page = node("document web", "Article", children=[below, hidden], actions=())
    out = render(window(page)).text
    assert "Plus bas dans la page." in out and "Masqué." not in out
    below.in_document = False  # outside a document: only what is on screen
    assert "Plus bas" not in render(window(page)).text


# --- recommended applications -----------------------------------------------------------------


def test_recommended_application_comes_first():
    browser = ROLES_BY_KEY["browser"]
    installed = {"org.mozilla.firefox.desktop", "wavebox.desktop", "chromium.desktop"}
    system = lambda: "wavebox.desktop"  # noqa: E731
    assert chosen_app(browser, {}, installed, system) == "org.mozilla.firefox.desktop"
    assert chosen_app(browser, {"browser": SYSTEM}, installed, system) == "wavebox.desktop"
    assert chosen_app(browser, {"browser": "chromium.desktop"}, installed, system) == "chromium.desktop"
    assert (
        chosen_app(browser, {"browser": "gone.desktop"}, installed, system) == "org.mozilla.firefox.desktop"
    )
    assert chosen_app(browser, {}, {"wavebox.desktop"}, system) == "wavebox.desktop"  # not installed


@pytest.mark.skipif(os.name == "nt", reason="freedesktop launchers (Windows: test_windows_apps.py)")
def test_generic_requests_use_the_chosen_applications(tmp_path, monkeypatch):
    from orapheo.desktop import applications
    from orapheo.mcp_servers import apps

    folder = tmp_path / "applications"
    folder.mkdir()
    for app_id, name in [("org.mozilla.firefox.desktop", "Firefox"), ("wavebox.desktop", "Wavebox"),
                         ("libreoffice-calc.desktop", "LibreOffice Calc")]:  # fmt: skip
        (folder / app_id).write_text(f"[Desktop Entry]\nType=Application\nName={name}\n", encoding="utf-8")
    monkeypatch.setattr(applications, "_application_dirs", lambda: [folder])
    monkeypatch.setattr(apps, "default_app_id", lambda mime: "wavebox.desktop")
    installed = apps.installed_apps()
    assert apps.generic_app("le navigateur", installed).name == "Firefox"  # recommended, not the default
    assert apps.generic_app("le navigateur", installed, {"browser": SYSTEM}).name == "Wavebox"
    assert apps.generic_app("un tableur", installed).name == "LibreOffice Calc"
    assert apps.generic_app("Excel", installed).name == "LibreOffice Calc"


def test_launch_reports_the_window_that_opened(monkeypatch):
    from orapheo.mcp_servers import apps

    app = apps.App("org.mozilla.firefox.desktop", None, "Firefox")
    opened = [
        wayland.Window("w1", "Anciens"),
        wayland.Window("w2", "Nouvel onglet — Mozilla Firefox", "org.mozilla.firefox", {wayland.ACTIVATED}),
    ]
    monkeypatch.setattr(wayland, "list_windows", lambda: opened)
    monkeypatch.setattr(apps.time, "sleep", lambda s: None)
    expected = " Fenêtre « Nouvel onglet — Mozilla Firefox » ouverte au premier plan."
    assert apps._observe_launch(app, {"w1"}) == expected
    assert apps._observe_launch(app, None) == ""  # no compositor: nothing said
    monkeypatch.setattr(wayland, "list_windows", lambda: opened[:1])
    assert "Aucune fenêtre apparue" in apps._observe_launch(app, {"w1"}, wait_s=0.01)


# --- desktop tools ----------------------------------------------------------------------------


class FakeAccessibility:
    published: ClassVar[list] = []
    trees: ClassVar[dict] = {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    async def windows(self):
        return self.published

    async def tree(self, ref):
        return self.trees[ref]

    # acting: ``on_action[ref]`` changes the trees as the application would
    on_action: ClassVar[dict] = {}
    done: ClassVar[list] = []

    async def element(self, ref):
        found = [n for root in self.trees.values() for n in _walk(root) if n.ref == ref]
        if not found:
            raise AccessibilityUnavailable("element gone")
        return found[0]

    async def do_action(self, ref, index):
        self.done.append(("action", ref, index))
        self.on_action.get(ref, lambda: None)()
        return True

    async def set_text(self, ref, text):
        (await self.element(ref)).text = text
        self.done.append(("text", ref, text))
        return True

    focusable: ClassVar[bool] = True

    async def select_text(self, ref, length, start=0):
        self.done.append(("select", ref, length) if start == 0 else ("select", ref, length, start))
        return True

    async def insert_text(self, ref, position, text):
        field = await self.element(ref)
        field.text = field.text[:position] + text + field.text[position:]
        self.done.append(("insert", ref, position, text))
        return True

    async def delete_text(self, ref, start, end):
        field = await self.element(ref)
        field.text = field.text[:start] + field.text[end:]
        self.done.append(("delete", ref, start, end))
        return True

    selections: ClassVar[dict] = {}  # ref: (start, end)

    async def selection(self, ref):
        if ref not in self.selections:
            return None
        start, end = self.selections[ref]
        return start, end, (await self.element(ref)).text[start:end]

    async def grab_focus(self, ref):
        if self.focusable:
            (await self.element(ref)).states |= 1 << FOCUSED
        return True


def _walk(node):
    yield node
    for child in node.children:
        yield from _walk(child)


@pytest.fixture
def screen(monkeypatch):
    from orapheo.mcp_servers import desktop

    windows = [
        wayland.Window("w2", "guide.odt — LibreOffice Writer", "libreoffice-writer", {wayland.ACTIVATED}),
        wayland.Window("w1", "Wikipédia — Mozilla Firefox", "org.mozilla.firefox"),
        wayland.Window("w3", "Fichiers", "com.system76.CosmicFiles"),
        wayland.Window("w4", "Coffre — KeePassXC", "org.keepassxc.KeePassXC"),
    ]
    writer = window(node("paragraph", text="Bonjour.", actions=()), name="guide.odt — LibreOffice Writer")
    link = node("link", "Comment contribuer ?")
    firefox = window(link, name="Wikipédia — Mozilla Firefox")
    FakeAccessibility.published = [
        AppWindow("soffice", "guide.odt — LibreOffice Writer", writer.ref, False),
        AppWindow("Firefox", "Wikipédia — Mozilla Firefox", firefox.ref, True),
        AppWindow("keepassxc", "Coffre — KeePassXC", (":1.9", "/k"), False),
    ]
    FakeAccessibility.trees = {writer.ref: writer, firefox.ref: firefox}
    FakeAccessibility.link = link
    FakeAccessibility.on_action, FakeAccessibility.done = {}, []
    FakeAccessibility.focusable = True
    FakeAccessibility.selections = {}
    monkeypatch.setattr(desktop, "Accessibility", FakeAccessibility)
    monkeypatch.setattr(desktop, "last_selection", None)
    monkeypatch.setattr(desktop, "_primary", lambda: None)
    monkeypatch.setattr(desktop, "SETTLE_S", 0)
    monkeypatch.setattr(desktop, "SLOW_SETTLE_S", 0)
    monkeypatch.setattr(desktop, "last_read", None)
    monkeypatch.setattr(desktop, "_numbers", {})
    monkeypatch.setattr(desktop, "_compositor_windows", lambda: windows)
    monkeypatch.delenv("ORAPHEO_DESKTOP", raising=False)
    return desktop


def test_list_windows_says_what_can_be_read(screen):
    out = asyncio.run(screen.list_windows())
    assert out.splitlines() == [
        "Fenêtres ouvertes :",
        "- libreoffice-writer « guide.odt — LibreOffice Writer » (au premier plan, contenu lisible)",
        "- firefox « Wikipédia — Mozilla Firefox » (contenu lisible)",
        "- CosmicFiles « Fichiers » (contenu non lisible)",
        "- KeePassXC « Coffre — KeePassXC » (contenu lisible)",
    ]


def test_read_window(screen):
    # the compositor's active window, not the one the application claims (Firefox)
    out = asyncio.run(screen.read_window())
    assert out.startswith("Fenêtre « guide.odt — LibreOffice Writer » (soffice) (au premier plan) :\n")
    assert "paragraph : Bonjour." in out
    out = asyncio.run(screen.read_window("firefox", "contribuer"))
    assert "[2] link « Comment contribuer ? »" in out
    assert screen.last_read.numbers.refs[2] == FakeAccessibility.link.ref
    assert "Rien ne contient" in asyncio.run(screen.read_window("firefox", "banque"))
    with pytest.raises(ToolError, match=r"ne publie pas son contenu.*Firefox, LibreOffice Writer"):
        asyncio.run(screen.read_window("fichiers"))
    with pytest.raises(ToolError, match="interdite par la configuration"):
        asyncio.run(screen.read_window("keepassxc"))
    with pytest.raises(ToolError, match="aucune fenêtre ne correspond"):
        asyncio.run(screen.read_window("photoshop"))


def test_untitled_frame_matched_on_its_program(screen):
    """AccessKit (WordCraft): the frame has no title, the program has a single window."""
    windows = screen._compositor_windows()
    windows.append(wayland.Window("w5", "analyse - WordCraft", "wordcraft"))
    ribbon = window(node("push button", "Gras"), name="")
    FakeAccessibility.published.append(AppWindow("wordcraft", "", ribbon.ref, False))
    FakeAccessibility.trees[ribbon.ref] = ribbon
    assert "- wordcraft « analyse - WordCraft » (contenu lisible)" in asyncio.run(screen.list_windows())
    out = asyncio.run(screen.read_window("wordcraft"))
    assert out.startswith("Fenêtre « analyse - WordCraft » (wordcraft) :") and "« Gras »" in out
    windows.append(wayland.Window("w6", "rapport - WordCraft", "wordcraft"))  # which one? unknown
    assert "- wordcraft « analyse - WordCraft » (contenu non lisible)" in asyncio.run(screen.list_windows())


def test_a_programs_only_untitled_window_is_read(screen):
    """LibreOffice's « vérification terminée » box: untitled, beside the document's window."""
    windows = screen._compositor_windows()
    for w in windows:
        w.states = set()
    windows.append(wayland.Window("doc2", "lettre.odt — LibreOffice Writer", "soffice"))
    windows.append(wayland.Window("box", "", "soffice", {wayland.ACTIVATED}))
    box = window(
        node("label", "La vérification orthographique est terminée."), node("push button", "OK"), name=""
    )
    FakeAccessibility.published.append(AppWindow("soffice", "", box.ref, True))
    FakeAccessibility.trees[box.ref] = box
    out = asyncio.run(screen.read_window())
    assert "vérification orthographique est terminée" in out and "« OK »" in out
    windows.append(wayland.Window("box2", "", "soffice"))  # two untitled windows: which one? unknown
    with pytest.raises(ToolError, match="ne publie pas son contenu"):
        asyncio.run(screen.read_window())


def test_untitled_window_never_taken_for_another(screen):
    """A COSMIC file dialog has no title and publishes nothing: it is not another window."""
    windows = screen._compositor_windows()
    for w in windows:
        w.states = set()
    windows.append(wayland.Window("d", "", "CosmicFilesDialog", {wayland.ACTIVATED}))
    with pytest.raises(ToolError, match="ne publie pas son contenu"):
        asyncio.run(screen.read_window("CosmicFilesDialog"))
    with pytest.raises(ToolError, match="ne publie pas son contenu"):
        asyncio.run(screen.read_window())  # the one in front
    listed = asyncio.run(screen.list_windows())
    assert "- CosmicFilesDialog «  » (au premier plan, contenu non lisible)" in listed


def test_code_editor_without_screen_reader_mode_is_reported(screen, monkeypatch):
    """VSCodium started outside the assistant may stay out of its screen reader mode: the editor
    holds a sentence instead of the file, and the model is told how to turn the mode on."""
    hint = ("L'éditeur n'est pas accessible pour le moment. Pour activer le mode optimisé pour le "
            "lecteur d'écran, utilisez Maj+Alt+F4")  # fmt: skip
    field = node("entry", hint, states=1 << EDITABLE | 1 << ENABLED | 1 << FOCUSED, actions=())
    root = window(node("push button", "Fermer"), node("tree item", "resolve (fonction)"), field,
                  name="mail.py - VSCodium")  # fmt: skip
    FakeAccessibility.trees[root.ref] = root
    FakeAccessibility.published.append(AppWindow("codium", "mail.py - VSCodium", root.ref, True))
    windows = [wayland.Window("c", "mail.py - VSCodium", "codium", {wayland.ACTIVATED})]
    monkeypatch.setattr(screen, "_compositor_windows", lambda: windows)
    out = asyncio.run(screen.read_window())
    assert "mode « lecteur d'écran »" in out.splitlines()[0] and "shift+alt+F4" in out
    # also when looking for a function: the query finds only the outline
    out = asyncio.run(screen.read_window(query="resolve"))
    assert "shift+alt+F4" in out and "resolve (fonction)" in out
    root.children.remove(field)
    assert "shift+alt+F4" not in asyncio.run(screen.read_window())


def test_window_reading_switched_off(screen, monkeypatch):
    monkeypatch.setenv("ORAPHEO_DESKTOP", json.dumps({"read_windows": False}))
    with pytest.raises(ToolError, match="désactivée"):
        asyncio.run(screen.read_window())
    assert "contenu non lisible" in asyncio.run(screen.list_windows())


def test_focus_window(screen, monkeypatch):
    activated = []
    monkeypatch.setattr(screen, "activate", activated.append)
    expected = "Fenêtre « Wikipédia — Mozilla Firefox » (firefox) au premier plan."
    assert screen.focus_window("firefox") == expected
    assert screen.focus_window("wikipédia").startswith("Fenêtre « Wikipédia")
    assert activated == ["w1", "w1"]


def test_user_and_machine_names_are_hidden(screen, monkeypatch):
    import getpass
    import socket
    from pathlib import Path

    from orapheo.userdirs import mask_private

    monkeypatch.setattr(getpass, "getuser", lambda: "jdupont")
    monkeypatch.setattr(socket, "gethostname", lambda: "bureau-jd.local")
    home = Path("/home/jdupont")
    title = "jdupont@bureau-jd:/home/jdupont/projets — Terminal"
    assert mask_private(title, home) == "utilisateur@ordinateur:~/projets — Terminal"
    assert mask_private("Jdupontage et jdupont-x", home) == "Jdupontage et jdupont-x"
    monkeypatch.setattr(Path, "home", lambda: home)
    windows = [wayland.Window("t", title, "com.system76.CosmicTerm", {wayland.ACTIVATED})]
    monkeypatch.setattr(screen, "_compositor_windows", lambda: windows)
    assert "jdupont" not in asyncio.run(screen.list_windows())
    with pytest.raises(ToolError) as error:
        asyncio.run(screen.read_window())
    assert "jdupont" not in str(error.value) and "utilisateur@ordinateur" in str(error.value)


def test_desktop_settings_reach_the_servers(monkeypatch):
    from orapheo.mcp_servers._common import desktop_settings, launch_env

    monkeypatch.setenv("ORAPHEO_DESKTOP", json.dumps({"read_windows": False, "apps": {"browser": SYSTEM},
                                                   "unknown": 1}))  # fmt: skip
    settings = desktop_settings()
    assert not settings.read_windows and settings.apps == {"browser": SYSTEM}
    assert "ACCESSIBILITY_ENABLED" not in launch_env()
    monkeypatch.setenv("ORAPHEO_DESKTOP", "{}")
    assert launch_env()["ACCESSIBILITY_ENABLED"] == "1"  # Chromium and Electron publish their tree


def test_reading_a_window_is_confirmed_by_default():
    from orapheo.agent.permissions import Policy
    from orapheo.config import PermissionsConfig

    policy = Policy(PermissionsConfig())
    model = "nvidia/nemotron-3.5-lightning:free"
    assert policy.level(model, "read_window", "desktop", risky=False) == "confirm"
    assert policy.level(model, "list_windows", "desktop", risky=False) == "allow"
    assert policy.level("unknown/model", "read_window", "desktop", risky=False) == "confirm"
    custom = PermissionsConfig(models={model: {"categories": {"desktop": "allow"}}})
    assert Policy(custom).level(model, "read_window", "desktop", risky=False) == "allow"


def test_actions_are_described_for_the_confirmation():
    from orapheo.agent.journal import action_label

    act = {"tool": "act", "arguments": {"element": 3, "label": "Nom", "action": "saisir", "text": "Jean"}}
    assert action_label(act) == "saisir « Jean » dans « Nom »"
    act["arguments"].update(action="cliquer", label="Envoyer")
    assert action_label(act) == "cliquer sur « Envoyer »"
    act["arguments"].update(action="remplacer", label="texte du document", find="pain", text="riz")
    assert action_label(act) == "remplacer « pain » par « riz » dans « texte du document »"
    act["arguments"].update(text="")
    assert action_label(act) == "supprimer « pain » dans « texte du document »"
    act["arguments"].update(action="inserer", text="Note")
    assert action_label(act) == "insérer « Note » après « pain » dans « texte du document »"
    act["arguments"].update(find=None)
    assert action_label(act) == "insérer « Note » à la fin de « texte du document »"
    keys = {"tool": "press_keys", "arguments": {"keys": "ctrl+s", "window": "Writer"}}
    assert action_label(keys) == "appuyer sur « ctrl+s » dans « Writer »"


@pytest.mark.parametrize(
    ("tool", "arguments", "said"),
    [
        ("press_keys", {"keys": "alt+F4", "window": "COSMIC Files"}, "fermer « COSMIC Files »"),
        ("press_keys", {"keys": "Alt + f4"}, "fermer la fenêtre au premier plan"),
        ("press_keys", {"keys": "ctrl+s", "window": "Writer"}, "enregistrer dans « Writer »"),
        ("press_keys", {"keys": "Ctrl+Maj+S"}, "enregistrer sous un autre nom"),
        ("press_keys", {"keys": "maj+suppr"}, "supprimer définitivement la sélection"),
        ("press_keys", {"keys": "Entrée"}, "valider"),
        ("press_keys", {"keys": "Tab Tab Entrée"}, "appuyer sur « Tab Tab Entrée »"),  # said as such
        ("press_keys", {"keys": "ctrl+k", "window": "Firefox"}, "appuyer sur « ctrl+k » dans « Firefox »"),
        ("press_keys", {"keys": "hyper+x"}, "appuyer sur « hyper+x »"),  # not understood: as such
        ("trash_path", {"path": "~/a.txt"}, "mettre à la corbeille « ~/a.txt »"),
        ("move_path", {"source": "~/a.txt", "destination": "b.txt"}, "renommer « ~/a.txt » en « b.txt »"),
        ("move_path", {"source": "~/a", "destination": "~/Images"}, "déplacer « ~/a » vers « ~/Images »"),
        ("launch_app", {"name": "Firefox"}, "lancer « Firefox »"),
        ("act", {"label": "Envoyer", "action": "cliquer"}, "cliquer sur « Envoyer »"),
    ],
)
def test_actions_said_for_the_confirmation(tool, arguments, said):
    """What the action will do, not how (« fermer », not « appuyer sur alt+F4 »)."""
    from orapheo.agent.journal import action_request

    assert action_request({"tool": tool, "arguments": arguments}) == said


# --- acting -------------------------------------------------------------------------------------


def test_changes_between_two_readings():
    from orapheo.desktop.tree import changes

    before = "\n".join(["[1] frame « F »", "  [2] entry « Nom » (focus, modifiable)",
                        "  [3] push button « OK »", "  [4] label « vieux »"])  # fmt: skip
    after = "\n".join(["[1] frame « F »", "  [2] entry « Nom » : Jean (modifiable)",
                       "  [3] push button « OK » (focus)", "  [5] label « Bonjour »"])  # fmt: skip
    assert changes(before, after) == (
        "Modifié :\n  [2] entry « Nom » : Jean (modifiable)\n  [5] label « Bonjour »"
    )
    assert changes(before, before.replace("(focus, modifiable)", "(modifiable)")) == ""  # the focus moved
    assert changes(before, "[1] frame « F »\n  [9] link « a »\n  [10] link « b »\n  [11] link « c »") is None
    assert "Disparu (2)" in changes(before, "[1] frame « F »\n  [3] push button « OK »")


def test_numbers_stay_from_one_reading_to_the_next():
    ok, cancel = node("push button", "OK"), node("push button", "Annuler")
    numbers, root = Numbers(), window(ok, cancel)
    first = render(root, numbers=numbers).text
    assert "[2] push button « OK »" in first and "[3] push button « Annuler »" in first
    root.children.insert(0, node("label", "Enregistré", actions=()))
    second = render(root, numbers=numbers).text
    assert "[4] label « Enregistré »" in second and "[2] push button « OK »" in second


def form(screen, monkeypatch):
    """A form window in front: a field, a check box, a button that writes a label."""
    name = node("text", "Nom", states=1 << EDITABLE | 1 << ENABLED, actions=())
    name.interfaces = ["org.a11y.atspi.EditableText"]
    accept = node("check box", "Accepter")
    ok = node("push button", "Valider")
    for n in (accept, ok):
        n.interfaces = ["org.a11y.atspi.Action"]
    root = window(name, accept, ok, name="Formulaire")
    FakeAccessibility.trees[root.ref] = root
    FakeAccessibility.published.append(AppWindow("form", "Formulaire", root.ref, True))
    windows = [wayland.Window("f", "Formulaire", "form", {wayland.ACTIVATED})]
    monkeypatch.setattr(screen, "_compositor_windows", lambda: windows)
    asyncio.run(screen.read_window())
    return types.SimpleNamespace(root=root, name=name, accept=accept, ok=ok, windows=windows)


def agreed(kind):
    """The call's context, once the user said yes to that kind of action."""
    meta = {"orapheo/confirmed": kind}
    return types.SimpleNamespace(request_context=types.SimpleNamespace(meta=meta))


def test_what_cannot_be_undone_waits_for_the_user(screen, monkeypatch):
    f = form(screen, monkeypatch)
    f.ok.name = "Envoyer le formulaire"
    # the element's real name counts, not the part of it the model gives
    with pytest.raises(ToolError, match="irréversible"):
        asyncio.run(screen.act(4, "formulaire"))
    with pytest.raises(ToolError, match="irréversible"):
        asyncio.run(screen.act(4, "Envoyer", ctx=agreed("delete")))  # agreed to something else
    assert FakeAccessibility.done == []
    assert "Cliqué" in asyncio.run(screen.act(4, "Envoyer", ctx=agreed("send")))


def test_the_ok_of_a_box_does_what_its_question_says(screen, monkeypatch):
    f = form(screen, monkeypatch)
    question = node("label", "Supprimer définitivement ces fichiers ?", actions=())
    f.ok.name = "OK"
    f.root.children.insert(0, question)
    assert "Cliqué" in asyncio.run(screen.act(4, "OK"))  # a window, not a box
    f.root.role = "dialog"
    with pytest.raises(ToolError, match=r'"kind": "delete".*Supprimer définitivement ces fichiers'):
        asyncio.run(screen.act(4, "OK"))
    question.name = "La copie est terminée."
    assert "Cliqué" in asyncio.run(screen.act(4, "OK"))


def test_keys_that_cannot_be_undone_wait_for_the_user(screen, monkeypatch):
    f = form(screen, monkeypatch)
    pressed = []
    monkeypatch.setattr(screen.keyboard, "press", pressed.append)
    f.ok.name = "Envoyer"
    asyncio.run(screen.press_keys("Entrée"))  # the button does not have the focus
    f.ok.states |= 1 << FOCUSED
    for keys in ("Entrée", "Espace", "ctrl+Entrée", "maj+Suppr"):
        with pytest.raises(ToolError, match="irréversible"):
            asyncio.run(screen.press_keys(keys))
    assert pressed == ["Entrée"]
    asyncio.run(screen.press_keys("Entrée", ctx=agreed("send")))
    asyncio.run(screen.press_keys("Tab"))
    assert pressed == ["Entrée", "Entrée", "Tab"]


def test_act_and_see_what_changed(screen, monkeypatch):
    f = form(screen, monkeypatch)
    out = asyncio.run(screen.act(2, "Nom", "saisir", "Jean"))
    assert out.splitlines() == [
        "Saisi « Jean » dans text « Nom ».",
        "Changements dans la fenêtre :",
        "Modifié :",
        "  [2] text « Nom » : Jean (modifiable)",
    ]
    FakeAccessibility.on_action[f.ok.ref] = lambda: f.root.children.append(
        node("label", "Bonjour Jean", actions=())
    )
    out = asyncio.run(screen.act(4, "valider", "cliquer"))
    assert out.endswith("Apparu :\n  [5] label « Bonjour Jean »")
    f.accept.states |= 1 << CHECKED
    assert (
        asyncio.run(screen.act(3, "Accepter", "cocher"))
        == "check box « Accepter » était déjà coché : rien à faire."
    )

    with pytest.raises(ToolError, match="n° 4 est push button « Valider », pas « Annuler »"):
        asyncio.run(screen.act(4, "Annuler"))
    with pytest.raises(ToolError, match="pas d'élément n° 42"):
        asyncio.run(screen.act(42, "Envoyer"))
    # a wrong number with the only element of that name (a number guessed after open_url): found
    out = asyncio.run(screen.act(42, "valider"))
    assert out.startswith(
        "(n° 42 inexact : élément trouvé par son nom, n° 4) Cliqué sur push button « Valider »"
    )
    with pytest.raises(ToolError, match="pas un champ de saisie"):
        asyncio.run(screen.act(4, "Valider", "saisir", "x"))


def test_act_reports_a_window_it_opened(screen, monkeypatch):
    f = form(screen, monkeypatch)
    dialog = window(node("push button", "OK"), name="Confirmer ?")
    FakeAccessibility.trees[dialog.ref] = dialog
    FakeAccessibility.published.append(AppWindow("form", "Confirmer ?", dialog.ref, True))

    def open_dialog():
        f.windows[0].states = set()
        f.windows.append(wayland.Window("d", "Confirmer ?", "form", {wayland.ACTIVATED}))

    FakeAccessibility.on_action[f.ok.ref] = open_dialog
    out = asyncio.run(screen.act(4, "Valider"))
    assert "Nouvelle fenêtre au premier plan : « Confirmer ? » (form)." in out
    assert "push button « OK »" in out and screen.last_read.title == "Confirmer ?"


def test_another_window_in_front_is_not_taken_for_a_result(screen, monkeypatch):
    f = form(screen, monkeypatch)
    user = wayland.Window("u", "Mes courriels", "mail")
    f.windows.append(user)

    def user_switches():  # the user went to another window meanwhile
        f.windows[0].states, user.states = set(), {wayland.ACTIVATED}

    FakeAccessibility.on_action[f.ok.ref] = user_switches
    out = asyncio.run(screen.act(4, "Valider"))
    assert "courriels" not in out and out.endswith("Aucun changement visible dans la fenêtre.")


def test_typing_then_enter_only_in_the_window_in_front(screen, monkeypatch):
    f = form(screen, monkeypatch)
    pressed = []
    monkeypatch.setattr(screen.keyboard, "press", pressed.append)
    monkeypatch.setattr(screen, "activate", lambda window_id: None)  # the compositor refuses
    f.windows[0].states = set()
    out = asyncio.run(screen.act(2, "Nom", "saisir", "Jean", submit=True))
    assert out.startswith("Saisi « Jean » dans text « Nom », mais non validé") and pressed == []
    f.windows[0].states = {wayland.ACTIVATED}
    out = asyncio.run(screen.act(2, "Nom", "saisir", "Marie", submit=True))
    assert out.startswith("Saisi « Marie » dans text « Nom » et validé.") and pressed == ["Entrée"]


def test_open_an_element_with_enter(screen, monkeypatch):
    """A mail's attachment opens on a double click: Enter on the focused element instead."""
    f = form(screen, monkeypatch)
    pressed = []
    monkeypatch.setattr(screen.keyboard, "press", pressed.append)
    out = asyncio.run(screen.act(4, "Valider", "ouvrir"))
    assert out.startswith("Ouvert push button « Valider » (Entrée sur l'élément).") and pressed == ["Entrée"]
    monkeypatch.setattr(screen, "activate", lambda window_id: None)  # the compositor refuses
    f.windows[0].states = set()
    with pytest.raises(ToolError, match="pas pu passer au premier plan"):
        asyncio.run(screen.act(4, "Valider", "ouvrir"))
    assert pressed == ["Entrée"]


def test_action_names_without_letters_are_asked_one_by_one():
    """Thunderbird translates its action names as « ;; »: the real name (« click ») is asked."""
    from orapheo.desktop.atspi import Accessibility

    a11y = Accessibility.__new__(Accessibility)

    async def call(ref, interface, method, signature=None, body=()):
        return ([(";;", "", "")],) if method == "GetActions" else ("click",)

    a11y.call = call
    element = Node((":1.1", "/a"))
    asyncio.run(a11y._read_actions(element))
    assert element.actions == ["click"]


def test_mail_written_in_sections_is_read_with_its_links():
    """An HTML mail made of <div> (Thunderbird): its text and links are in sections."""
    link = node("link", "lnkd.in/p/esAN")
    body = node("section", text="Voici le lien : \ufffc", children=[link], actions=())
    mail = node(
        "document web", "bts ciel", children=[node("section", children=[body], actions=())], actions=()
    )
    sender = node("section", text="Natacha", actions=())
    cell = node("table cell", "Natacha 26/11/2026 bts ciel", children=[sender])
    root = window(cell, mail, name="Courrier entrant")
    for n in (body, link, *mail.children):
        n.in_document = True
    out = render(root, max_chars=6000)
    assert "[4] section : Voici le lien : [5 lnkd.in/p/esAN]" in out.text  # the link can be clicked
    assert out.text.count("Natacha") == 1  # outside a document, a cell's sections are echoes
    assert out.refs[5] == link.ref


def test_empty_document_is_said(screen):
    mail = window(node("document web", "trombi"), name="Courrier entrant")
    FakeAccessibility.trees[mail.ref] = mail
    FakeAccessibility.published.append(AppWindow("Thunderbird", "Courrier entrant", mail.ref, False))
    screen._compositor_windows().append(wayland.Window("t", "Courrier entrant", "org.mozilla.Thunderbird"))
    assert "document web « trombi » (vide)" in asyncio.run(screen.read_window("thunderbird"))


def test_act_needs_a_reading_first(screen):
    with pytest.raises(ToolError, match="la lire d'abord"):
        asyncio.run(screen.act(1, "OK"))


def test_keys():
    from orapheo.desktop.keys import KeyNameError, parse

    assert parse("ctrl+s") == [(["ctrl"], "s")]
    assert parse("Ctrl + Maj + T") == [(["ctrl", "shift"], "t")]
    assert parse("Tab Tab Entrée") == [([], "Tab"), ([], "Tab"), ([], "Return")]
    assert parse("échap, retour arrière, F5") == [([], "Escape"), ([], "BackSpace"), ([], "F5")]
    with pytest.raises(KeyNameError):
        parse("hyper+x")
    with pytest.raises(KeyNameError):
        parse("bonjour")


def test_press_keys_in_the_window_named(screen, monkeypatch):
    from orapheo.desktop import keys

    class Board:
        pressed: ClassVar[list] = []

        def press(self, combos):
            self.pressed.append(combos)

    monkeypatch.setattr(keys, "_backend", Board)
    monkeypatch.setattr(screen.asyncio, "sleep", _no_sleep)
    f = form(screen, monkeypatch)
    monkeypatch.setattr(screen, "activate", lambda window_id: None)
    out = asyncio.run(screen.press_keys("ctrl+s", "Formulaire"))
    assert out.startswith("Touches « ctrl+s » envoyées à « Formulaire ».")
    assert Board.pressed == [[(["ctrl"], "s")]]
    f.windows[0].states = set()  # it did not come to the front: nothing sent
    with pytest.raises(ToolError, match="pas au premier plan"):
        asyncio.run(screen.press_keys("Entrée", "Formulaire"))
    assert len(Board.pressed) == 1


def test_keys_sent_elsewhere_say_nothing_of_the_window_read_last(screen, monkeypatch):
    """The page read last (another request's, closed since) is not observed when the keys go to
    another window: « … s'est fermée » was repeated after each key."""
    from orapheo.desktop import keys

    monkeypatch.setattr(keys, "_backend", type("Board", (), {"press": lambda self, combos: None}))
    monkeypatch.setattr(screen.asyncio, "sleep", _no_sleep)
    monkeypatch.setattr(
        screen, "last_read", screen.Reading((":1.5", "/gone"), "Firefox", "Pronote", "", {}, window_id="w1")
    )
    out = asyncio.run(screen.press_keys("ctrl+End"))  # w2, Writer, is in front
    assert out == "Touches « ctrl+End » envoyées à « guide.odt — LibreOffice Writer »."


def test_wtype_fallback_arguments(monkeypatch):
    from orapheo.desktop import keys

    runs = []
    monkeypatch.setattr(keys, "_run", runs.append)
    keys.Wtype().press(keys.parse("ctrl+s Entrée"))
    keys.Wtype().type_text("-x")
    assert runs == [["wtype", "-M", "ctrl", "-k", "s", "-m", "ctrl", "-k", "Return"], ["wtype", "--", "-x"]]


async def _ignored(self, ref, text):
    return True  # accepted, without effect


async def _no_sleep(seconds):
    pass


def test_fields_that_cannot_be_written_are_typed_on_the_keyboard(screen, monkeypatch):
    f = form(screen, monkeypatch)
    f.name.interfaces = []  # Chromium: an editable field without EditableText
    keys_pressed, typed = [], []
    monkeypatch.setattr(screen.keyboard, "available", lambda: True)
    monkeypatch.setattr(screen.keyboard, "press", keys_pressed.append)
    monkeypatch.setattr(screen.keyboard, "type_text", typed.append)
    f.name.text = "ancien"
    out = asyncio.run(screen.act(2, "Nom", "saisir", "Jean"))
    assert out.startswith("Saisi « Jean » dans text « Nom » (au clavier).")
    assert keys_pressed == [] and typed == ["Jean"]  # the old text selected, then replaced
    assert ("select", f.name.ref, 6) in FakeAccessibility.done

    f.name.interfaces = ["org.a11y.atspi.EditableText"]  # written, but ignored by the page (Gmail)
    monkeypatch.setattr(FakeAccessibility, "set_text", _ignored)
    f.name.text = "aEssai"
    out = asyncio.run(screen.act(2, "Nom", "saisir", "Essai"))
    assert "(au clavier)" in out and typed == ["Jean", "Essai"]

    FakeAccessibility.focusable = False  # the field did not take the focus: nothing typed
    f.name.states &= ~(1 << FOCUSED)
    monkeypatch.setattr(screen, "FOCUS_WAIT_S", 0.2)
    with pytest.raises(ToolError, match="n'a pas pris le focus"):
        asyncio.run(screen.act(2, "Nom", "saisir", "Marie"))
    assert typed == ["Jean", "Essai"]


def test_an_action_far_down_a_long_page_is_seen(screen, monkeypatch):
    buttons = [node("push button", f"Bouton {i}") for i in range(400)]
    for b in buttons:
        b.interfaces = ["org.a11y.atspi.Action"]
    root = window(*buttons, name="Longue page")
    FakeAccessibility.trees[root.ref] = root
    FakeAccessibility.published.append(AppWindow("web", "Longue page", root.ref, True))
    monkeypatch.setattr(
        screen,
        "_compositor_windows",
        lambda: [wayland.Window("p", "Longue page", "web", {wayland.ACTIVATED})],
    )
    out = asyncio.run(screen.read_window())
    assert "Bouton 390" not in out and "la suite avec part=2" in out
    last = screen.last_read.numbers.by_ref[buttons[390].ref]  # numbered with the whole page
    FakeAccessibility.on_action[buttons[390].ref] = lambda: root.children.append(
        node("label", "Envoyé", actions=())
    )
    out = asyncio.run(screen.act(last, "Bouton 390"))
    assert out.endswith("Apparu :\n  [402] label « Envoyé »")


def test_results_page_read_once_loaded(monkeypatch):
    from orapheo.desktop import page

    link = node("link", "Météo Brest - demain")
    forecast = node("paragraph", text="Demain : 11 °C, vent fort", actions=())
    results = node("document web", "météo brest demain at DuckDuckGo", children=[link], actions=())
    hidden_tab = node("document web", "Ma banque", children=[node("paragraph", text="solde", actions=())])
    hidden_tab.states = 1 << VISIBLE  # another tab: not on screen
    frame = window(hidden_tab, results, name="météo brest demain at DuckDuckGo — Mozilla Firefox")
    windows = [wayland.Window("f", "météo brest demain at DuckDuckGo — Mozilla Firefox", "firefox")]
    monkeypatch.setattr(wayland, "list_windows", lambda: windows)
    reads = []

    class Reader(FakeAccessibility):
        published: ClassVar[list] = [AppWindow("Firefox", windows[0].title, frame.ref, True)]

        async def tree(self, ref):
            reads.append(ref)
            if len(reads) == 2:  # the results arrive after the title
                results.children.append(forecast)
            return frame

    monkeypatch.setattr(page, "Accessibility", Reader)
    monkeypatch.setattr(page, "POLL_S", 0)
    text = asyncio.run(page.read_search_page("météo Brest demain"))
    assert text.splitlines() == [
        "document web « météo brest demain at DuckDuckGo »",
        "  link « Météo Brest - demain »",
        "  paragraph : Demain : 11 °C, vent fort",
    ]
    assert "solde" not in text and len(reads) == 3
    monkeypatch.setattr(wayland, "list_windows", lambda: [])
    assert asyncio.run(page.read_search_page("météo Brest", wait_s=0.01)) is None


def test_role_named_from_its_number_without_get_role_name():
    """AccessKit gives no GetRoleName, only GetRole (asked once per application)."""
    from orapheo.desktop.atspi import Accessibility

    calls = []

    async def call(self, ref, interface, method, signature=None, body=()):
        calls.append((ref[0], method))
        if method == "GetRoleName":
            if ref[0] == ":1.5":
                raise RuntimeError("GetRoleName: Unknown method 'GetRoleName'")
            return ("push button",)
        return ({"/a": 43, "/b": 73, "/c": 999}[ref[1]],)

    a11y = Accessibility()
    a11y.call = call.__get__(a11y)
    assert asyncio.run(a11y.role((":1.5", "/a"))) == "push button"
    assert asyncio.run(a11y.role((":1.5", "/b"))) == "paragraph"
    assert asyncio.run(a11y.role((":1.5", "/c"))) == "unknown"
    assert calls.count((":1.5", "GetRoleName")) == 1
    assert asyncio.run(a11y.role((":1.6", "/a"))) == "push button"
    assert (":1.6", "GetRole") not in calls


def test_multi_line_field_written_line_by_line():
    """A text editor's body (GTK 4 « text box »): its lines, not 300 characters on one line;
    the editor's minimap, repeating the same text, is not written twice."""
    from orapheo.desktop.atspi import EDITABLE_TEXT

    body = node("text box", text="Première ligne.\n\nTroisième : 10 €.\n", actions=())
    body.interfaces = [EDITABLE_TEXT]
    minimap = node("text box", text=body.text, actions=())
    minimap.interfaces = [EDITABLE_TEXT]
    single = node("entry", "Rechercher", text="une ligne")
    single.interfaces = [EDITABLE_TEXT]
    out = render(window(body, minimap, single, name="notes.txt — Éditeur de texte")).text
    assert out.splitlines() == [
        "[1] frame « notes.txt — Éditeur de texte »",
        "  [2] text box « texte du document »",
        "    | Première ligne.",
        "    | ",
        "    | Troisième : 10 €.",
        "  [3] entry « Rechercher » : une ligne",
    ]
    assert render(window(body), query="troisieme").text.splitlines()[-1] == "    | Troisième : 10 €."


def test_changes_in_a_field_s_lines():
    before = "[1] frame « a »\n  [2] text « a.txt »\n    | un\n    | deux"
    after = "[1] frame « a »\n  [2] text « a.txt »\n    | un\n    | DEUX\n    | trois"
    assert changes(before, after) == "Modifié :\n    | DEUX\nApparu :\n    | trois"


def test_unnamed_editor_body_designated_by_its_given_name(screen):
    from orapheo.desktop.atspi import EDITABLE_TEXT

    body = node("text box", text="a\nb")
    assert not screen._matches_label("texte du document", body)  # not an editable field
    body.interfaces = [EDITABLE_TEXT]
    assert screen._matches_label("texte du document", body)
    assert not screen._matches_label("texte du document", node("text", "notes.txt", text="a\nb"))


def editor(screen, monkeypatch, text):
    """A text editor in front, its body read."""
    from orapheo.desktop.atspi import EDITABLE_TEXT

    body = node("text box", text=text, states=1 << EDITABLE | 1 << ENABLED, actions=())
    body.interfaces = [EDITABLE_TEXT]
    root = window(body, name="liste.txt — Éditeur")
    FakeAccessibility.trees[root.ref] = root
    FakeAccessibility.published.append(AppWindow("editor", "liste.txt — Éditeur", root.ref, True))
    windows = [wayland.Window("e", "liste.txt — Éditeur", "editor", {wayland.ACTIVATED})]
    monkeypatch.setattr(screen, "_compositor_windows", lambda: windows)
    asyncio.run(screen.read_window())
    return body


def test_passages_replaced_and_text_inserted(screen, monkeypatch):
    body = editor(screen, monkeypatch, "Courses :\nDu pain et du beurre.\nL’huile d’olive.\nFin.\n")

    def act(**kwargs):
        return asyncio.run(screen.act(2, "texte du document", **kwargs))

    # copied with straight apostrophes: the typographic ones of the text are found
    out = act(action="remplacer", find="L'huile d'olive.", text="Le vinaigre.")
    assert out.startswith(
        "Remplacé « L’huile d’olive. » par « Le vinaigre. » dans text box « texte du document »."
    )
    assert "Modifié :\n    | Le vinaigre." in out  # only the changed line goes back to the model
    act(action="inserer", find="Du pain et du beurre.", text="\nTomates.")
    act(action="inserer", find="Courses :", position="avant", text="Samedi\n")
    act(action="inserer", text="\nNote.")  # at the end, before the file's last line break
    out = act(action="remplacer", find=" et du beurre", text="")  # the space given goes too
    assert out.startswith("Supprimé « et du beurre » dans text box")
    assert body.text == "Samedi\nCourses :\nDu pain.\nTomates.\nLe vinaigre.\nFin.\nNote.\n"
    with pytest.raises(ToolError, match="introuvable"):
        act(action="remplacer", find="chocolat", text="x")
    with pytest.raises(ToolError, match="se trouve 2 fois"):
        act(action="remplacer", find="e.", text="x")
    with pytest.raises(ToolError, match="passage à remplacer manquant"):
        act(action="remplacer", text="x")
    assert body.text.startswith("Samedi")


def test_edit_ignored_by_the_application_is_typed(screen, monkeypatch):
    """Written directly but ignored (web page, VSCodium): typed over a selected passage. The
    cursor is never placed alone (VSCodium ignores it): an insertion retypes its neighbour."""
    body = editor(screen, monkeypatch, "Bonjour Jean,\nÀ demain.\n")

    async def ignored(self, ref, *args):
        return True

    monkeypatch.setattr(FakeAccessibility, "delete_text", ignored)
    monkeypatch.setattr(FakeAccessibility, "insert_text", ignored)
    monkeypatch.setattr(screen.keyboard, "available", lambda: True)
    typed = []

    def type_text(text):  # replaces the last selection, as the application would
        typed.append(text)
        _, _, length, *start = FakeAccessibility.done[-1]
        start = start[0] if start else 0
        body.text = body.text[:start] + text + body.text[start + length :]

    monkeypatch.setattr(screen.keyboard, "type_text", type_text)

    def act(**kwargs):
        return asyncio.run(screen.act(2, "texte du document", **kwargs))

    out = act(action="remplacer", find="Jean", text="Marie")
    assert "Remplacé « Jean » par « Marie »" in out and "(au clavier)" in out
    act(action="inserer", find="À demain.", position="avant", text="Bises,\n")
    act(action="inserer", find="Bonjour Marie,", text=" bon dimanche,")
    act(action="inserer", text="\nPaul")
    assert typed == ["Marie", "Bises,\nÀ demain.", "Bonjour Marie, bon dimanche,", ".\nPaul"]
    assert body.text == "Bonjour Marie, bon dimanche,\nBises,\nÀ demain.\nPaul\n"
    assert all(d[2] > 0 for d in FakeAccessibility.done if d[0] == "select")  # always a selection


def test_window_found_again_after_its_title_changed(screen, monkeypatch):
    """« ● fichier.txt » once modified (VSCodium): the window read is found by its id."""
    editor(screen, monkeypatch, "a\nb")
    windows = screen._compositor_windows()
    windows[0] = wayland.Window("e", "● liste.txt — Éditeur", "editor", set())
    activated = []
    monkeypatch.setattr(screen, "activate", activated.append)
    assert not asyncio.run(screen._bring_to_front(screen.last_read))  # asked, not in front yet
    assert activated == ["e"]


def test_editor_under_a_static_is_not_flattened():
    """VSCodium: Monaco's field sits under a « static » of the tab; it must not be written as
    text inside the line above (its content was lost)."""
    from orapheo.desktop.atspi import EDITABLE

    body = node("entry", "app.py", text="import os\nprint(os.name)", states=1 << EDITABLE | 1 << ENABLED)
    holder = node("static", text="￼", children=[node("section", text="￼", children=[body])], actions=())
    tab = node("section", "app.py", text="￼", children=[holder], actions=())
    out = render(window(tab)).text
    assert "    [3] entry « app.py » (modifiable)\n      | import os\n      | print(os.name)" in out


# --- selection and clipboard --------------------------------------------------------------------

TEXT_IFACE = "org.a11y.atspi.Text"
EDIT_IFACE = "org.a11y.atspi.EditableText"


def _writer_paragraph(screen):
    """The paragraph of the Writer window in front (screen fixture), editable."""
    writer = FakeAccessibility.trees[FakeAccessibility.published[0].ref]
    paragraph = writer.children[0]
    paragraph.text = "Le chat dort sur le canapé."
    paragraph.interfaces = [TEXT_IFACE, EDIT_IFACE]
    return paragraph


def test_selection_in_a_field_can_be_replaced(screen):
    paragraph = _writer_paragraph(screen)
    FakeAccessibility.selections = {paragraph.ref: (3, 7)}
    out = asyncio.run(screen.get_selection())
    assert out == (
        "Texte sélectionné dans « guide.odt — LibreOffice Writer » (soffice), dans un texte "
        "modifiable : replace_selection peut le remplacer :\nchat"
    )
    out = asyncio.run(screen.replace_selection("chien"))
    assert out == "Sélection remplacée dans « guide.odt — LibreOffice Writer »."
    assert paragraph.text == "Le chien dort sur le canapé."
    # replaced again: the text has changed since the selection was read
    with pytest.raises(ToolError, match="le texte a changé"):
        asyncio.run(screen.replace_selection("loup"))


def test_nothing_selected(screen, monkeypatch):
    _writer_paragraph(screen)
    with pytest.raises(ToolError, match=r"aucun texte sélectionné dans « guide\.odt"):
        asyncio.run(screen.get_selection())
    # an old selection made elsewhere: not shown in the window in front
    monkeypatch.setattr(screen, "_primary", lambda: "mot de passe du wifi")
    with pytest.raises(ToolError, match="aucun texte sélectionné"):
        asyncio.run(screen.get_selection())
    with pytest.raises(ToolError, match="la lire d'abord avec get_selection"):
        asyncio.run(screen.replace_selection("x"))
    # an application that does not say what is selected: the desktop's selection, in the window
    monkeypatch.setattr(screen, "_primary", lambda: "sur le canapé")
    out = asyncio.run(screen.get_selection())
    assert out.endswith("dans un texte modifiable : replace_selection peut le remplacer :\nsur le canapé")
    paragraph = FakeAccessibility.trees[FakeAccessibility.published[0].ref].children[0]
    paragraph.interfaces = [TEXT_IFACE]
    out = asyncio.run(screen.get_selection())
    assert out.endswith("dans un texte non modifiable :\nsur le canapé")


def test_selection_over_a_link_taken_from_the_desktop(screen, monkeypatch):
    """A web page: the paragraph holds the selection with a placeholder for the link; the
    desktop's selection has the whole text."""
    link = node("link", "Wikipédia", text="Wikipédia")
    paragraph = node("paragraph", text="Voir ￼ pour la suite.", children=[link], actions=())
    paragraph.interfaces = link.interfaces = [TEXT_IFACE]
    page = window(paragraph, name="Wikipédia — Mozilla Firefox")
    FakeAccessibility.trees[FakeAccessibility.published[1].ref] = page
    FakeAccessibility.selections = {paragraph.ref: (0, 12), link.ref: (0, 9)}
    windows = [
        wayland.Window("w1", "Wikipédia — Mozilla Firefox", "org.mozilla.firefox", {wayland.ACTIVATED})
    ]
    monkeypatch.setattr(screen, "_compositor_windows", lambda: windows)
    monkeypatch.setattr(screen, "_primary", lambda: "Voir Wikipédia pour la suite.")
    out = asyncio.run(screen.get_selection())
    assert out.endswith("dans un texte non modifiable :\nVoir Wikipédia pour la suite.")
    with pytest.raises(ToolError, match="pas dans un texte modifiable"):
        asyncio.run(screen.replace_selection("See Wikipedia"))


def test_selection_in_a_window_that_cannot_be_read(screen, monkeypatch):
    windows = [wayland.Window("w3", "Fichiers", "com.system76.CosmicFiles", {wayland.ACTIVATED})]
    monkeypatch.setattr(screen, "_compositor_windows", lambda: windows)
    primary = ["rapport.pdf"]
    monkeypatch.setattr(screen, "_primary", lambda: primary[0])
    out = asyncio.run(screen.get_selection())
    assert out.startswith("Texte sélectionné dans « Fichiers » (CosmicFiles), fenêtre non lisible")
    typed = []
    monkeypatch.setattr(screen.keyboard, "available", lambda: True)
    monkeypatch.setattr(screen.keyboard, "type_text", typed.append)
    out = asyncio.run(screen.replace_selection("rapport final.pdf"))
    assert typed == ["rapport final.pdf"] and "résultat non vérifié" in out
    primary[0] = "autre chose"  # selected something else meanwhile: nothing typed
    with pytest.raises(ToolError, match="la sélection a changé"):
        asyncio.run(screen.replace_selection("x"))
    assert typed == ["rapport final.pdf"]


def test_selection_never_read_in_a_password_manager(screen, monkeypatch):
    windows = [wayland.Window("w4", "Coffre — KeePassXC", "org.keepassxc.KeePassXC", {wayland.ACTIVATED})]
    monkeypatch.setattr(screen, "_compositor_windows", lambda: windows)
    monkeypatch.setattr(screen, "_primary", lambda: "secret")
    with pytest.raises(ToolError, match="programme exclu par la configuration"):
        asyncio.run(screen.get_selection())


def test_long_selection_is_cut(screen):
    paragraph = _writer_paragraph(screen)
    paragraph.text = "a" * 25000
    FakeAccessibility.selections = {paragraph.ref: (0, 25000)}
    out = asyncio.run(screen.get_selection())
    assert out.endswith("[texte coupé : 25000 caractères, seuls les 20000 premiers sont donnés]")


@pytest.fixture(autouse=True)
def wayland_clipboard(monkeypatch):
    """The clipboard through wl-clipboard, faked here (Windows: test_windows_desktop.py)."""
    from orapheo.desktop import clipboard

    monkeypatch.setattr(clipboard, "WINDOWS", False)


class FakePaste:
    """wl-paste: ``offers`` by MIME type; nothing copied when empty."""

    def __init__(self, offers):
        self.offers = offers
        self.calls = []

    def __call__(self, args, **kwargs):
        self.calls.append(args)
        if not self.offers:
            return types.SimpleNamespace(returncode=1, stdout=b"", stderr=b"Nothing is copied\n")
        if "--list-types" in args:
            return types.SimpleNamespace(returncode=0, stdout="\n".join(self.offers).encode(), stderr=b"")
        mime = args[args.index("--type") + 1]
        return types.SimpleNamespace(returncode=0, stdout=self.offers[mime], stderr=b"")


@pytest.mark.parametrize(
    ("offers", "kind", "expected"),
    [
        ({}, "empty", ""),
        (
            {"text/plain;charset=utf-8": "Bonjour à tous".encode(), "text/plain": b"x"},
            "text",
            "Bonjour à tous",
        ),
        ({"STRING": "café".encode("latin-1")}, "text", "café"),
        (
            {
                "text/uri-list": b"file:///home/u/Mes%20documents/a.pdf\r\nfile:///tmp/b.txt\r\n",
                "text/plain": b"a.pdf",
            },
            "files",
            ["/home/u/Mes documents/a.pdf", "/tmp/b.txt"],
        ),
        (
            {"text/uri-list": b"https://example.org\n", "text/plain": b"https://example.org"},
            "text",
            "https://example.org",
        ),
        ({"image/png": b"\x89PNG"}, "image", ""),
        ({"x-kde-passwordManagerHint": b"secret", "text/plain": b"hunter2"}, "secret", ""),
    ],
)
def test_clipboard_contents(monkeypatch, offers, kind, expected):
    from orapheo.desktop import clipboard

    monkeypatch.setattr(clipboard.subprocess, "run", FakePaste(offers))
    content = clipboard.read()
    assert content.kind == kind
    if kind == "files":
        assert content.files == expected
    elif kind == "text":
        assert content.text == expected


def test_clipboard_tool(screen, monkeypatch):
    from orapheo.desktop import clipboard

    paste = FakePaste({"text/plain;charset=utf-8": b"Rendez-vous mardi"})
    monkeypatch.setattr(clipboard.subprocess, "run", paste)
    assert screen.get_clipboard() == "Texte du presse-papiers :\nRendez-vous mardi"
    paste.offers = {"x-kde-passwordManagerHint": b"secret", "text/plain;charset=utf-8": b"hunter2"}
    with pytest.raises(ToolError, match="mot de passe"):
        screen.get_clipboard()
    assert ["wl-paste", "--no-newline", "--type", "text/plain;charset=utf-8"] not in paste.calls[2:]
    paste.offers = {}
    assert screen.get_clipboard() == "Le presse-papiers est vide."

    def missing(*args, **kwargs):
        raise FileNotFoundError("wl-paste")

    monkeypatch.setattr(clipboard.subprocess, "run", missing)
    with pytest.raises(ToolError, match="wl-clipboard n'est pas installé"):
        screen.get_clipboard()


def test_copy_to_clipboard(screen, monkeypatch):
    from orapheo.desktop import clipboard

    runs = []
    monkeypatch.setattr(
        clipboard.subprocess,
        "run",
        lambda args, **kw: runs.append((args, kw["input"])) or types.SimpleNamespace(returncode=0),
    )
    assert screen.copy_to_clipboard("Hello") == "Texte copié dans le presse-papiers (5 caractères)."
    assert runs == [(["wl-copy", "--type", "text/plain;charset=utf-8"], b"Hello")]


def test_clipboard_is_confirmed_by_default():
    from orapheo.agent.journal import action_request
    from orapheo.agent.permissions import Policy
    from orapheo.config import PermissionsConfig

    policy = Policy(PermissionsConfig())
    model = "nvidia/nemotron-3.5-lightning:free"
    assert policy.level(model, "get_clipboard", "desktop", risky=False) == "confirm"
    assert policy.level(model, "get_selection", "desktop", risky=False) == "allow"
    assert (
        action_request({"tool": "replace_selection", "arguments": {"text": "x"}})
        == "remplacement de la sélection"
    )


def browser(screen, monkeypatch, title="Accueil - toutatice.fr — Mozilla Firefox"):
    """Firefox in front, showing a page with a link; its stop button while it loads."""
    link = node("link", "Pronote")
    reload = node("push button", "Actualiser")
    page = node("document web", "Accueil - toutatice.fr", children=[link], actions=())
    page.in_document = link.in_document = True
    for n in (link, reload):
        n.interfaces = ["org.a11y.atspi.Action"]
    root = window(reload, page, name=title)
    FakeAccessibility.trees[root.ref] = root
    FakeAccessibility.published.append(AppWindow("Firefox", title, root.ref, True))
    windows = [wayland.Window("ff", title, "org.mozilla.firefox", {wayland.ACTIVATED})]
    monkeypatch.setattr(screen, "_compositor_windows", lambda: windows)
    monkeypatch.setattr(screen, "LOAD_POLL_S", 0)
    return types.SimpleNamespace(root=root, link=link, reload=reload, page=page, windows=windows)


def test_a_click_waits_for_the_page_to_load(screen, monkeypatch):
    """Seen live (Pronote): the result of a click was the page still loading (« Arrêter », an
    empty document), the model had to read it again."""
    b = browser(screen, monkeypatch)
    asyncio.run(screen.read_window())
    loading = [3]  # readings while it loads

    def click():
        b.reload.name = "Arrêter"
        b.page.children = []
        b.root.name = "Mozilla Firefox"

    real_tree = FakeAccessibility.tree

    async def tree(self, ref):
        if b.reload.name == "Arrêter":
            loading[0] -= 1
            if loading[0] == 0:  # loaded
                b.reload.name = "Actualiser"
                timetable = node("link", "Emploi du temps")
                timetable.in_document = True
                timetable.interfaces = ["org.a11y.atspi.Action"]
                b.page.children = [timetable]
                b.page.name = b.root.name = "Page d'accueil - Espace Professeurs - PRONOTE"
                b.windows[0].title = b.root.name
                FakeAccessibility.published[-1] = AppWindow("Firefox", b.root.name, b.root.ref, True)
        return await real_tree(self, ref)

    monkeypatch.setattr(FakeAccessibility, "tree", tree)
    FakeAccessibility.on_action[b.link.ref] = click
    out = asyncio.run(screen.act(screen.last_read.numbers.by_ref[b.link.ref], "Pronote"))
    assert "Arrêter" not in out and "Emploi du temps" in out and "charge encore" not in out
    assert "Page d'accueil - Espace Professeurs - PRONOTE" in out
    # loaded, but nothing to use yet (Pronote's « Connexion » page, built by its scripts): waited for
    asyncio.run(screen.read_window())
    building = [3]

    def opens_pronote():
        b.page.children = []
        b.root.name = "Connexion - Espace Professeurs - PRONOTE"

    async def tree_building(self, ref):
        if not b.page.children:
            building[0] -= 1
            if building[0] == 0:
                home = node("menu item", "Mon emploi du temps")
                home.in_document = True
                b.page.children = [home]
        return await real_tree(self, ref)

    monkeypatch.setattr(FakeAccessibility, "tree", tree_building)
    timetable_ref = next(n.ref for n in _walk(b.page) if n.name == "Emploi du temps")
    FakeAccessibility.on_action[timetable_ref] = opens_pronote
    out = asyncio.run(screen.act(screen.last_read.numbers.by_ref[timetable_ref], "Emploi du temps"))
    assert "Mon emploi du temps" in out and "se construit" not in out
    monkeypatch.setattr(FakeAccessibility, "tree", tree)
    # still loading after the longest wait: said
    monkeypatch.setattr(screen, "LOAD_WAIT_S", 0)
    loading[0] = 100
    FakeAccessibility.on_action[b.reload.ref] = click
    asyncio.run(screen.read_window())
    out = asyncio.run(screen.act(screen.last_read.numbers.by_ref[b.reload.ref], "Actualiser"))
    assert "La page charge encore ou se construit" in out


def test_a_window_found_again_by_an_older_title(screen, monkeypatch):
    """The model asks for the browser by the title it read (« toutatice ») once the page, hence
    the title, changed."""
    b = browser(screen, monkeypatch)
    asyncio.run(screen.read_window("toutatice"))
    b.root.name = b.windows[0].title = "Page d'accueil - Espace Professeurs - PRONOTE"
    FakeAccessibility.published[-1] = AppWindow("Firefox", b.root.name, b.root.ref, True)
    out = asyncio.run(screen.read_window("toutatice"))
    assert out.startswith(
        "Fenêtre « Page d'accueil - Espace Professeurs - PRONOTE » (Firefox) (titre changé depuis "
        "« Accueil - toutatice.fr — Mozilla Firefox ») (au premier plan) :"
    )
    with pytest.raises(ToolError, match="aucune fenêtre ne correspond"):
        asyncio.run(screen.read_window("gitlab"))


def test_pages_read_only_for_their_buttons(screen, monkeypatch):
    """Pronote shows pupils' data: only its buttons, links and fields are read, never its text."""
    b = browser(screen, monkeypatch, title="Page d'accueil - Espace Professeurs - PRONOTE")
    para = node("paragraph", text="Absence de Martin Dupont", actions=())
    cell = node("table cell", "12,5", actions=())
    grade = node("entry", "Note", text="14", states=1 << EDITABLE | 1 << ENABLED, actions=())
    heading = node("heading", "Classe de 2nde 4", actions=())
    for n in (para, cell, grade, heading):
        n.in_document = True
    b.page.children += [heading, para, node("table", "Notes", children=[cell], actions=()), grade]
    out = asyncio.run(screen.read_window())
    assert "link « Pronote »" in out and "entry « Note »" in out and "push button « Actualiser »" in out
    for secret in ("Martin", "12,5", "14", "2nde"):
        assert secret not in out
    assert "sans ses textes" in out
    from orapheo.desktop.page import page_text  # opened by open_url: the same

    text = page_text(b.page, 5000, controls_only=True)
    assert "Pronote" in text and "Martin" not in text and "2nde" not in text
    monkeypatch.setenv("ORAPHEO_DESKTOP", json.dumps({"buttons_only": []}))
    out = asyncio.run(screen.read_window())
    assert "Martin Dupont" in out and "2nde 4" in out


def test_a_number_guessed_before_any_reading(screen, monkeypatch):
    """Seen live three times: « act 1 Je me connecte » right after open_url, nothing read yet. The
    only element of that name in the window in front is the one meant; two of them: asked to read."""
    b = browser(screen, monkeypatch)
    out = asyncio.run(screen.act(1, "Pronote"))
    assert out.startswith("(n° 1 inexact : élément trouvé par son nom, n° ")
    assert "Cliqué sur link « Pronote »" in out and screen.last_read.title.startswith("Accueil - toutatice")
    monkeypatch.setattr(screen, "last_read", None)
    twin = node("link", "Pronote")
    twin.in_document = True
    b.page.children.append(twin)
    with pytest.raises(ToolError, match="aucune fenêtre lue"):
        asyncio.run(screen.act(1, "Pronote"))


def test_element_named_with_the_user_s_name_matched_as_the_model_saw_it(screen):
    import getpass

    user = getpass.getuser()
    if len(user) < 3:
        pytest.skip("user name too short to be masked")
    suggestion = node("list item", f"olivier {user} olivier.{user}@gmail.com")
    # the reading said « utilisateur » for the user's name: the model gives that back
    assert screen._matches_label("olivier utilisateur olivier.utilisateur@gmail.com", suggestion)
