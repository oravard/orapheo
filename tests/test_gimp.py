"""GIMP's tool server started when the assistant needs it (gimp.py, PLAN 3.28)."""

from __future__ import annotations

import asyncio
import socket
import threading
from pathlib import Path

import pytest

from aivoicecontrol import catalog, gimp
from aivoicecontrol.agent.tools import ServerSpec, ToolHub
from aivoicecontrol.config import Config
from aivoicecontrol.desktop import applications
from aivoicecontrol.desktop.applications import App
from aivoicecontrol.mcp_servers import apps

GIMP_APP = App("gimp.desktop", Path("/usr/share/applications/gimp.desktop"), "Éditeur d’image GIMP")


@pytest.fixture
def gimp_here(monkeypatch):
    """Linux, the plugin installed, GIMP installed; nothing listening until GIMP is launched."""
    state = {"listening": False, "running": False, "launched": []}

    def launch(app, given):
        state["launched"].append((app.id, given))
        state["listening"] = state["listens_after_launch"]

    state["listens_after_launch"] = True
    monkeypatch.setattr(gimp.sys, "platform", "linux")
    monkeypatch.setattr(gimp, "listening", lambda port=gimp.PORT: state["listening"])
    monkeypatch.setattr(gimp, "running", lambda: state["running"])
    monkeypatch.setattr(gimp, "POLL_S", 0.01)
    monkeypatch.setattr(catalog, "gimp_plugin", lambda home=None: Path("/x/gimp-mcp-plugin.py"))
    monkeypatch.setattr(applications, "installed_apps", lambda: [GIMP_APP])
    monkeypatch.setattr(apps, "launch_args", launch)
    return state


def test_nothing_done_when_its_server_listens(gimp_here):
    gimp_here["listening"] = True
    assert gimp.prepare("desaturate") == "" and gimp_here["launched"] == []


def test_an_image_to_open_opens_gimp_with_its_server(gimp_here):
    assert gimp.prepare("open_image") == ""
    assert gimp_here["launched"] == [("gimp.desktop", gimp.START_ARGS)]
    assert gimp.START_ARGS[:2] == ["--batch-interpreter=python-fu-eval", "-b"]
    assert "plug-in-mcp-server" in gimp.START_ARGS[2]


def test_gimp_closed_is_not_opened_for_another_tool(gimp_here):
    assert gimp.prepare("desaturate") == gimp.NOT_OPEN
    assert "open_image" in gimp.NOT_OPEN and gimp_here["launched"] == []


def test_gimp_open_without_its_server_gets_it_for_any_tool(gimp_here):
    gimp_here["running"] = True
    assert gimp.prepare("list_images") == ""
    assert gimp_here["launched"] == [("gimp.desktop", gimp.START_ARGS)]


def test_a_server_that_never_answers_is_told_with_the_menu(gimp_here, monkeypatch):
    gimp_here["listens_after_launch"] = False
    monkeypatch.setattr(gimp, "START_WAIT_S", 0.05)
    told = gimp.prepare("open_image")
    assert "Outils › MCP › Start MCP Server" in told and "ne pas réessayer" in told


def test_missing_plugin_or_gimp_said_without_launching(gimp_here, monkeypatch):
    monkeypatch.setattr(applications, "installed_apps", lambda: [])
    assert gimp.prepare("open_image") == gimp.NO_APP
    monkeypatch.setattr(catalog, "gimp_plugin", lambda home=None: None)
    assert gimp.prepare("open_image") == gimp.NO_PLUGIN
    assert gimp_here["launched"] == []


def test_elsewhere_than_linux_the_tool_answers_itself(gimp_here, monkeypatch):
    monkeypatch.setattr(gimp.sys, "platform", "win32")
    assert gimp.prepare("open_image") == "" and gimp_here["launched"] == []


def test_listening_on_a_real_port():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    port = server.getsockname()[1]
    assert gimp.listening(port)
    server.close()
    assert not gimp.listening(port)


def test_gimp_card_opens_images_and_prepares_its_server():
    config = Config()
    config.mcp.catalog = ["gimp"]
    (spec,) = catalog.catalog_specs(config, [GIMP_APP])
    assert "open_image" in spec.only_tools and "open_image" in spec.safe_tools
    assert spec.prepare is gimp.prepare
    assert "open_image" in spec.advice and "open_path" in spec.advice


def test_the_hub_prepares_before_calling():
    from test_agent import TEST_SERVER

    asked, problems = [], ["GIMP n'est pas ouvert."]

    def prepare(tool):
        asked.append((tool, threading.current_thread() is threading.main_thread()))
        return problems[0]

    spec = ServerSpec("calc", TEST_SERVER.command, TEST_SERVER.args, prepare=prepare)

    async def main():
        async with ToolHub([spec]) as hub:
            refused = await hub.call("add", {"a": 2, "b": 3})
            problems[0] = ""
            return refused, await hub.call("add", {"a": 2, "b": 3})

    refused, done = asyncio.run(main())
    assert refused.is_error and refused.text == "GIMP n'est pas ouvert."
    assert not done.is_error and done.text == "5"
    assert asked == [("add", False), ("add", False)]  # apart from the event loop
