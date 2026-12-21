"""Blender driven by Blender Lab's tool server (blender.py, the catalog's card, PLAN 3.39)."""

from __future__ import annotations

import asyncio
import json
import re
import socket
import sys
import threading
from pathlib import Path

import pytest
from mcp.server.mcpserver import MCPServer
from test_agent import TEST_SERVER, ScriptedLlm, reply

from orapheo import blender, catalog
from orapheo.agent.agent import Agent
from orapheo.agent.llm import ToolCall
from orapheo.agent.permissions import Policy
from orapheo.agent.tools import ServerSpec, ToolHub
from orapheo.catalog import BLENDER, catalog_specs
from orapheo.config import Config, PermissionsConfig
from orapheo.desktop import applications
from orapheo.desktop.applications import App
from orapheo.mcp_servers import apps

FLATPAK = App("org.blender.Blender.desktop", Path("/x/org.blender.Blender.desktop"), "Blender")
PACKAGE = App("blender.desktop", Path("/usr/share/applications/blender.desktop"), "Blender")
OTHER = App("org.gnome.Loupe.desktop", Path("/x/org.gnome.Loupe.desktop"), "Visionneur d'images")
FREE = Policy(PermissionsConfig(models={"m": {"risky": "allow"}}))
MANIFEST = 'schema_version = "1.0.0"\nid = "mcp"\nversion = "1.0.3"\nmaintainer = "Blender Lab"\n'


def settings(home: Path, app: App, version: str, extension: bool = False) -> Path:
    folder = blender.config_base(app, home) / version
    folder.mkdir(parents=True)
    if extension:
        manifest = folder / "extensions" / "lab_blender_org" / "mcp" / "blender_manifest.toml"
        manifest.parent.mkdir(parents=True)
        manifest.write_text(MANIFEST, encoding="utf-8")
    return folder


# --- the card -------------------------------------------------------------------------------


def test_catalog_card():
    config = Config()
    assert catalog_specs(config, [OTHER]) == []
    assert [(s.name, s.offer_only) for s in catalog_specs(config, [PACKAGE])] == [("blender", True)]
    assert catalog.is_app(BLENDER, App("Blender 5.3", Path("x.lnk"), "Blender 5.3"))  # Windows: by its name
    config.mcp.catalog = ["blender"]
    (spec,) = catalog_specs(config, [FLATPAK])
    assert (spec.command, spec.args) == ("uvx", ["--from", blender.GIT, "blender-mcp"])  # the version tried
    assert "@v1.0.3#subdirectory=mcp" in blender.GIT
    assert spec.needs_trust and spec.guard_files and spec.prepare is blender.prepare
    assert spec.after_call is blender.after_call
    assert not any(t.endswith("_for_cli") for t in spec.only_tools) and len(spec.only_tools) == 19
    assert "execute_blender_code" in spec.only_tools and "execute_blender_code" not in spec.safe_tools
    assert "get_objects_summary" in spec.safe_tools and spec.save_tools == ["save_blend_file"]
    assert [t.name for t in spec.local_tools] == ["open_blend_file", "save_blend_file"]
    assert "open_blend_file" in spec.advice and "Cannot connect to Blender" in spec.advice


def test_the_block_pasted_by_the_user_is_the_card():
    pasted = {"name": "blender", "command": "uvx", "args": ["--from", blender.GIT, "blender-mcp"]}
    assert catalog.card_of(pasted) is BLENDER
    assert catalog.card_of({**pasted, "args": ["blender-mcp"]}) is None  # PyPI's, another project
    other_version = blender.GIT.replace("v1.0.3", "v1.0.2")
    assert catalog.card_of({**pasted, "args": ["--from", other_version, "blender-mcp"]}) is None


# --- its extension in Blender ----------------------------------------------------------------


