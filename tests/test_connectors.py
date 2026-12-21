"""Applications' tools offered on demand (agent/connectors.py): kept back until use_app, or until
the request or the window in front names the application."""

import asyncio
import dataclasses
import os

from test_agent import TEST_SERVER, ScriptedLlm, ToolCall, reply

from orapheo.agent.agent import Agent
from orapheo.agent.connectors import USE_APP_TOOL, named
from orapheo.agent.journal import ActionJournal, application_of, read_journal
from orapheo.agent.tools import ServerSpec, ToolHub

CALC = ServerSpec(
    "calculette",
    TEST_SERVER.command,
    TEST_SERVER.args,
    on_demand=True,
    description="calculs et fichiers d'essai",
    keywords=["Calc Pro"],
    advice="Pour additionner, ses outils plutôt que de calculer de tête.",
)


class SeeingLlm(ScriptedLlm):
    """Notes the names of the tools offered at each turn."""

    def __init__(self, *replies):
        super().__init__(*replies)
        self.offered, self.definitions = [], []

    async def chat(self, messages, tools, tool_choice="auto"):
        self.definitions.append(tools("m"))
        self.offered.append([t["function"]["name"] for t in self.definitions[-1]])
        return await super().chat(messages, tools, tool_choice)


def run(llm, request, desktop="", journal=None):
    async def main():
        async with ToolHub([CALC]) as hub:
            agent = Agent(llm, hub, journal=journal)
            result = await agent.run(request, prompt="système", desktop=desktop)
            return result, agent

    return asyncio.run(main())


def test_tools_offered_once_the_model_asks(tmp_path):
    llm = SeeingLlm(
        reply("", ToolCall("1", USE_APP_TOOL, {"app": "calculette"})),
        reply("", ToolCall("2", "add", {"a": 2, "b": 3})),
        reply("5"),
    )
    journal = ActionJournal(tmp_path / "a.jsonl")
    result, _ = run(llm, "additionne 2 et 3", journal=journal)
    first, then, _ = llm.offered
    assert "add" not in first and USE_APP_TOOL in first
    assert "add" in then and USE_APP_TOOL not in then
    catalog = next(t for t in llm.definitions[0] if t["function"]["name"] == USE_APP_TOOL)
    assert "- calculette : calculs et fichiers d'essai" in catalog["function"]["description"]
    assert result.actions[0].result.startswith("Outils de calculette disponibles : add, ")
    assert "Pour additionner, ses outils" in result.actions[0].result
    assert [a.result for a in result.actions[1:]] == ["5"]
    assert read_journal(journal.path)[0]["apps"] == ["calculette"]


def test_tools_offered_at_once_when_the_request_or_the_window_names_it(tmp_path):
    llm = SeeingLlm(reply("", ToolCall("1", "add", {"a": 2, "b": 3})), reply("fait"))
    journal = ActionJournal(tmp_path / "a.jsonl")
    result, _ = run(llm, "avec calc-pro, additionne 2 et 3", journal=journal)
    assert "add" in llm.offered[0] and USE_APP_TOOL not in llm.offered[0] and result.apps == ["calculette"]
    request = llm.received[0][0][-1]["content"]  # its tools and advice, as use_app would say
    assert "Outils de calculette disponibles : add, " in request
    assert "Pour additionner, ses outils plutôt que de calculer de tête." in request
    assert request.endswith("Demande : avec calc-pro, additionne 2 et 3")
    record = read_journal(journal.path)[0]
    assert record["actions"][0]["server"] == "calculette"
    assert application_of(record["actions"][0], record) == "calculette"
    llm = SeeingLlm(reply("fait"))
    run(llm, "additionne 2 et 3", desktop="Fenêtre au premier plan : « Calculette — essai »")
    assert "add" in llm.offered[0]


def test_unknown_application_and_new_conversation():
    llm = SeeingLlm(reply("", ToolCall("1", USE_APP_TOOL, {"app": "tableur"})), reply("non"))
    result, agent = run(llm, "ouvre le tableur")
    assert result.actions[0].result == "Application inconnue : tableur (connues : calculette)"
    assert "add" not in llm.offered[1] and not agent.active_apps


def test_home_given_as_a_full_path_to_an_application():
    from orapheo.agent.agent import expand_home

    home = os.path.expanduser("~")
    assert expand_home({"path": "~/Documents/a.docx", "n": 2, "text": "~ et ~/"}) == {
        "path": f"{home}/Documents/a.docx",
        "n": 2,
        "text": "~ et ~/",
    }


def test_named():
    assert named("Avec Word Craft, corrige le document", ServerSpec("wordcraft", "x"))
    assert not named("corrige le document Word", ServerSpec("wordcraft", "x"))
    assert not named("un oui", ServerSpec("oui", "x"))  # too short to be told apart


def test_hands_free_advice_only_for_a_request_said_hands_free():
    from dataclasses import replace

    from orapheo.agent.connectors import activation_text

    spec = replace(CALC, hands_free="Mains libres : en faire une copie.")
    assert "Mains libres" not in activation_text(spec, ["add"])
    assert activation_text(spec, ["add"], hands_free=True).endswith(
        "Pour additionner, ses outils plutôt que de calculer de tête. Mains libres : en faire une copie."
    )

    async def main(voice):
        async with ToolHub([spec]) as hub:
            llm = SeeingLlm(reply("fait"))
            await Agent(llm, hub).run("avec calc-pro, additionne", prompt="système", voice=voice)
            return llm.received[0][0][-1]["content"]

    assert "Mains libres" in asyncio.run(main({"hands_free": True}))
    assert "Mains libres" not in asyncio.run(main({"heard": "x"}))


def test_tools_of_a_kind_of_document_offered_while_one_is_open():
    """LibreOffice's Calc tools only while a spreadsheet is open (Nelson's doc_list_open, asked
    before each turn without starting it): told to the model when one opens during a request."""
    open_now: set[str] = set()

    def read(text):
        assert text == "2"  # what the probe answered
        return set(open_now)

    spec = dataclasses.replace(
        CALC,
        tool_kinds={"tableur": ["snapshot"]},
        kind_advice={"tableur": "Conseil du tableur."},
        kinds_probe=("add", {"a": 1, "b": 1}, read),
    )

    class Opening(SeeingLlm):
        async def chat(self, messages, tools, tool_choice="auto"):
            answer = await super().chat(messages, tools, tool_choice)
            open_now.add("tableur")  # the model opened a spreadsheet
            return answer

    first = Opening(reply("", ToolCall("1", "add", {"a": 2, "b": 3})), reply("Fini."))
    second = SeeingLlm(reply("Fini."))

    async def main():
        async with ToolHub([spec]) as hub:
            agent = Agent(first, hub)
            await agent.run("Calc Pro : ouvre le classeur", prompt="système")
            agent.llm = second
            await agent.run("Calc Pro : et maintenant ?", prompt="système")

    asyncio.run(main())
    assert "snapshot" not in first.offered[0] and "add" in first.offered[0]
    assert "snapshot" in first.offered[1]
    messages = first.received[1][0]
    assert "Conseil du tableur." not in messages[1]["content"]
    assert messages[-1] == {
        "role": "user",
        "content": "Document tableur ouvert dans calculette : outils ajoutés : snapshot. Conseil du tableur.",
    }
    assert "snapshot" in second.offered[0]  # still open at the next request: offered, advised at once
    assert "Conseil du tableur." in second.received[0][0][1]["content"]
