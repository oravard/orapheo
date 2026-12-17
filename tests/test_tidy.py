"""What a request opens only as a means, closed at its end (agent/tidy.py), on a fake desktop."""

import asyncio
from dataclasses import replace

import pytest
from mcp.server.mcpserver import MCPServer
from test_agent import ScriptedLlm, reply

from aivoicecontrol.agent import tidy
from aivoicecontrol.agent.agent import Agent, system_prompt
from aivoicecontrol.agent.journal import to_record
from aivoicecontrol.agent.llm import ToolCall
from aivoicecontrol.agent.macros import Macro, MacroBook
from aivoicecontrol.agent.permissions import Policy
from aivoicecontrol.agent.tidy import Seen, Tidy, macro_keeps
from aivoicecontrol.agent.tools import ServerSpec, ToolHub
from aivoicecontrol.config import PermissionsConfig

FREE = Policy(PermissionsConfig(models={"m": {"risky": "allow"}}))


class FakeDesktop:
    """Windows and tabs the fake tools open; closing as the real desktop does, or not."""

    def __init__(self):
        self.windows_ = {"w0": Seen("window", "w0", "Terminal")}
        self.tabs_ = {"t0": Seen("tab", "t0", "Ma page", holder="browser")}
        self.closed = []
        self.asks_to_save = set()  # windows answering a close with a question window
        self.stays = set()  # tabs whose page asks « Quitter la page ? »
        self.stayed = []
        self.opened = 0
        self.received = []  # arguments the tools got

    def new_tab(self, title):
        self.opened += 1
        ref = f"t{self.opened}"
        self.tabs_[ref] = Seen("tab", ref, title, holder="browser")
        return ref

    def new_window(self, title):
        self.opened += 1
        ref = f"w{self.opened}"
        self.windows_[ref] = Seen("window", ref, title)
        return ref

    async def open(self):
        return True

    async def close(self):
        pass

    def windows(self):  # read afresh each time, as the real desktop
        return [replace(w) for w in self.windows_.values()]

    async def tabs(self):
        return [replace(t) for t in self.tabs_.values()]

    async def close_tab(self, seen):
        self.closed.append(seen.title)
        if seen.ref not in self.stays:
            del self.tabs_[seen.ref]
        return True

    async def stay(self, seen):
        self.stayed.append(seen.title)
        return True

    def close_window(self, seen):
        if seen.ref in self.asks_to_save:
            self.new_window("Enregistrer les modifications ?")
            return
        self.closed.append(seen.title)
        self.windows_.pop(seen.ref, None)

    def cancel_question(self, seen):
        pass


DESK = FakeDesktop()

web = MCPServer("web")


@web.tool()
def web_search(query: str) -> str:
    """Recherche."""
    DESK.received.append(("web_search", query))
    DESK.new_tab(f"{query} - Recherche")
    return "résultats"


@web.tool()
def open_url(url: str) -> str:
    """Ouvrir une page."""
    DESK.received.append(("open_url", url))
    shown = next((t for t in DESK.tabs_.values() if t.title.endswith("- Recherche")), None)
    if url.startswith("same:") and shown is not None:  # the request's tab reused
        shown.title = url
    elif url.startswith("mine:"):  # the user's tab navigated
        DESK.tabs_["t0"].title = url
    else:
        DESK.new_tab(url)
    return "page"


desktop = MCPServer("desktop")


@desktop.tool()
def act(element: str) -> str:
    """Cliquer."""
    if element == "lien":
        DESK.new_tab("Pronote")
    return "cliqué"


files = MCPServer("files")


@files.tool()
def open_path(path: str) -> str:
    """Ouvrir un fichier."""
    DESK.new_window(path)
    return "ouvert"


mail = MCPServer("mail")


@mail.tool()
def list_emails() -> str:
    """Mails."""
    DESK.new_tab("Gmail")
    return "3 mails"


SERVERS = [
    ServerSpec("web", "", instance=web),
    ServerSpec("desktop", "", instance=desktop),
    ServerSpec("files", "", instance=files),
    ServerSpec("mail", "", instance=mail),
]


