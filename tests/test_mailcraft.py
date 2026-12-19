"""MailCraft's own tool server bridged to its window (mailcraft.py, PLAN 3.34): started only once
its window listens, joined at the first call, MailCraft opened with its channel when needed (never
beside a window opened without it), the assistant's mail tools left out when MailCraft is the
mail application chosen, its channel in the session for the windows the user opens."""

import asyncio
import os
import sys
from pathlib import Path

import pytest

from aivoicecontrol import catalog, mailcraft, session_env
from aivoicecontrol.agent.tools import ServerSpec, ToolHub
from aivoicecontrol.config import Config
from aivoicecontrol.desktop.applications import App

SERVER = str(Path(__file__).with_name("mcp_test_server.py"))
MAILCRAFT_APP = App(
    "io.github.billsecond.mailcraft.desktop",
    Path("/x/mailcraft.desktop"),
    "MailCraft",
    categories=["Graphics"],
)
THUNDERBIRD = App("thunderbird.desktop", Path("/x/tb.desktop"), "Thunderbird", categories=["Email"])


def test_its_bridge_started_only_once_the_window_listens(tmp_path):
    """Like MailCraft's bridge, the server stops at once while its window does not listen: its
    tools offered as tried, the server started at the first call once ``prepare`` opened the
    window; what ``prepare`` says otherwise answered without calling."""
    window = tmp_path / "window-listens"
    bridge = tmp_path / "bridge.py"
    bridge.write_text(
        "import os, runpy, sys\n"
        f"if not os.path.exists({str(window)!r}):\n"
        '    sys.exit("can\'t reach the MailCraft app")\n'
        f"sys.argv = [{SERVER!r}]\n"
        f"runpy.run_path({SERVER!r}, run_name='__main__')\n",
        encoding="utf-8",
    )
    tried = tmp_path / "tried.json"
    tried.write_text(
        '{"tools": {"add": {"description": "Ajouter", "input_schema": {"type": "object", '
        '"properties": {"a": {"type": "integer"}, "b": {"type": "integer"}}}}}}',
        encoding="utf-8",
    )
    answers = ["MailCraft est ouvert sans le canal", ""]
    prepared = []

    def prepare(tool):
        prepared.append(tool)
        said = answers.pop(0)
        if not said:
            window.touch()
        return said

    spec = ServerSpec(
        "courrier", sys.executable, [str(bridge)], known_tools=tried, prepare=prepare, only_tools=["add"]
    )

    async def main():
        async with ToolHub([spec]) as hub:
            offered = [t.name for t in hub.tools]
            refused = await hub.call("add", {"a": 1, "b": 1})
            done = await hub.call("add", {"a": 2, "b": 3})
            return offered, refused, done

    offered, refused, done = asyncio.run(main())
    assert offered == ["add"]
    assert refused.is_error and "sans le canal" in refused.text
    assert (done.text, done.is_error) == ("5", False)
    assert prepared == ["add", "add"]


def test_prepare_opens_mailcraft_with_its_channel(monkeypatch):
    from aivoicecontrol.mcp_servers import apps

    state = {"listening": False, "running": False}
    launched = []
    monkeypatch.setattr(mailcraft, "listening", lambda port=mailcraft.PORT: state["listening"])
    monkeypatch.setattr(mailcraft, "running", lambda: state["running"])
    monkeypatch.setattr("aivoicecontrol.desktop.applications.installed_apps", lambda: [MAILCRAFT_APP])
    monkeypatch.setattr(mailcraft, "POLL_S", 0.01)

    def launch(app, given, env=None):
        launched.append((app.name, given, env))
        state["listening"] = True

    monkeypatch.setattr(apps, "launch_args", launch)
    assert mailcraft.prepare("list_messages") == ""
    assert launched == [("MailCraft", [], mailcraft.ENV)]
    assert mailcraft.prepare("read_message") == "" and len(launched) == 1  # listening: nothing done

    state.update(listening=False, running=True)  # opened from the menu, without the channel
    assert mailcraft.prepare("send_message") == mailcraft.OPEN_WITHOUT and len(launched) == 1

    state["running"] = False
    monkeypatch.setattr(apps, "launch_args", lambda app, given, env=None: launched.append(env))
    monkeypatch.setattr(mailcraft, "START_WAIT_S", 0.05)
    assert mailcraft.prepare("status") == mailcraft.NO_ANSWER  # started, never listening

    monkeypatch.setattr("aivoicecontrol.desktop.applications.installed_apps", lambda: [THUNDERBIRD])
    assert mailcraft.prepare("status") == mailcraft.NO_APP


