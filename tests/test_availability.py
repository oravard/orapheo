"""What the assistant cannot do yet on Windows: not offered to the model, and said to it."""

import asyncio

from mcp.server.mcpserver import MCPServer

from aivoicecontrol.agent import availability
from aivoicecontrol.agent.agent import system_prompt
from aivoicecontrol.agent.tools import ServerSpec, ToolHub

server = MCPServer("test")


@server.tool()
def volume(level: int) -> str:
    """Régler le volume."""
    return f"volume {level}"


@server.tool()
def system_status() -> str:
    """État de l'ordinateur."""
    return "ok"


def test_hidden_tools_are_not_offered():
    async def main():
        async with ToolHub([ServerSpec("test", "", instance=server)], hidden={"volume"}) as hub:
            return [t.name for t in hub.tools], (await hub.call("volume", {"level": 3})).is_error

    assert asyncio.run(main()) == (["system_status"], True)


def test_what_is_missing_is_told_to_the_model(monkeypatch):
    assert availability.system_name("win32") == "Windows" and availability.system_name("linux") == "Linux"
    assert availability.unavailable_rule("linux") == "" and availability.hidden_tools("linux") == set()
    assert availability.unavailable_rule("win32") == "" and not availability.hidden_tools(
        "win32"
    )  # all ported
    missing = availability.Capability("lire le contenu d'une fenêtre", ("read_window", "act"))
    monkeypatch.setitem(availability.NOT_PORTED, "darwin", (missing,))
    rule = availability.unavailable_rule("darwin")
    assert rule.startswith("\nPas encore possible dans la version macOS de l'assistant : ")
    assert "lire le contenu d'une fenêtre" in rule and "pas encore possible sous macOS" in rule
    assert availability.hidden_tools("darwin") == {"read_window", "act"}
    prompt = system_prompt(system="macOS", unavailable=rule)
    assert prompt.startswith("Tu es l'assistant vocal d'un ordinateur sous macOS.")
    assert prompt.endswith(rule)
    assert system_prompt().startswith("Tu es l'assistant vocal d'un ordinateur sous Linux.")
