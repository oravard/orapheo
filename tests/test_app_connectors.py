"""Connectors (connectors.py): an application chosen in the settings, its tool server found
where it is installed (PATH, beside it, Flatpak, out of its AppImage) and given to the agent."""

import asyncio
import os
import sys
from pathlib import Path

import pytest

from aivoicecontrol import connectors
from aivoicecontrol.agent.tools import ServerSpec, ToolHub
from aivoicecontrol.config import Config, McpConfig
from aivoicecontrol.connectors import WORDCRAFT, connector_specs, server_command, status_for
from aivoicecontrol.desktop.applications import App

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Linux launchers and AppImages")

FAKE_APPIMAGE = """#!/bin/sh
# extracts its one file as an AppImage runtime does (--appimage-extract PATTERN)
[ "$1" = "--appimage-extract" ] || exit 1
mkdir -p squashfs-root/usr/bin
printf '#!/bin/sh\\necho {version}\\n' > squashfs-root/usr/bin/wordcraft-cli
"""


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(connectors.shutil, "which", lambda name: None)  # not in the PATH here
    (tmp_path / "home" / "Documents").mkdir(parents=True)
    return tmp_path


def launcher(folder: Path, exec_line: str) -> App:
    path = folder / "ai.storyteller.wordcraft.desktop"
    path.write_text(f"[Desktop Entry]\nName=WordCraft\nExec={exec_line}\n", encoding="utf-8")
    return App("ai.storyteller.wordcraft.desktop", path, "WordCraft", categories=["WordProcessor"])


def appimage(folder: Path, version: str) -> Path:
    path = folder / "wordcraft-0.21.0-linux-x86_64.AppImage"
    path.write_text(FAKE_APPIMAGE.replace("{version}", version), encoding="utf-8")
    path.chmod(0o755)
    return path


def test_server_taken_out_of_the_appimage_and_again_when_it_changes(home):
    image = appimage(home, "0.21.0")
    app = launcher(home, f'"{image}" %F')
    first = server_command(WORDCRAFT, app)
    assert first and os.access(first[0], os.X_OK) and str(home / "cache") in first[0]
    assert server_command(WORDCRAFT, app) == first  # kept
    image.write_text(FAKE_APPIMAGE.replace("{version}", "0.22.0-longer"), encoding="utf-8")  # updated
    second = server_command(WORDCRAFT, app)
    assert second != first and "0.22.0-longer" in Path(second[0]).read_text()
    assert not Path(first[0]).exists()  # the previous version's removed


def test_server_in_the_path_beside_the_program_or_in_a_flatpak(home, monkeypatch):
    flatpak = launcher(
        home, "/usr/bin/flatpak run --branch=stable --command=wordcraft ai.storyteller.wordcraft %F"
    )
    assert server_command(WORDCRAFT, flatpak) == [
        "flatpak", "run", "--command=wordcraft-cli", "ai.storyteller.wordcraft"
    ]  # fmt: skip
    program = home / "opt" / "wordcraft"
    program.parent.mkdir()
    program.write_text("")
    (home / "opt" / "wordcraft-cli").write_text("")
    assert server_command(WORDCRAFT, launcher(home, f"{program} %F")) == [str(home / "opt" / "wordcraft-cli")]
    assert server_command(WORDCRAFT, launcher(home, "/nowhere/wordcraft %F")) is None
    monkeypatch.setattr(connectors.shutil, "which", lambda name: f"/usr/bin/{name}")
    assert server_command(WORDCRAFT, None) == ["/usr/bin/wordcraft-cli"]


def test_given_to_the_agent_when_chosen_as_word_processor(home):
    app = launcher(home, f'"{appimage(home, "0.21.0")}" %F')
    other = App("libreoffice-writer.desktop", home / "w.desktop", "LibreOffice Writer")
    config = Config()
    assert connector_specs(config, [app, other]) == []  # not chosen
    config.desktop.apps["word_processor"] = app.id
    (spec,) = connector_specs(config, [app, other])
    documents = home / "home" / "Documents"
    assert spec.name == "wordcraft" and spec.on_demand and spec.keywords[:2] == ["WordCraft", "document"]
    assert spec.args == [
        "mcp", "--headless", "--automation-read-root", str(documents),
        "--automation-write-root", str(documents / "WordCraft-assistant"),
    ]  # fmt: skip
    assert (documents / "WordCraft-assistant").is_dir()
    assert (
        "~/Documents (.docx" in spec.description
        and "seulement dans ~/Documents/WordCraft-assistant" in spec.description
    )
    assert f"que dans {documents / 'WordCraft-assistant'} :" in spec.advice  # full path, for save_document
    assert set(spec.hidden_tools) == {"screenshot", "click", "key", "ui_inspect"}
    from aivoicecontrol.agent.connectors import named

    assert named("corrige les fautes du document sortie au musée", spec)
    assert named("ouvre lettre.docx", spec) and not named("quelle heure est-il", spec)
    config.mcp = McpConfig(servers=[{"name": "wordcraft", "command": "x"}])
    assert connector_specs(config, [app, other]) == []  # the user's own declaration


