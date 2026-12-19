"""The assistant's own extension for VSCodium / VS Code (vscode_ext.py, catalog.py): installed by
the editor's command line, its token written for it, its « apply the edit shown » called only on
the user's word, in a request after the proposal (no confirmation asked).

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

from orapheo import catalog, vscode_ext
from orapheo.agent.agent import Agent
from orapheo.agent.journal import action_request
from orapheo.agent.llm import ToolCall
from orapheo.agent.permissions import Policy
from orapheo.agent.tools import ServerSpec, ToolHub
from orapheo.catalog import VSCODE, catalog_specs
from orapheo.config import Config, PermissionsConfig
from orapheo.desktop.applications import App

ROOT = Path(__file__).resolve().parent.parent
CODIUM_APP = App("codium.desktop", Path("/usr/share/applications/codium.desktop"), "VSCodium")


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    return tmp_path


def fake_editor(home: Path, name: str = "codium") -> Path:
    """A ``codium`` (or ``code``) installing the .vsix as the editor does: listed in its
    extensions.json."""
    folder = home / (".vscode-oss" if name == "codium" else ".vscode") / "extensions"
    script = home / "bin" / name
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(
        f"""#!{sys.executable}
import json, pathlib, sys
folder = pathlib.Path({str(folder)!r})
(pathlib.Path({str(home)!r}) / "calls").open("a").write({name!r} + " " + " ".join(sys.argv[1:]) + "\\n")
listed = folder / "extensions.json"
entries = json.loads(listed.read_text()) if listed.exists() else []
if "--install-extension" in sys.argv:
    folder.mkdir(parents=True, exist_ok=True)
    entry = {{"identifier": {{"id": "orapheo.orapheo-vscode"}},
             "version": {vscode_ext.VERSION!r},
             "relativeLocation": "orapheo.orapheo-vscode-{vscode_ext.VERSION}"}}
    entries = [e for e in entries if e["identifier"]["id"] != entry["identifier"]["id"]] + [entry]
    listed.write_text(json.dumps(entries))
if "--uninstall-extension" in sys.argv:
    gone = sys.argv[sys.argv.index("--uninstall-extension") + 1]
    listed.write_text(json.dumps([e for e in entries if e["identifier"]["id"] != gone]))
"""
    )
    script.chmod(0o755)
    return script


def on_path(monkeypatch, home: Path) -> None:
    """Only the fake editors of ``home/bin`` found (not the ones of this computer)."""
    monkeypatch.setenv("PATH", str(home / "bin"))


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
    fake_editor(home)
    on_path(monkeypatch, home)
    assert vscode_ext.plugin_state() == (
        False,
        "extension de l'assistant pas encore installée dans VSCodium",
    )
    assert catalog.can_install(VSCODE)
    done = catalog.install_plugin(VSCODE)
    assert done == f"jeton d'accès écrit, extension {vscode_ext.VERSION} installée dans VSCodium"
    assert f"--install-extension {vscode_ext.VSIX} --force" in (home / "calls").read_text()
    token = vscode_ext.token_path()
    assert token == home / "config" / "orapheo" / "vscode-token"
    assert len(vscode_ext.token()) >= 40 and stat.S_IMODE(os.stat(token).st_mode) == 0o600
    assert vscode_ext.plugin_state()[0]
    assert vscode_ext.install() == "déjà en place"  # the editor not asked again
    assert (home / "calls").read_text().count("--install-extension") == 1


@pytest.mark.skipif(sys.platform == "win32", reason="fake editor scripts")
def test_installed_in_vscodium_and_vs_code_both(home, monkeypatch):
    """VS Code next to VSCodium (asked by the user on 19 December 2026): the extension in each,
    VS Code's told apart when it lacks it (the one chosen in « Bureau »)."""
    fake_editor(home, "codium")
    on_path(monkeypatch, home)
    vscode_ext.install()  # VSCodium alone then
    fake_editor(home, "code")  # VS Code installed afterwards
    assert [e.name for e in vscode_ext.editors()] == ["VSCodium", "VS Code"]
    assert vscode_ext.plugin_state() == (
        False,
        "extension de l'assistant pas encore installée dans VS Code",
    )
    assert vscode_ext.plugin_state("VSCodium")[0]
    assert not vscode_ext.plugin_state("Visual Studio Code")[0]
    vs_code = App(
        "com.microsoft.VSCode.desktop", Path("/x/com.microsoft.VSCode.desktop"), "Visual Studio Code"
    )
    assert catalog.is_app(VSCODE, vs_code)
    assert not catalog.plugin_state(VSCODE, app=vs_code)[0]
    assert vscode_ext.install() == f"extension {vscode_ext.VERSION} installée dans VS Code"
    assert vscode_ext.plugin_state() == (
        True,
        f"extension de l'assistant {vscode_ext.VERSION} installée dans VSCodium et VS Code",
    )
    assert catalog.plugin_state(VSCODE, app=vs_code)[0]
    calls = (home / "calls").read_text().splitlines()
    assert [c.split()[0] for c in calls if "--install-extension" in c] == ["codium", "code"]


