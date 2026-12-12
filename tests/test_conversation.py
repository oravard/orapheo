"""Recent exchanges given to the model, and forgotten after a while."""

import asyncio
import json
from types import SimpleNamespace

from aivoicecontrol.agent.agent import Action, Agent, AgentResult
from aivoicecontrol.agent.conversation import FORGOTTEN, Conversation, is_forget_request
from aivoicecontrol.agent.journal import ActionJournal
from aivoicecontrol.agent.llm import LlmError, LlmReply, ToolCall

SEARCH = Action(
    "search_files",
    {"name": "*.doc"},
    result="2 résultat(s) trouvé(s)\n~/Documents/rapport.doc  modifié hier\n~/Documents/vieux.doc",
    ok=True,
)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_exchanges_are_described_for_the_model():
    clock = Clock()
    conversation = Conversation(5, 600, clock=clock)
    conversation.add(AgentResult("quel est le dernier .doc ?", "C'est rapport.doc.", actions=[SEARCH]))
    clock.now += 125
    assert conversation.describe(conversation.recent()).splitlines()[1:] == [
        "[il y a 2 min] Demande : « quel est le dernier .doc ? »",
        '  Action : search_files {"name": "*.doc"} → 2 résultat(s) trouvé(s)'
        " | ~/Documents/rapport.doc  modifié hier | ~/Documents/vieux.doc",
        "  Réponse : « C'est rapport.doc. »",
    ]
    assert conversation.describe([]) == ""


def test_only_the_last_exchanges_are_kept():
    conversation = Conversation(2, 600, clock=Clock())
    for request in ("un", "deux", "trois"):
        conversation.add(AgentResult(request, "ok"))
    assert [e.request for e in conversation.recent()] == ["deux", "trois"]


def test_conversation_is_forgotten_after_a_pause():
    clock = Clock()
    conversation = Conversation(5, 600, clock=clock)
    conversation.add(AgentResult("un", "ok"))
    clock.now += 500
    conversation.add(AgentResult("deux", "ok"))
    clock.now += 500  # 1000 s after the first, but 500 s after the last one
    assert len(conversation.recent()) == 2
    clock.now += 101
    assert conversation.recent() == []


def test_long_results_and_failures():
    conversation = Conversation(5, 600, clock=Clock())
    conversation.add(AgentResult("rien", error="HTTP 429"))  # nothing happened: left out
    many = [Action("open_path", {"path": f"~/{i}"}, result="x" * 1000, ok=True) for i in range(6)]
    conversation.add(AgentResult("ouvre tout", error="Pas de réponse", actions=many))
    (exchange,) = conversation.recent()
    assert len(exchange.actions) == 5 and exchange.actions[-1] == "… et 2 autre(s) action(s)"
    assert exchange.actions[0].endswith(" […]") and len(exchange.actions[0]) < 400
    assert exchange.answer == "(pas de réponse : Pas de réponse)"


def test_disabled_conversation_remembers_nothing():
    conversation = Conversation(0)
    conversation.add(AgentResult("un", "ok"))
    assert conversation.recent() == []


def test_forget_requests():
    assert is_forget_request("Oublie tout.")
    assert is_forget_request("  nouvelle   conversation ! ")
    assert not is_forget_request("oublie le fichier rapport.doc")


# --- with the agent --------------------------------------------------------------------------