def test_its_window_recognised_not_its_bridge():
    assert mailcraft._is_window(["/home/u/Applications/mailcraft-0.18.0-linux-x86_64.AppImage"], "AppRun")
    assert mailcraft._is_window([], "mailcraft.exe")
    assert not mailcraft._is_window(["/c/connectors/mailcraft/mailcraft-cli", "mcp"], "mailcraft-cli")
    assert not mailcraft._is_window(["/usr/bin/thunderbird"], "thunderbird")


def test_its_bridge_command(monkeypatch):
    monkeypatch.setattr("aivoicecontrol.desktop.applications.installed_apps", lambda: [MAILCRAFT_APP])
    monkeypatch.setattr(mailcraft, "server_command", lambda program, app, stable=False: ["/c/mailcraft-cli"])
    command, args = mailcraft.relay_command()
    assert command == "/c/mailcraft-cli"
    assert args == ["mcp", "--connect", "127.0.0.1:7991", "--files", str(Path.home())]
    monkeypatch.setattr(mailcraft, "server_command", lambda program, app, stable=False: None)
    assert mailcraft.relay_command()[0] == "mailcraft-cli"  # not found: its name, it fails to start


def test_opened_by_the_tool_servers_with_its_channel_once_added(monkeypatch):
    monkeypatch.setenv(mailcraft.CATALOG_ENV, "gimp")
    assert mailcraft.launch_env(MAILCRAFT_APP) == {}
    monkeypatch.setenv(mailcraft.CATALOG_ENV, "gimp,mailcraft")
    assert mailcraft.launch_env(MAILCRAFT_APP) == mailcraft.ENV
    assert mailcraft.launch_env(THUNDERBIRD) == {}


def _config(*, chosen="", added=True, gmail=""):
    config = Config()
    if chosen:
        config.desktop.apps["mail"] = chosen
    if added:
        config.mcp.catalog.append("mailcraft")
    config.desktop.gmail = gmail
    return config


def test_the_assistants_mail_tools_left_out_when_mailcraft_is_the_mail_application(monkeypatch):
    monkeypatch.setattr(mailcraft, "relay_command", lambda: ("/c/mailcraft-cli", ["mcp"]))
    apps = [MAILCRAFT_APP, THUNDERBIRD]
    chosen = _config(chosen=MAILCRAFT_APP.id)
    assert catalog.replaced_builtins(chosen, apps) == {"mail"}
    spec = next(s for s in catalog.catalog_specs(chosen, apps) if s.name == "mailcraft")
    assert {"mailcraft", "mail", "courriel", "messagerie"} <= set(spec.keywords)
    assert spec.prepare is mailcraft.prepare and spec.known_tools == mailcraft.KNOWN_TOOLS
    assert spec.on_demand and not spec.offer_only

    for config in (
        _config(chosen=THUNDERBIRD.id),  # another mail application: MailCraft's when named only
        _config(chosen=MAILCRAFT_APP.id, added=False),  # its tools not added
        _config(chosen=MAILCRAFT_APP.id, gmail="a@gmail.com"),  # Gmail chosen
        _config(added=True),  # nothing chosen
    ):
        assert catalog.replaced_builtins(config, apps) == set()
    other = next(
        s for s in catalog.catalog_specs(_config(chosen=THUNDERBIRD.id), apps) if s.name == "mailcraft"
    )
    assert other.keywords == ["mailcraft"]