@pytest.mark.skipif(sys.platform == "win32", reason="fake editor scripts")
def test_one_editor_refusing_does_not_stop_the_other(home, monkeypatch):
    fake_editor(home, "codium").write_text("#!/bin/sh\necho 'no room' >&2\nexit 1\n")
    fake_editor(home, "code")
    on_path(monkeypatch, home)
    with pytest.raises(
        RuntimeError, match=r"VSCodium : installation refusée.*no room.*installée dans VS Code"
    ):
        vscode_ext.install()
    assert vscode_ext.plugin_state("Visual Studio Code")[0]
    assert not vscode_ext.plugin_state("VSCodium")[0]


@pytest.mark.skipif(sys.platform == "win32", reason="a fake codium script")
def test_the_extension_of_the_old_name_replaced(home, monkeypatch):
    """AIVoiceControl's extension (its name until 19 December 2026) is an old version: the
    new one installed, the old one removed (both would want the same port)."""
    fake_editor(home)
    on_path(monkeypatch, home)
    folder = home / ".vscode-oss" / "extensions"
    folder.mkdir(parents=True)
    old = {
        "identifier": {"id": vscode_ext.OLD_EXTENSION_ID},
        "version": "0.1.3",
        "relativeLocation": "aivoicecontrol.aivoicecontrol-vscode-0.1.3",
    }
    (folder / "extensions.json").write_text(json.dumps([old]))
    assert vscode_ext.installed_version() == "0.1.3"
    assert not vscode_ext.plugin_state()[0]
    done = vscode_ext.install()
    assert done.endswith(
        f"extension {vscode_ext.VERSION} installée dans VSCodium, ancienne extension retirée de VSCodium"
    )
    assert f"--uninstall-extension {vscode_ext.OLD_EXTENSION_ID}" in (home / "calls").read_text()
    listed = json.loads((folder / "extensions.json").read_text())
    assert [e["identifier"]["id"] for e in listed] == [vscode_ext.EXTENSION_ID]
    assert vscode_ext.plugin_state()[0]