def test_status_for_the_settings(home):
    app = launcher(home, f'"{appimage(home, "0.21.0")}" %F')
    assert status_for(WORDCRAFT, app.id, []) is None  # not installed
    ok, text = status_for(WORDCRAFT, "libreoffice-writer.desktop", [app])
    assert not ok and text.startswith("WordCraft est installé : choisissez-le comme traitement de texte")
    assert status_for(WORDCRAFT, app.id, [app]) == (
        True, "WordCraft piloté par ses outils ; il enregistre dans ~/Documents/WordCraft-assistant"
    )  # fmt: skip
    broken = launcher(home, "/nowhere/wordcraft %F")
    assert status_for(WORDCRAFT, app.id, [broken])[0] is False


def test_tools_of_no_use_never_offered():
    from test_agent import TEST_SERVER

    spec = ServerSpec("t", TEST_SERVER.command, TEST_SERVER.args, hidden_tools=["add", "wipe"])

    async def main():
        async with ToolHub([spec]) as hub:
            return {t.name for t in hub.tools}

    names = asyncio.run(main())
    assert "add" not in names and "wipe" not in names and "make" in names


def test_in_its_window_when_chosen_so(home, monkeypatch):
    """Its server and the application started with the agents' flag and a list of our own (the
    launcher's own files never written), documents opened by open_path, saved by the user."""
    import json

    monkeypatch.setenv("CRAFT_FLAGS", "OTHER")
    app = launcher(home, f'"{appimage(home, "0.21.0")}" %F')
    config = Config()
    config.desktop.apps["word_processor"] = app.id
    config.desktop.app_windows = ["wordcraft"]
    (spec,) = connector_specs(config, [app])
    agents = home / "cache" / "aivoicecontrol" / "connectors" / "agents"
    assert spec.args == ["mcp"]  # no folders: the window's own
    assert spec.env == {"CRAFT_FLAGS": "OTHER,AI-MCP", "CRAFT_MCP_DIR": str(agents)}
    listed = json.loads((agents / "apps.json").read_text())
    assert listed == {"version": 1, "apps": [{"id": "wordcraft", "command": spec.command}]}
    assert "open_document" in spec.hidden_tools and "key" in spec.hidden_tools
    agent = home / "home" / "Documents" / "ArtCraft" / "Agents" / "WordCraft"
    assert (
        "dans sa fenêtre" in spec.description and "~/Documents/ArtCraft/Agents/WordCraft" in spec.description
    )
    assert "open_path" in spec.advice and "jamais ctrl+s" in spec.advice and f"dans {agent}" in spec.advice
    assert "inutile de le lui rappeler" in spec.advice
    assert f"copie dans {agent}" in spec.hands_free
    assert f"Ne jamais copier le document dans {agent}" in spec.advice
    assert not (home / "config" / "ArtCraft").exists()  # the launcher's files: never written
    # the application started by the assistant gets the same variables; other applications not
    assert connectors.launch_env(app, config.desktop) == spec.env
    other = App("libreoffice-writer.desktop", home / "w.desktop", "LibreOffice Writer")
    assert connectors.launch_env(other, config.desktop) == {}
    config.desktop.app_windows = []
    assert connectors.launch_env(app, config.desktop) == {}
    assert connector_specs(config, [app])[0].args[:2] == ["mcp", "--headless"]


def test_status_in_its_window(home):
    app = launcher(home, f'"{appimage(home, "0.21.0")}" %F')
    ok, text = status_for(WORDCRAFT, app.id, [app], window=True)
    assert ok and "dans sa fenêtre" in text and "~/Documents/ArtCraft/Agents/WordCraft" in text


def test_no_window_to_reach_answered_at_once(home, monkeypatch, tmp_path):
    """Its server waits 45 s for a window at each call: without one, the model is told at once
    (a window the user opened without the agents' variables is not one)."""
    import json

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    connection = tmp_path / "cfg" / "wordcraft" / "agent-connection.json"
    connection.parent.mkdir(parents=True)
    assert connectors.window_alive(WORDCRAFT) is False  # never announced
    assert "open_path" in connectors.window_problem(WORDCRAFT)
    assert "seconde fois" in connectors.window_problem(WORDCRAFT)
    connection.write_text(json.dumps({"pid": os.getpid()}))
    assert connectors.window_alive(WORDCRAFT) and connectors.window_problem(WORDCRAFT) == ""
    connection.write_text(json.dumps({"pid": 2**22 + 12345}))  # closed since
    assert connectors.window_alive(WORDCRAFT) is False


def test_the_hub_answers_a_failed_check_without_calling():
    from test_agent import TEST_SERVER

    problems = ["Aucune fenêtre."]
    spec = ServerSpec(
        "calc", TEST_SERVER.command, TEST_SERVER.args, check=lambda: problems[0], unchecked_tools=["echo"]
    )

    async def main():
        async with ToolHub([spec]) as hub:
            refused = await hub.call("add", {"a": 2, "b": 3})
            problems[0] = ""
            return refused, await hub.call("add", {"a": 2, "b": 3})

    refused, done = asyncio.run(main())
    assert refused.is_error and refused.text == "Aucune fenêtre."
    assert not done.is_error and done.text == "5"