def test_its_tools_as_tried_are_those_offered():
    import json

    listed = json.loads(mailcraft.KNOWN_TOOLS.read_text(encoding="utf-8"))
    assert set(catalog.MAILCRAFT_TOOLS) <= set(listed["tools"])
    assert set(catalog.MAILCRAFT_SAFE) <= set(catalog.MAILCRAFT_TOOLS)
    for safe in catalog.MAILCRAFT_SAFE:  # only reading, as MailCraft itself says
        assert listed["tools"][safe]["annotations"]["read_only"] is True
    assert {"click", "key", "open_mailbox", "save_mailbox"}.isdisjoint(catalog.MAILCRAFT_TOOLS)


def test_its_channel_in_the_session_once_added():
    assert mailcraft.session_vars(_config()) == mailcraft.ENV
    assert mailcraft.session_vars(_config(added=False)) == {}
    own = _config()
    own.mcp.servers.append({"name": "mailcraft", "command": "x"})  # the user's own: theirs
    assert mailcraft.session_vars(own) == {}


def test_windows_its_variables_removed_only_when_they_are_its_own(monkeypatch):
    from test_session_env import FakeRegistry

    registry = FakeRegistry({"Path": "C:\\x"})
    monkeypatch.setitem(sys.modules, "winreg", registry)
    monkeypatch.setattr(session_env, "_broadcast", lambda: None)
    monkeypatch.setattr(session_env, "_own_dir", lambda: "C:\\cache\\agents")
    session_env._apply_windows(dict(mailcraft.ENV))
    assert registry.values == {"Path": "C:\\x", **mailcraft.ENV}
    session_env._apply_windows(None)
    assert registry.values == {"Path": "C:\\x"}
    registry.values["MAILCRAFT_CONTROL_PORT"] = "8000"  # the user's own channel
    registry.values["MAILCRAFT_CONTROL_AGENTS_ONLY"] = "1"
    session_env._apply_windows(None)
    assert registry.values["MAILCRAFT_CONTROL_PORT"] == "8000"


@pytest.mark.skipif(os.name == "nt", reason="an AppImage")
def test_its_program_taken_out_of_the_appimage_at_a_stable_path(monkeypatch, tmp_path):
    """The user's approval holds for the command: the same path whatever MailCraft's version,
    taken out again when the AppImage changes."""
    from aivoicecontrol import connectors

    monkeypatch.setattr(connectors, "cache_dir", lambda: tmp_path / "cache")
    appimage = tmp_path / "mailcraft.AppImage"  # extracts « usr/bin/<program> » as an AppImage does
    appimage.write_text(
        '#!/bin/sh\nmkdir -p squashfs-root/usr/bin\necho "$VERSION" > squashfs-root/usr/bin/mailcraft-cli\n',
        encoding="utf-8",
    )
    appimage.chmod(0o755)
    monkeypatch.setenv("VERSION", "0.18")
    first = connectors._extracted(mailcraft.PROGRAM, appimage, stable=True)
    assert first == tmp_path / "cache" / "connectors" / "mailcraft" / "mailcraft-cli"
    assert first.read_text().strip() == "0.18"
    monkeypatch.setenv("VERSION", "0.19")
    assert connectors._extracted(mailcraft.PROGRAM, appimage, stable=True).read_text().strip() == "0.18"
    os.utime(appimage, (1, 1))  # updated
    again = connectors._extracted(mailcraft.PROGRAM, appimage, stable=True)
    assert again == first and again.read_text().strip() == "0.19"


def test_offered_as_mail_application_in_the_desktop_tab(monkeypatch):
    """Its launcher says « Graphics »: still in the mail choices, as driven by its own tools; the
    line under it does not say that only Thunderbird or Gmail read mail."""
    from PySide6 import QtWidgets

    from aivoicecontrol.ui.settings import SettingsDialog

    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setattr(mailcraft, "relay_command", lambda: ("/c/mailcraft-cli", ["mcp"]))
    dialog = SettingsDialog(_config(chosen=MAILCRAFT_APP.id), microphones=[], applications=[MAILCRAFT_APP])
    combo = dialog.app_choices["mail"]
    index = combo.findData(MAILCRAFT_APP.id)
    assert index >= 0 and "propres outils" in combo.itemText(index)
    combo.setCurrentIndex(index)
    said = dialog.role_status("mail")
    assert "MailCraft" in said and "qu'avec Thunderbird ou Gmail" not in said