def test_installed_version_read_in_the_editors_list(home):
    folder = home / ".vscode-oss" / "extensions"
    folder.mkdir(parents=True)
    entry = {
        "identifier": {"id": "orapheo.orapheo-vscode"},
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
    assert spec.accept_tools == ["editor_apply_edit"] and spec.save_tools == ["editor_save"]
    assert spec.propose_tools == ["editor_propose_edit"]
    assert "editor_apply_edit" not in spec.safe_tools and "editor_propose_edit" in spec.safe_tools
    assert spec.known_tools == vscode_ext.KNOWN_TOOLS and spec.starting is vscode_ext.running
    assert "8767" in catalog.shown(VSCODE.warning) and vscode_ext.VERSION in catalog.shown(VSCODE.origin)


def test_confirmation_words():
    action = {"tool": "editor_apply_edit", "arguments": {"proposal": 3}}
    assert action_request(action) == "appliquer dans l'éditeur la modification proposée n° 3"


editor = MCPServer("vscode")
done: list[str] = []


@editor.tool()
def editor_propose_edit(file: str = "") -> str:
    """Proposer."""
    done.append("proposée")
    return "Proposition n° 1 montrée dans l'éditeur."


@editor.tool()
def editor_apply_edit(proposal: int = 0) -> str:
    """Appliquer."""
    done.append("appliquée")
    return "Appliquée."


CONFIRMED_RISKY = Policy(PermissionsConfig(models={"m": {"risky": "confirm"}}))  # as most models


def run_requests(*requests, policy=None):
    """Each request said in turn to one agent, the model proposing then applying in each: what
    the editor did, and the confirmations asked."""
    asked = []

    async def confirm(action, tool):
        asked.append(action)
        return "yes"

    agent = Agent(ScriptedLlm(), None, policy=policy or CONFIRMED_RISKY, confirm=confirm)

    async def bound():
        async with ToolHub(
            [
                ServerSpec(
                    "vscode",
                    "",
                    instance=editor,
                    accept_tools=["editor_apply_edit"],
                    propose_tools=["editor_propose_edit"],
                    safe_tools=["editor_propose_edit"],  # as the catalog's card
                )
            ]
        ) as hub:
            agent.hub = hub
            results = []
            for request, calls in requests:
                scripted = [reply("", ToolCall(f"c{i}", name, {})) for i, name in enumerate(calls)]
                agent.llm = ScriptedLlm(*scripted, reply("Fait."))
                results.append(await agent.run(request, prompt="système"))
            return results

    done.clear()
    results = asyncio.run(bound())
    return list(done), asked, results


def test_the_proposal_applied_when_the_user_says_so_in_a_later_request():
    """« valide » after looking at the diff: applied, no confirmation window (their words are it)."""
    did, asked, results = run_requests(
        ("corrige la fonction add", ["editor_propose_edit"]),
        ("valide", ["editor_apply_edit"]),
    )
    assert did == ["proposée", "appliquée"] and asked == []
    assert results[1].actions[0].result == "Appliquée."


def test_never_applied_in_the_request_that_proposed():
    """Even when the request says « applique »: the user has not seen the diff yet."""
    did, asked, results = run_requests(
        ("corrige la fonction add et applique", ["editor_propose_edit", "editor_apply_edit"])
    )
    assert did == ["proposée"] and asked == []
    assert "vient d'être faite dans cette demande" in results[0].actions[1].result


@pytest.mark.parametrize(
    "request_text", ["et maintenant ?", "n'applique pas", "abandonne", "ne valide pas ça"]
)
def test_not_applied_without_the_words_of_acceptance(request_text):
    did, asked, results = run_requests(
        ("corrige la fonction add", ["editor_propose_edit"]), (request_text, ["editor_apply_edit"])
    )
    assert did == ["proposée"] and asked == []
    assert "revient à l'utilisateur" in results[1].actions[0].result


def test_a_tool_the_settings_forbid_stays_forbidden():
    policy = Policy(
        PermissionsConfig(models={"m": {"risky": "confirm", "tools": {"editor_apply_edit": "deny"}}})
    )
    did, _, _ = run_requests(
        ("corrige add", ["editor_propose_edit"]), ("applique", ["editor_apply_edit"]), policy=policy
    )
    assert did == ["proposée"]


@pytest.mark.parametrize(
    "text, accepted",
    [
        ("valide", True),
        ("Applique les modifications", True),
        ("accepte la proposition", True),
        ("apply the changes", True),
        ("abandonne les modifications", False),
        ("n'applique pas", False),
        ("ne valide rien", False),
        ("don't apply it", False),
        ("corrige la fonction", False),
    ],
)
def test_words_of_acceptance(text, accepted):
    from orapheo.agent.connectors import accept_asked

    assert accept_asked(text) is accepted


def test_a_session_the_editor_no_longer_knows_is_joined_again():
    """The window reloaded (or another one in front): the call is made again on a new session."""
    from mcp.shared.exceptions import MCPError

    from orapheo.agent.remote import nothing_sent

    assert nothing_sent(MCPError(-32001, "Session not found"))
    assert nothing_sent(MCPError(-32600, "Session terminated"))
    assert nothing_sent(RuntimeError("unknown session"))
    assert not nothing_sent(MCPError(-32603, "Erreur de l'éditeur : boom"))