@pytest.fixture
def linux(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    return tmp_path


def test_extension_state(linux):
    home = linux
    both = [PACKAGE, FLATPAK]
    assert blender.plugin_state(home, both) == (
        False,
        "Blender n'a encore jamais été lancé : lancez-le une fois",
    )
    settings(home, PACKAGE, "4.5")
    assert "demande Blender 5.1" in blender.plugin_state(home, both)[1]
    settings(home, FLATPAK, "5.3")
    assert blender.target(both, home) is FLATPAK  # the newest started
    assert blender.plugin_state(home, both) == (False, "extension MCP pas encore installée dans Blender 5.3")
    settings(home, PACKAGE, "5.2", extension=True)
    assert blender.target(both, home) is PACKAGE  # the one holding the extension
    assert blender.plugin_state(home, both) == (True, "extension MCP 1.0.3 installée dans Blender 5.2")
    assert str(blender.config_base(FLATPAK, home)).endswith(".var/app/org.blender.Blender/config/blender")


@pytest.fixture
def blender_cli(monkeypatch):
    """Blender's command run in the background: its arguments kept, its answers given."""
    calls: list[list[str]] = []
    answers: dict[str, tuple[int, str]] = {}

    def run(command, **kwargs):
        calls.append(command)
        key = next((k for k in ("repo-list", "repo-add", "install", "--python-expr") if k in command), "")
        code, said = answers.get(key, (0, "Done"))
        return type("Done", (), {"returncode": code, "stdout": said, "stderr": ""})()

    monkeypatch.setattr(blender, "target", lambda apps=None, home=None: FLATPAK)
    monkeypatch.setattr(blender, "running", lambda: False)
    monkeypatch.setattr(apps, "exec_command", lambda app, given: ["blender", *given])
    monkeypatch.setattr(apps, "launch_env", lambda app: {})
    monkeypatch.setattr(blender.subprocess, "run", run)
    return calls, answers


def test_extension_installed_by_blender_s_own_command(blender_cli):
    calls, answers = blender_cli
    answers["repo-list"] = (0, 'blender_org:\n    url: "https://extensions.blender.org/api/v1/extensions/"\n')
    blender.install()
    assert [c[1:] for c in calls] == [
        ["--background", "-c", "extension", "repo-list"],
        ["--background", "--online-mode", "-c", "extension", "repo-add", "--name", "lab.blender.org",
         "--url", "https://lab.blender.org/", "lab_blender_org"],
        ["--background", "--online-mode", "-c", "extension", "install", "mcp", "--sync", "--enable"],
        ["--background", "--python-expr", blender.ONLINE_CODE],
    ]  # fmt: skip
    assert "use_online_access = True" in blender.ONLINE_CODE and "save_userpref" in blender.ONLINE_CODE


def test_extension_repository_not_added_twice_nor_reinstalled(blender_cli):
    calls, answers = blender_cli
    answers["repo-list"] = (0, 'lab_blender_org:\n    url: "https://lab.blender.org/"\n')
    answers["install"] = (1, "Error: No installable packages marked")  # already there
    blender.install()
    steps = [next(a for a in c if a in ("repo-list", "repo-add", "install", "--python-expr")) for c in calls]
    assert steps == ["repo-list", "install", "--python-expr"]
    answers["install"] = (1, 'Package "mcp" not found in remote repositories!')
    with pytest.raises(RuntimeError, match="not found"):
        blender.install()


def test_extension_not_installed_while_blender_is_open(blender_cli, monkeypatch):
    calls, _ = blender_cli
    monkeypatch.setattr(blender, "running", lambda: True)
    with pytest.raises(RuntimeError, match="refermez Blender"):
        blender.install()
    assert calls == []


# --- Blender started when a tool needs it ----------------------------------------------------


@pytest.fixture
def blender_here(monkeypatch):
    """Linux, the extension installed, Blender installed; nothing listening until launched."""
    state = {"listening": False, "running": False, "launched": [], "listens_after_launch": True}

    def launch(app, given):
        state["launched"].append((app.id, given))
        state["listening"] = state["listens_after_launch"]
        state["running"] = True

    monkeypatch.setattr(blender.sys, "platform", "linux")
    monkeypatch.setattr(blender, "listening", lambda: state["listening"])
    monkeypatch.setattr(blender, "running", lambda: state["running"])
    monkeypatch.setattr(blender, "POLL_S", 0.01)
    monkeypatch.setattr(blender, "START_WAIT_S", 0.05)
    monkeypatch.setattr(blender, "RELAY_WAIT_S", 0.05)
    monkeypatch.setattr(blender, "target", lambda apps=None, home=None: FLATPAK)
    monkeypatch.setattr(blender, "plugin_state", lambda home=None, apps=None: (True, "installée"))
    monkeypatch.setattr(applications, "installed_apps", lambda: [FLATPAK])
    monkeypatch.setattr(apps, "launch_args", launch)
    return state


def test_nothing_done_when_its_extension_listens(blender_here):
    blender_here["listening"] = True
    assert blender.prepare("execute_blender_code") == "" and blender_here["launched"] == []


def test_its_documentation_needs_no_blender(blender_here):
    assert blender.prepare("search_api_docs") == "" and blender_here["launched"] == []


def test_code_to_run_opens_blender(blender_here):
    assert blender.prepare("execute_blender_code") == ""
    assert blender_here["launched"] == [("org.blender.Blender.desktop", [])]


def test_nothing_to_read_without_blender(blender_here):
    assert blender.prepare("get_objects_summary") == blender.NOT_OPEN
    assert "open_blend_file" in blender.NOT_OPEN and blender_here["launched"] == []


def test_blender_open_without_its_extension_listening(blender_here):
    blender_here["running"] = True
    assert blender.prepare("get_objects_summary") == blender.NO_RELAY
    assert "Allow Online Access" in blender.NO_RELAY and blender_here["launched"] == []


def test_started_but_never_listening(blender_here):
    blender_here["listens_after_launch"] = False
    assert blender.prepare("execute_blender_code") == blender.NO_RELAY


def test_no_extension_no_start(blender_here, monkeypatch):
    monkeypatch.setattr(blender, "plugin_state", lambda home=None, apps=None: (False, "pas installée"))
    assert blender.prepare("execute_blender_code") == blender.NO_EXTENSION
    assert blender_here["launched"] == []


# --- the assistant's own tools, through the extension's relay ---------------------------------


class FakeRelay:
    """Blender's extension: the code it receives kept, what it changes played."""

    def __init__(self, path: str = "", dirty: bool = False) -> None:
        self.path, self.dirty, self.codes = path, dirty, []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                buf = b""
                while b"\0" not in buf:
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    buf += chunk
                if not buf:
                    continue
                code = json.loads(buf.partition(b"\0")[0])["code"]
                self.codes.append(code)
                conn.sendall((json.dumps({"status": "ok", "result": self.play(code)}) + "\0").encode())

    def play(self, code: str) -> dict:
        found = re.search(r"filepath='([^']*)'", code)
        if "open_mainfile" in code:
            self.path, self.dirty = found[1], False
            return {"path": self.path, "objects": 3}
        if "save_as_mainfile" in code or "save_mainfile" in code:
            self.path = found[1] if found else self.path
            self.dirty = False
            return {"path": self.path}
        if "undo_push" in code:
            self.dirty = True
            return {}
        return {"path": self.path, "dirty": self.dirty}


@pytest.fixture
def relay(monkeypatch, tmp_path):
    made = FakeRelay()
    monkeypatch.setattr(blender, "PORT", made.port)
    monkeypatch.setenv("HOME", str(tmp_path))
    yield made
    made.sock.close()


def run(tool, **arguments):
    async def call():
        try:
            return await tool(arguments)
        except LookupError as exc:
            return f"refusé : {exc}"

    return asyncio.run(call())


def test_a_blend_file_opened_in_the_open_blender(relay, tmp_path):
    scene = tmp_path / "scene.blend"
    scene.write_bytes(b"BLENDER")
    assert (
        run(blender.open_blend_file, path="~/scene.blend")
        == "Ouvert dans Blender : ~/scene.blend (3 objets)."
    )
    assert relay.path == str(scene)
    assert run(blender.open_blend_file, path=str(scene)) == "~/scene.blend est déjà ouvert dans Blender."


def test_never_opened_over_unsaved_changes(relay, tmp_path):
    (tmp_path / "scene.blend").write_bytes(b"BLENDER")
    relay.path, relay.dirty = str(tmp_path / "work.blend"), True
    said = run(blender.open_blend_file, path="~/scene.blend")
    assert said.startswith("refusé") and "~/work.blend" in said and "discard_changes" in said
    assert relay.path == str(tmp_path / "work.blend")
    run(blender.open_blend_file, path="~/scene.blend", discard_changes=True)  # the user said so
    assert relay.path == str(tmp_path / "scene.blend")


def test_what_is_not_a_blend_file(relay, tmp_path):
    assert "bpy.ops.import_scene.gltf" in run(blender.open_blend_file, path="~/robot.glb")
    assert "introuvable" in run(blender.open_blend_file, path="~/absent.blend")
    assert relay.codes == []


def test_a_blend_file_opens_blender_when_closed(blender_here, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "scene.blend").write_bytes(b"BLENDER")
    assert run(blender.open_blend_file, path="~/scene.blend") == "Blender ouvert avec ~/scene.blend."
    assert blender_here["launched"] == [("org.blender.Blender.desktop", [str(tmp_path / "scene.blend")])]


def test_saved_where_it_is_or_under_a_new_name(relay, tmp_path):
    said = run(blender.save_blend_file)
    assert said.startswith("refusé") and "pas encore de nom" in said and relay.codes[-1] == blender.STATE_CODE
    assert run(blender.save_blend_file, path="~/neuve") == "Enregistré : ~/neuve.blend."
    assert relay.path == str(tmp_path / "neuve.blend")
    (tmp_path / "neuve.blend").write_bytes(b"BLENDER")
    assert run(blender.save_blend_file) == "Enregistré : ~/neuve.blend."  # where it is
    (tmp_path / "autre.blend").write_bytes(b"BLENDER")
    said = run(blender.save_blend_file, path="~/autre.blend")
    assert "existe déjà" in said and relay.path == str(tmp_path / "neuve.blend")  # never over another
    assert "create_folder" in run(blender.save_blend_file, path="~/absent/x.blend")


def test_code_run_leaves_an_undo_step(relay):
    blender.after_call("get_objects_summary")
    assert relay.codes == []
    blender.after_call("execute_blender_code")
    assert relay.codes == [blender.UNDO_CODE] and relay.dirty  # Ctrl+Z undoes it, unsaved is known
    relay.sock.close()
    blender.after_call("execute_blender_code")  # Blender gone: nothing said


EMPTY = MCPServer("blender")  # its own tools left out: only the assistant's


def test_saved_only_when_the_request_says_so(relay, tmp_path):
    relay.path = str(tmp_path / "scene.blend")

    def save(request):
        async def main():
            spec = ServerSpec(
                "blender",
                "",
                instance=EMPTY,
                save_tools=[blender.SAVE_TOOL],
                local_tools=blender.local_tools(),
            )
            async with ToolHub([spec]) as hub:
                agent = Agent(
                    ScriptedLlm(reply("", ToolCall("s", blender.SAVE_TOOL, {})), reply("Fait.")),
                    hub,
                    policy=FREE,
                )
                return await agent.run(request, prompt="système")

        return asyncio.run(main())

    result = save("rends le cube rouge")
    assert "non appelé" in result.actions[0].result and not any("save_mainfile" in c for c in relay.codes)
    save("rends le cube rouge et enregistre")
    assert any("save_mainfile" in c for c in relay.codes)


def test_the_hub_tells_the_card_after_a_call():
    told = []
    spec = ServerSpec("calc", TEST_SERVER.command, TEST_SERVER.args, after_call=told.append)

    async def main():
        async with ToolHub([spec]) as hub:
            await hub.call("add", {"a": 2, "b": 3})
            await hub.call("refuse", {"reason": "non"})

    asyncio.run(main())
    assert told == ["add"]  # not after a call that failed