def test_what_mailcraft_asks_itself(monkeypatch):
    monkeypatch.setattr(
        mailcraft, "app_asked_commands", lambda: frozenset({"compose.send", "mail.deletePermanently"})
    )
    assert mailcraft.asks_user("send_message", {"to": "a@b.fr", "subject": "s", "body": "b"})
    assert mailcraft.asks_user("execute", {"command": "compose.send", "params": {"compose": 3}})
    assert not mailcraft.asks_user("execute", {"command": "mail.move", "params": {"id": 1}})
    assert not mailcraft.asks_user("execute", {"command": "mail.delete"})  # the trash: MailCraft lets it
    both = [{"command": "compose.send"}, {"command": "mail.deletePermanently"}]
    assert mailcraft.asks_user("batch", {"commands": both})
    assert not mailcraft.asks_user(
        "batch", {"commands": [{"command": "compose.set"}, {"command": "compose.send"}]}
    )
    assert not mailcraft.asks_user("batch", {"commands": []})
    assert not mailcraft.asks_user("save_attachment", {"id": 1, "index": 0})


def test_its_commands_classes_from_its_program_else_as_tried(monkeypatch, tmp_path):
    program = tmp_path / "mailcraft-cli"
    program.write_text(
        '#!/bin/sh\necho \'[{"id": "compose.send", "agent": "owner"}, {"id": "mail.flag", '
        '"agent": "safe"}, {"id": "ui.open", "agent": "never"}]\'\n',
        encoding="utf-8",
    )
    program.chmod(0o755)
    monkeypatch.setattr(mailcraft, "relay_command", lambda: (str(program), ["mcp"]))
    if os.name != "nt":
        assert mailcraft.app_asked_commands() == {"compose.send", "ui.open"}
    monkeypatch.setattr(mailcraft, "relay_command", lambda: (str(tmp_path / "missing"), ["mcp"]))
    tried = mailcraft.app_asked_commands()  # as tried with 0.18.0
    assert {"compose.send", "mail.deletePermanently", "account.remove"} <= tried
    assert "mail.move" not in tried and "mail.delete" not in tried


def test_a_send_asked_once_in_mailcraft_not_by_the_assistant(monkeypatch):
    """The user's choice (19 Dec 2026): MailCraft asks every send in its window anyway; the
    assistant asks only what MailCraft lets an agent do alone."""
    from mcp.server.mcpserver import MCPServer
    from test_agent import ScriptedLlm, reply

    from aivoicecontrol.agent.agent import Agent
    from aivoicecontrol.agent.llm import ToolCall
    from aivoicecontrol.agent.permissions import Policy
    from aivoicecontrol.config import PermissionsConfig

    monkeypatch.setattr(mailcraft, "app_asked_commands", lambda: frozenset({"compose.send"}))
    server = MCPServer("mailcraft")
    done = []

    @server.tool()
    def send_message(to: str, subject: str, body: str) -> str:
        done.append("send_message")
        return "sent"

    @server.tool()
    def execute(command: str, params: dict | None = None) -> str:
        done.append(command)
        return "ok"

    asked = []

    async def confirm(action, tool):
        asked.append((action.tool, (action.arguments or {}).get("command")))
        return "yes"

    policy = Policy(PermissionsConfig(models={"m": {"risky": "confirm"}}))
    agent = Agent(ScriptedLlm(), None, policy=policy, confirm=confirm)
    spec = ServerSpec("mailcraft", "", instance=server, asks_user=mailcraft.asks_user)
    calls = [
        ToolCall("c1", "send_message", {"to": "a@b.fr", "subject": "s", "body": "b"}),
        ToolCall("c2", "execute", {"command": "compose.send", "params": {"compose": 3}}),
        ToolCall("c3", "execute", {"command": "mail.move", "params": {"id": 4}}),
    ]

    async def main():
        async with ToolHub([spec]) as hub:
            agent.hub = hub
            agent.llm = ScriptedLlm(*[reply("", c) for c in calls], reply("C'est fait."))
            return await agent.run("réponds-lui et range son mail", prompt="système")

    asyncio.run(main())
    assert done == ["send_message", "compose.send", "mail.move"]
    assert asked == [("execute", "mail.move")]
