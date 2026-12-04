"""The desktop seen by the assistant: windows (fake compositor), their content (accessibility
trees built by hand), recommended applications and the desktop tools."""

import asyncio
import json
import socket
import struct
import threading
from typing import ClassVar

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from aivoicecontrol.desktop import wayland
from aivoicecontrol.desktop.atspi import (
    CHECKED,
    EDITABLE,
    ENABLED,
    FOCUSED,
    SELECTED,
    SHOWING,
    VISIBLE,
    AppWindow,
    Node,
)
from aivoicecontrol.desktop.recommended import ROLES_BY_KEY, SYSTEM, chosen_app
from aivoicecontrol.desktop.tree import render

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
        objects, buffer = {1: "wl_display"}, b""
        handles = {}  # cosmic handle -> window index
        lock = threading.Lock()

        def send(oid, opcode, payload=b""):
            with lock:
                conn.sendall(struct.pack("=II", oid, (8 + len(payload)) << 16 | opcode) + payload)

        while True:
            data = conn.recv(4096)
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
                    if interface == "ext_foreign_toplevel_list_v1":
                        for i, (ident, title, app_id, _states) in enumerate(self.windows):
                            handle = 0xFF000000 + i
                            send(new_id, 0, struct.pack("=I", handle))
                            send(handle, 2, _string(title))
                            send(handle, 3, _string(app_id))
                            send(handle, 4, _string(ident))
                            send(handle, 1)
                elif iface == "zcosmic_toplevel_info_v1" and opcode == 1:  # get_cosmic_toplevel
                    cosmic, handle = struct.unpack("=II", payload)
                    index = handle - 0xFF000000
                    handles[cosmic] = index
                    states = self.windows[index][3]

                    array = struct.pack(f"={len(states)}I", *states)
                    send_later = [(cosmic, 8, struct.pack("=I", len(array)) + array)]
                    if index == len(self.windows) - 1:
                        send_later.append((oid, 2, b""))  # done, after the last window
                    threading.Timer(0.05, lambda jobs=send_later: [send(*j) for j in jobs]).start()
                elif iface == "zcosmic_toplevel_manager_v1":
                    cosmic = struct.unpack_from("=I", payload)[0]
                    self.requests.append((opcode, self.windows[handles[cosmic]][0]))

    def close(self):
        self.server.close()


@pytest.fixture
def compositor(tmp_path, monkeypatch):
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


def test_long_windows_are_cut_with_a_hint():
    tree = window(*[node("push button", f"Bouton numéro {i}") for i in range(200)])
    out = render(tree, max_chars=500)
    assert len(out.text) < 700 and out.shown < 200
    assert out.text.endswith("élément(s) de plus, non affichés : chercher une partie avec « query ».")
    assert max(out.refs) == out.shown  # no number refers to a line not shown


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


def test_generic_requests_use_the_chosen_applications(tmp_path, monkeypatch):
    from aivoicecontrol.desktop import applications
    from aivoicecontrol.mcp_servers import apps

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
    from aivoicecontrol.mcp_servers import apps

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


@pytest.fixture
def screen(monkeypatch):
    from aivoicecontrol.mcp_servers import desktop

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
    monkeypatch.setattr(desktop, "Accessibility", FakeAccessibility)
    monkeypatch.setattr(desktop, "_compositor_windows", lambda: windows)
    monkeypatch.delenv("AIVC_DESKTOP", raising=False)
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
    assert screen.last_read["refs"][2] == FakeAccessibility.link.ref
    assert "Rien ne contient" in asyncio.run(screen.read_window("firefox", "banque"))
    with pytest.raises(ToolError, match=r"ne publie pas son contenu.*Firefox, LibreOffice Writer"):
        asyncio.run(screen.read_window("fichiers"))
    with pytest.raises(ToolError, match="interdite par la configuration"):
        asyncio.run(screen.read_window("keepassxc"))
    with pytest.raises(ToolError, match="aucune fenêtre ne correspond"):
        asyncio.run(screen.read_window("photoshop"))


def test_window_reading_switched_off(screen, monkeypatch):
    monkeypatch.setenv("AIVC_DESKTOP", json.dumps({"read_windows": False}))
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

    from aivoicecontrol.userdirs import mask_private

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
    from aivoicecontrol.mcp_servers._common import desktop_settings, launch_env

    monkeypatch.setenv("AIVC_DESKTOP", json.dumps({"read_windows": False, "apps": {"browser": SYSTEM},
                                                   "unknown": 1}))  # fmt: skip
    settings = desktop_settings()
    assert not settings.read_windows and settings.apps == {"browser": SYSTEM}
    assert "ACCESSIBILITY_ENABLED" not in launch_env()
    monkeypatch.setenv("AIVC_DESKTOP", "{}")
    assert launch_env()["ACCESSIBILITY_ENABLED"] == "1"  # Chromium and Electron publish their tree


def test_reading_a_window_is_confirmed_by_default():
    from aivoicecontrol.agent.permissions import Policy
    from aivoicecontrol.config import PermissionsConfig

    policy = Policy(PermissionsConfig())
    model = "nvidia/nemotron-3.5-lightning:free"
    assert policy.level(model, "read_window", "desktop", risky=False) == "confirm"
    assert policy.level(model, "list_windows", "desktop", risky=False) == "allow"
    assert policy.level("unknown/model", "read_window", "desktop", risky=False) == "confirm"
    custom = PermissionsConfig(models={model: {"categories": {"desktop": "allow"}}})
    assert Policy(custom).level(model, "read_window", "desktop", risky=False) == "allow"
