"""The assistant's own extension for VSCodium / VS Code (vscode_ext.py, catalog.py): installed by
the editor's command line, its token written for it, its « apply the edit shown » always asked.

The extension itself is checked in a real editor by scripts/check_vscode.py."""

import asyncio
import json
import os
import stat
import sys
from pathlib import Path

import pytest
from mcp.server.mcpserver import MCPServer
from test_agent import ScriptedLlm, reply

from aivoicecontrol import catalog, vscode_ext
from aivoicecontrol.agent.agent import Agent
from aivoicecontrol.agent.journal import action_request
from aivoicecontrol.agent.llm import ToolCall
from aivoicecontrol.agent.permissions import Policy
from aivoicecontrol.agent.tools import ServerSpec, ToolHub
from aivoicecontrol.catalog import VSCODE, catalog_specs
from aivoicecontrol.config import Config, PermissionsConfig
from aivoicecontrol.desktop.applications import App

ROOT = Path(__file__).resolve().parent.parent
CODIUM_APP = App("codium.desktop", Path("/usr/share/applications/codium.desktop"), "VSCodium")


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    return tmp_path


def fake_codium(home: Path) -> Path:
    """A ``codium`` installing the .vsix as the editor does: listed in extensions.json."""
    folder = home / ".vscode-oss" / "extensions"
    script = home / "bin" / "codium"
    script.parent.mkdir(parents=True)
    script.write_text(
        f"""#!{sys.executable}
import json, pathlib, sys
folder = pathlib.Path({str(folder)!r})
(pathlib.Path({str(home)!r}) / "calls").open("a").write(" ".join(sys.argv[1:]) + "\\n")
if "--install-extension" in sys.argv:
    folder.mkdir(parents=True, exist_ok=True)
    entry = {{"identifier": {{"id": "aivoicecontrol.aivoicecontrol-vscode"}},
             "version": {vscode_ext.VERSION!r},
             "relativeLocation": "aivoicecontrol.aivoicecontrol-vscode-{vscode_ext.VERSION}"}}
    (folder / "extensions.json").write_text(json.dumps([entry]))
"""
    )
    script.chmod(0o755)
    return script


def test_versions_agree_and_the_vsix_is_shipped():
    package = json.loads((ROOT / "extensions" / "vscode" / "package.json").read_text())
    assert package["version"] == vscode_ext.VERSION and package["license"] == "MIT"
    assert vscode_ext.VSIX.is_file(), "scripts/check_vscode.py --package"
    known = json.loads(vscode_ext.KNOWN_TOOLS.read_text())
    assert known["version"] == vscode_ext.VERSION
    assert set(known["tools"]) == set(catalog.VSCODE_TOOLS)
    assert known["tools"]["editor_apply_edit"]["annotations"]["destructive"] is True


@pytest.mark.skipif(sys.platform == "win32", reason="a fake codium script")
def test_installed_by_the_editor_with_a_token(home, monkeypatch):
    script = fake_codium(home)
    monkeypatch.setattr(vscode_ext, "editor_command", lambda: [str(script)])
    assert vscode_ext.plugin_state() == (
        False,
        "extension de l'assistant pas encore installée dans l'éditeur",
    )
    assert catalog.can_install(VSCODE)
    done = catalog.install_plugin(VSCODE)
    assert done == f"jeton d'accès écrit, extension {vscode_ext.VERSION} installée"
    assert f"--install-extension {vscode_ext.VSIX} --force" in (home / "calls").read_text()
    token = vscode_ext.token_path()
    assert token == home / "config" / "aivoicecontrol" / "vscode-token"
    assert len(vscode_ext.token()) >= 40 and stat.S_IMODE(os.stat(token).st_mode) == 0o600
    assert vscode_ext.plugin_state()[0]
    assert vscode_ext.install() == "déjà en place"  # the editor not asked again
    assert (home / "calls").read_text().count("--install-extension") == 1


