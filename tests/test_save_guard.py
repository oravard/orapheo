"""Ctrl+S in WordCraft's window only when the request says to save (agent/connectors.py): its own
tools save only in its agent folder, the user's document is saved by its window's Ctrl+S."""

import asyncio

from mcp.server.mcpserver import MCPServer
from test_agent import ScriptedLlm, reply

from aivoicecontrol.agent.agent import Agent
from aivoicecontrol.agent.connectors import save_asked, save_keys, saving_app
from aivoicecontrol.agent.llm import ToolCall
from aivoicecontrol.agent.macros import Macro, MacroBook
from aivoicecontrol.agent.permissions import Policy
from aivoicecontrol.agent.tools import ServerSpec, ToolHub
from aivoicecontrol.config import PermissionsConfig
from aivoicecontrol.desktop.wayland import ACTIVATED, Window

FREE = Policy(PermissionsConfig(models={"m": {"risky": "allow"}}))
CRAFT = Window("w1", "Sortie au musée.docx - WordCraft", "ai.storyteller.wordcraft", {ACTIVATED})
WRITER = Window("w2", "TP.odt - LibreOffice Writer", "libreoffice-writer")

sent: list[str] = []
desktop = MCPServer("desktop")


@desktop.tool()
def press_keys(keys: str, window: str | None = None) -> str:
    """Touches."""
    sent.append(keys)
    return f"Touches « {keys} » envoyées."


def test_save_keys():
    assert save_keys("ctrl+s") and save_keys("Ctrl + Maj + S") and save_keys("Tab ctrl+S")
    assert not save_keys("s") and not save_keys("ctrl+End") and not save_keys("ctrl+truc+s")


def test_save_asked():
    assert (
        save_asked("enregistre le document")
        and save_asked("Sauvegarde-le")
        and save_asked("", "sauve le texte")
    )
    assert not save_asked("corrige les fautes de ce document")


def test_the_window_reached():
    assert saving_app(None, [WRITER, CRAFT]) == "WordCraft"  # the one in front
    assert saving_app(None, [WRITER]) is None and saving_app(None, None) is None
    assert saving_app("Sortie au musée", [WRITER, CRAFT]) == "WordCraft"
    assert saving_app("TP.odt", [WRITER, CRAFT]) is None
    assert saving_app("WordCraft", None) == "WordCraft"  # named, windows unknown


def run(request, *calls, windows=(CRAFT,), macros=None):
    sent.clear()

    async def main():
        async with ToolHub([ServerSpec("desktop", "", instance=desktop)]) as hub:
            agent = Agent(ScriptedLlm(*calls, reply("Fait.")), hub, policy=FREE, macros=macros)
            agent.list_windows = lambda: list(windows)
            return await agent.run(request, prompt="système")

    return asyncio.run(main())


def keys(text, window=None):
    arguments = {"keys": text} | ({"window": window} if window else {})
    return reply("", ToolCall("k", "press_keys", arguments))


def test_not_asked_refused_in_wordcraft():
    result = run("corrige les fautes du document", keys("ctrl+s"))
    assert sent == [] and not result.actions[0].ok
    assert "revient à l'utilisateur" in result.actions[0].result and "Ctrl+S" in result.actions[0].result


def test_asked_sent():
    run("corrige les fautes et enregistre le document", keys("ctrl+s", window="Sortie au musée"))
    assert sent == ["ctrl+s"]


def test_other_windows_and_keys_untouched():
    run("corrige le TP", keys("ctrl+s"), windows=(WRITER,))
    assert sent == ["ctrl+s"]
    run("corrige le TP", keys("ctrl+End"))
    assert sent == ["ctrl+End"]


def test_a_macro_step_saying_to_save_counts(tmp_path):
    book = MacroBook(tmp_path / "macros.toml")
    book.put(Macro("ma macro", ["ouvre le document", "corrige-le", "enregistre-le"], [], False))
    run(
        "lance ma macro",
        reply("", ToolCall("m", "run_macro", {"name": "ma macro"})),
        keys("ctrl+s"),
        macros=book,
    )
    assert sent == ["ctrl+s"]


office = MCPServer("libreoffice")
saved: list[str] = []


@office.tool()
def doc_save() -> str:
    """Enregistrer."""
    saved.append("doc_save")
    return "Enregistré."


def test_an_application_tool_saving_in_place_only_when_asked():
    """LibreOffice's doc_save (ServerSpec.save_tools): as Ctrl+S, the user's to decide."""

    def save(request):
        saved.clear()

        async def main():
            spec = ServerSpec("libreoffice", "", instance=office, save_tools=["doc_save"])
            async with ToolHub([spec]) as hub:
                agent = Agent(
                    ScriptedLlm(reply("", ToolCall("s", "doc_save", {})), reply("Fait.")), hub, policy=FREE
                )
                return await agent.run(request, prompt="système")

        return asyncio.run(main())

    result = save("corrige les fautes de la lettre")
    assert saved == [] and "doc_save non appelé" in result.actions[0].result
    assert "Ctrl+S" in result.actions[0].result
    save("corrige les fautes de la lettre et enregistre-la")
    assert saved == ["doc_save"]