class Llm:
    """Answers each request with a fixed text; records the user messages it received."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.users = []

    async def chat(self, messages, tools, tool_choice="auto"):
        assert messages[0]["content"] == "système"  # the system prompt stays the same
        self.users.append(messages[1]["content"])
        if not self.replies:
            raise LlmError("no more replies")
        reply = self.replies.pop(0)
        if isinstance(reply, LlmReply):
            return reply
        return LlmReply(reply, [], "m", 0.1, {"role": "assistant", "content": reply})


class Hub:
    tools = ()

    def get(self, name):
        return None


def ask_all(agent, *requests):
    async def main():
        return [await agent.run(r, prompt="système") for r in requests]

    return asyncio.run(main())


def test_agent_gives_the_recent_exchanges_to_the_model(tmp_path):
    llm = Llm("C'est rapport.doc.", "Veux-tu ouvrir rapport.doc dans Writer ?", "D'accord.")
    journal = ActionJournal(tmp_path / "actions.jsonl")
    agent = Agent(llm, Hub(), conversation=Conversation(5, 600), journal=journal)
    results = ask_all(agent, "quel est le dernier .doc ?", "ouvre LibreOffice", "oui")
    assert llm.users[0] == "quel est le dernier .doc ?"
    assert "Demande : « quel est le dernier .doc ? »" in llm.users[1]
    assert llm.users[1].endswith("\n\nNouvelle demande : ouvre LibreOffice")
    assert llm.users[2].count("Demande :") == 2
    assert "Réponse : « Veux-tu ouvrir rapport.doc dans Writer ? »" in llm.users[2]
    assert [r.context for r in results] == [0, 1, 2]
    records = [json.loads(line) for line in journal.path.read_text(encoding="utf-8").splitlines()]
    assert [r.get("context") for r in records] == [None, 1, 2]


def test_forget_request_is_answered_without_the_model(tmp_path):
    llm = Llm("Bonjour.", "Re-bonjour.")
    journal = ActionJournal(tmp_path / "actions.jsonl")
    agent = Agent(llm, Hub(), conversation=Conversation(5, 600), journal=journal)
    results = ask_all(agent, "bonjour", "Oublie tout.", "bonjour")
    assert results[1].answer == FORGOTTEN and results[1].models == []
    assert llm.users == ["bonjour", "bonjour"]  # the model was called twice, without context
    assert results[2].context == 0
    assert len(journal.path.read_text(encoding="utf-8").splitlines()) == 3


def test_agent_without_conversation_treats_each_request_alone():
    llm = Llm("un", "deux")
    ask_all(Agent(llm, Hub()), "a", "b")
    assert llm.users == ["a", "b"]


def test_runner_forget():
    from aivoicecontrol.agent.runner import AgentRunner
    from aivoicecontrol.config import Config

    runner = AgentRunner(Config())
    runner.forget()  # no agent yet: nothing to do
    conversation = Conversation(5, 600)
    conversation.add(AgentResult("un", "ok"))
    runner.agent = SimpleNamespace(conversation=conversation)
    runner.forget()
    assert conversation.recent() == []


def test_tool_calls_are_remembered(tmp_path):
    class ToolHub(Hub):
        tools = ()

        def get(self, name):
            return SimpleNamespace(name=name, input_schema={}, server="files", risky=False)

        async def call(self, name, arguments, request=None):
            return SimpleNamespace(text="Ouvert : ~/Documents/rapport.doc", is_error=False)

    call = ToolCall("1", "open_path", {"path": "~/Documents/rapport.doc"})
    first = LlmReply("", [call], "m", 0.1, {"role": "assistant", "content": ""})
    llm = Llm(first, "C'est ouvert.", "Fermé ?")
    agent = Agent(llm, ToolHub(), conversation=Conversation(5, 600))
    ask_all(agent, "ouvre rapport.doc", "et maintenant ?")
    assert (
        '  Action : open_path {"path": "~/Documents/rapport.doc"} → Ouvert : ~/Documents/rapport.doc'
        in llm.users[2]
    )


def test_notices_of_a_task_replace_each_other():
    now = [0.0]
    c = Conversation(size=3, clock=lambda: now[0])
    c.add(AgentResult("Préviens-moi à chaque nouveau mail.", answer="C'est noté."))
    for minute in range(1, 6):  # a watch reporting every minute does not push the request out
        now[0] = minute * 60.0
        c.add_notice("tâche n° 1", f"Nouveau mail n° {minute}")
    request, notice = c.recent()
    assert request.request.startswith("Préviens") and notice.answer == "Nouveau mail n° 5"
    assert "il y a 5 min" in c.describe([request, notice])


def test_the_window_in_front_goes_with_the_request(tmp_path):
    llm = Llm("Fermé.", "C'est enregistré.")
    journal = ActionJournal(tmp_path / "actions.jsonl")
    agent = Agent(llm, Hub(), conversation=Conversation(5, 600), journal=journal)
    front = "Fenêtre au premier plan : firefox « Météo — Mozilla Firefox »."

    async def main():
        await agent.run("ferme ça", prompt="système", desktop=front)
        return await agent.run("enregistre", prompt="système", desktop=front)

    result = asyncio.run(main())
    first, second = llm.users
    assert first.startswith(front + " « ça »") and first.endswith("\n\nDemande : ferme ça")
    # after the recent exchanges, just before the request
    assert second.index("Demande : « ferme ça »") < second.index(front)
    assert second.endswith("\n\nNouvelle demande : enregistre")
    assert result.desktop == front
    records = [json.loads(line) for line in journal.path.read_text(encoding="utf-8").splitlines()]
    assert [r["desktop"] for r in records] == [front, front]