@pytest.fixture(autouse=True)
def fresh_desktop(monkeypatch):
    global DESK
    DESK = FakeDesktop()
    monkeypatch.setattr(tidy, "CLOSE_WAIT_S", 0.3)
    monkeypatch.setattr(tidy, "POLL_S", 0.02)


def run(llm, enabled=True, request="demande", macros=None):
    async def main():
        async with ToolHub(SERVERS) as hub:
            agent = Agent(llm, hub, policy=FREE, macros=macros, tidy=Tidy(DESK, enabled=lambda: enabled))
            return await agent.run(request, prompt="système")

    return asyncio.run(main())


def call(name, **arguments):
    return ToolCall(name, name, arguments)


def test_a_search_tab_is_closed_what_was_asked_stays():
    llm = ScriptedLlm(
        reply("", call("web_search", query="météo")),
        reply("", call("open_url", url="https://brest.fr")),
        reply("Voilà."),
    )
    result = run(llm)
    assert result.closed == ["fermé : onglet « météo - Recherche »"]
    assert sorted(t.title for t in DESK.tabs_.values()) == ["Ma page", "https://brest.fr"]
    tools = {t["function"]["name"]: t["function"]["parameters"] for t in llm.received[0][1]("m")}
    assert "keep_open" in tools["web_search"]["properties"] and "keep_open" in tools["open_url"]["properties"]
    assert "par défaut) l'onglet est refermé" in tools["web_search"]["properties"]["keep_open"]["description"]
    assert "keep_open" in tools["open_path"]["properties"] and "keep_open" not in tools["act"]["properties"]
    assert to_record(result)["closed"] == result.closed


def test_what_a_click_opens_follows_its_page_and_keep_open_never_reaches_the_tool():
    llm = ScriptedLlm(
        reply("", call("open_url", url="https://toutatice.fr", keep_open=False)),
        reply("", call("act", element="lien")),
        reply("Vous commencez à 8 h."),
    )
    result = run(llm)
    assert [a.ok for a in result.actions] == [True, True]
    assert result.actions[0].arguments["keep_open"] is False  # kept in the journal
    assert DESK.received == [("open_url", "https://toutatice.fr")]
    assert result.closed == ["fermé : onglet « https://toutatice.fr »", "fermé : onglet « Pronote »"]
    assert list(DESK.tabs_) == ["t0"]


def test_a_tab_shown_again_for_the_user_is_kept():
    llm = ScriptedLlm(
        reply("", call("web_search", query="symbolical")),
        reply("", call("open_url", url="same:https://gitlab.com/symbolical")),  # in the same tab
        reply("Voilà la page."),
    )
    assert run(llm).closed == []
    assert len(DESK.tabs_) == 2


def test_what_was_there_before_is_never_closed():
    llm = ScriptedLlm(reply("", call("open_url", url="mine:https://x.fr", keep_open=False)), reply("Lu."))
    assert run(llm).closed == []
    assert DESK.tabs_["t0"].title == "mine:https://x.fr"


def test_what_the_user_changed_meanwhile_is_left():
    class UserActs(ScriptedLlm):
        async def chat(self, messages, tools, tool_choice="auto"):
            if len(self.received) == 1:  # while the model writes its answer
                DESK.tabs_["t1"].title = "Autre chose"
            return await super().chat(messages, tools, tool_choice)

    result = run(UserActs(reply("", call("web_search", query="météo")), reply("Voilà.")))
    assert result.closed == ["laissé : onglet « météo - Recherche » (changé entre-temps)"]
    assert "t1" in DESK.tabs_ and DESK.closed == []


def test_a_window_asking_to_save_is_left_and_its_question_cancelled():
    DESK.asks_to_save.add("w1")
    llm = ScriptedLlm(reply("", call("open_path", path="bugs.md", keep_open=False)), reply("C'est fait."))
    result = run(llm)
    assert result.closed == ["laissé : fenêtre « bugs.md » (question à la fermeture, annulée)"]
    assert "w1" in DESK.windows_
    assert DESK.closed == ["Enregistrer les modifications ?"]  # the question closed: cancelled