def test_installed_version_read_in_the_editors_list(home):
    folder = home / ".vscode-oss" / "extensions"
    folder.mkdir(parents=True)
    entry = {
        "identifier": {"id": "aivoicecontrol.aivoicecontrol-vscode"},
        "version": "0.0.9",
        "relativeLocation": "a-0.0.9",
    }
    (folder / "extensions.json").write_text(json.dumps([entry]))
    assert vscode_ext.installed_version(["/usr/bin/codium"]) == "0.0.9"
    (folder / ".obsolete").write_text(json.dumps({"a-0.0.9": True}))  # removed in the editor
    assert vscode_ext.installed_version(["/usr/bin/codium"]) is None
    assert vscode_ext.extensions_folder(["/usr/bin/code"]) == home / ".vscode" / "extensions"


def test_catalog_card(home, monkeypatch):
    monkeypatch.setattr(vscode_ext, "token", lambda: "secret-token")
    config = Config()
    offer = catalog_specs(config, [CODIUM_APP])
    assert [(s.name, s.offer_only) for s in offer] == [("vscode", True)]
    config.mcp.catalog = ["vscode"]
    (spec,) = catalog_specs(config, [CODIUM_APP])
    assert spec.url == "http://127.0.0.1:8767/mcp" and spec.headers == {
        "Authorization": "Bearer secret-token"
    }
    assert spec.confirm_tools == ["editor_apply_edit"] and spec.save_tools == ["editor_save"]
    assert "editor_apply_edit" not in spec.safe_tools and "editor_propose_edit" in spec.safe_tools
    assert spec.known_tools == vscode_ext.KNOWN_TOOLS and spec.starting is vscode_ext.running
    assert "8767" in catalog.shown(VSCODE.warning) and vscode_ext.VERSION in catalog.shown(VSCODE.origin)


def test_confirmation_words():
    action = {"tool": "editor_apply_edit", "arguments": {"proposal": 3}}
    assert action_request(action) == "appliquer dans l'éditeur la modification proposée n° 3"


editor = MCPServer("vscode")
applied: list[int] = []


@editor.tool()
def editor_apply_edit(proposal: int) -> str:
    """Appliquer."""
    applied.append(proposal)
    return "Appliquée."


def test_applying_the_edit_shown_is_always_asked():
    """Even for a model whose risky actions are allowed, never for the session."""
    asked = []

    async def confirm(action, tool):
        asked.append(action)
        return "session"

    async def main():
        spec = ServerSpec("vscode", "", instance=editor, confirm_tools=["editor_apply_edit"])
        async with ToolHub([spec]) as hub:
            calls = [reply("", ToolCall(f"a{i}", "editor_apply_edit", {"proposal": i})) for i in (1, 2)]
            agent = Agent(
                ScriptedLlm(*calls, reply("Fait.")),
                hub,
                policy=Policy(PermissionsConfig(models={"m": {"risky": "allow"}})),
                confirm=confirm,
            )
            return await agent.run("applique les deux propositions", prompt="système")

    applied.clear()
    asyncio.run(main())
    assert applied == [1, 2] and len(asked) == 2  # « pour la session » holds for one only
    assert "toujours demandée" in asked[0].why and not asked[0].for_session


def test_a_session_the_editor_no_longer_knows_is_joined_again():
    """The window reloaded (or another one in front): the call is made again on a new session."""
    from mcp.shared.exceptions import MCPError

    from aivoicecontrol.agent.remote import nothing_sent

    assert nothing_sent(MCPError(-32001, "Session not found"))
    assert nothing_sent(MCPError(-32600, "Session terminated"))
    assert nothing_sent(RuntimeError("unknown session"))
    assert not nothing_sent(MCPError(-32603, "Erreur de l'éditeur : boom"))


def test_confirmation_words_for_some_changes_only():
    one = {"tool": "editor_apply_edit", "arguments": {"proposal": 3, "changes": [2]}}
    assert action_request(one) == "appliquer dans l'éditeur la modification 2 de la proposition n° 3"
    two = {"tool": "editor_apply_edit", "arguments": {"proposal": 3, "changes": [1, 3]}}
    assert action_request(two) == "appliquer dans l'éditeur les modifications 1, 3 de la proposition n° 3"