def test_a_page_asking_to_stay_is_left():
    llm = ScriptedLlm(reply("", call("web_search", query="brouillon")), reply("Fait."))
    DESK.stays.add("t1")
    result = run(llm)
    assert result.closed == ["laissé : onglet « brouillon - Recherche » (la page demandait de rester)"]
    assert DESK.stayed == ["brouillon - Recherche"]


def test_other_tools_keep_what_they_open():
    llm = ScriptedLlm(reply("", call("list_emails")), reply("3 mails."))
    assert run(llm).closed == [] and "t1" in DESK.tabs_


def test_turned_off_nothing_is_followed_nor_offered():
    llm = ScriptedLlm(reply("", call("web_search", query="météo")), reply("Voilà."))
    assert run(llm, enabled=False).closed == []
    assert "t1" in DESK.tabs_
    tools = {t["function"]["name"]: t["function"]["parameters"] for t in llm.received[0][1]("m")}
    assert "keep_open" not in tools["web_search"].get("properties", {})


def test_the_prompt_says_what_is_closed():
    assert "keep_open=false" in system_prompt(tidy=True)
    assert "keep_open" not in system_prompt()


def test_the_macro_rule():
    steps = ["créer le dossier", "copier le modèle", "ouvrir TP.odt"]
    assert macro_keeps(steps, 3) and not macro_keeps(steps, 2)
    assert not macro_keeps(["va sur la page toutatice", "tu me dis à quelle heure je commence"], 2)
    assert not macro_keeps(["ouvrir la page", "tu sauvegardes la liste"], 2)
    assert macro_keeps(["ouvrir Writer", "enregistrer et laisser le document ouvert"], 1)
    # Only openings: all kept, also when the model does step 2 before step 1 is marked done
    morning = ["open the browser", "open the folder ~/Documents"]
    assert macro_keeps(morning, 1) and macro_keeps(morning, 2)
    assert macro_keeps(["ouvrir le navigateur", "ouvrir le dossier ~/Documents"], 1)
    assert not macro_keeps(["open the page", "read the list", "open the folder"], 1)
    assert macro_keeps(["open the page", "read the list", "open the folder"], 3)
    assert not macro_keeps(["go to the page", "tell me when I start tomorrow"], 2)
    assert macro_keeps(["open Writer", "save and leave the document open"], 1)
    assert macro_keeps(["open Writer", "type the date", "keep it open"], 1)


def macro_book(tmp_path, *steps):
    book = MacroBook(tmp_path / "macros.toml")
    book.put(Macro("ma macro", list(steps), [], False))
    return book


def test_a_macro_closes_what_it_opened_whatever_the_model_says(tmp_path):
    """Seen live: keep_open=true given by the model to toutatice.fr in « emploi du temps pronote »."""
    book = macro_book(tmp_path, "va sur la page toutatice", "tu me dis à quelle heure je commence")
    llm = ScriptedLlm(
        reply("", ToolCall("m", "run_macro", {"name": "ma macro"})),
        reply("", call("open_url", url="https://toutatice.fr", keep_open=True)),
        reply("", call("act", element="lien"), call("step_done", step=1)),
        reply("", call("step_done", step=2)),
        reply("C'est fait. Vous commencez à 8 h."),
    )
    result = run(llm, macros=book)
    assert result.closed == ["fermé : onglet « https://toutatice.fr »", "fermé : onglet « Pronote »"]


def test_what_the_last_step_of_a_macro_opens_stays(tmp_path):
    book = macro_book(tmp_path, "lire la page du TP", "ouvrir TP.odt")
    llm = ScriptedLlm(
        reply("", ToolCall("m", "run_macro", {"name": "ma macro"})),
        reply("", call("open_url", url="https://tp.fr"), call("step_done", step=1)),
        reply("", call("open_path", path="TP.odt", keep_open=False), call("step_done", step=2)),
        reply("C'est fait."),
    )
    result = run(llm, macros=book)
    assert result.closed == ["fermé : onglet « https://tp.fr »"]
    assert "TP.odt" in [w.title for w in DESK.windows_.values()]
