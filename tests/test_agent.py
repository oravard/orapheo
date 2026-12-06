import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path

import httpx
import pytest

from aivoicecontrol.agent.agent import Agent, standard_folders, system_prompt
from aivoicecontrol.agent.llm import LlmClient, LlmError, LlmReply, ToolCall
from aivoicecontrol.agent.permissions import Policy
from aivoicecontrol.agent.tools import ServerSpec, ToolHub, is_risky, server_specs
from aivoicecontrol.config import McpConfig, PermissionsConfig

TEST_SERVER = ServerSpec("test", sys.executable, [str(Path(__file__).with_name("mcp_test_server.py"))])


# --- LLM client -------------------------------------------------------------------------


def llm_with(handler, models=("a", "b")):
    client = httpx.AsyncClient(base_url="https://llm.test/v1", transport=httpx.MockTransport(handler))
    return LlmClient(base_url="", api_key="k", models=list(models), client=client)


def completion(message, model="a"):
    return httpx.Response(200, json={"model": model, "choices": [{"message": message}]})


def test_llm_falls_back_to_the_next_model():
    seen = []

    def handler(request):
        body = json.loads(request.content)
        seen.append(body["model"])
        if body["model"] == "a":
            return httpx.Response(429, json={"error": {"message": "Provider returned error"}})
        return completion({"content": " Bonjour "}, "b")

    reply = asyncio.run(llm_with(handler).chat([{"role": "user", "content": "x"}], []))
    assert seen == ["a", "b"]
    assert (reply.content, reply.model) == ("Bonjour", "b")
    assert reply.failures == ["a: HTTP 429 Provider returned error"]


def test_llm_error_when_every_model_fails():
    llm = llm_with(lambda r: httpx.Response(503, text="down"))
    with pytest.raises(LlmError, match=r"a: HTTP 503.*b: HTTP 503"):
        asyncio.run(llm.chat([], []))


def test_llm_bad_key_stops_at_once():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(401, json={"error": {"message": "No auth"}})

    with pytest.raises(LlmError, match="key"):
        asyncio.run(llm_with(handler).chat([], []))
    assert len(calls) == 1


def test_llm_parses_tool_calls():
    message = {
        "content": None,
        "tool_calls": [
            {"id": "c1", "function": {"name": "add", "arguments": '{"a": 1, "b": 2}'}},
            {"id": "c2", "function": {"name": "add", "arguments": "{broken"}},
        ],
    }
    reply = asyncio.run(llm_with(lambda r: completion(message)).chat([], [{"type": "function"}]))
    assert reply.tool_calls[0] == ToolCall("c1", "add", {"a": 1, "b": 2}, '{"a": 1, "b": 2}')
    assert reply.tool_calls[1].arguments is None
    assert reply.message["tool_calls"][1]["function"]["arguments"] == "{broken"


def test_llm_sends_tools_only_when_there_are_some():
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return completion({"content": "ok"})

    llm = llm_with(handler)
    asyncio.run(llm.chat([], []))
    asyncio.run(llm.chat([], [{"type": "function", "function": {"name": "t"}}]))
    assert "tools" not in bodies[0] and bodies[1]["tool_choice"] == "auto"


# --- agent loop with a real MCP server ------------------------------------------------------


class ScriptedLlm:
    """Replies given in advance; records the messages it received."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.received = []

    async def chat(self, messages, tools, tool_choice="auto"):
        self.received.append((list(messages), tools, tool_choice))
        if not self.replies:
            raise LlmError("no more replies")
        return self.replies.pop(0)


def reply(content="", *calls):
    message = {"role": "assistant", "content": content}
    return LlmReply(content, list(calls), "m", 0.1, message)


def run_agent(llm, request="calcule", max_turns=6, commit=lambda: True, **agent_options):
    async def main():
        async with ToolHub([TEST_SERVER]) as hub:
            events = []
            agent = Agent(llm, hub, max_turns=max_turns, **agent_options)
            result = await agent.run(
                request, on_event=lambda kind, action: events.append(kind), prompt="système", commit=commit
            )
            return hub, result, events

    return asyncio.run(main())


def test_agent_calls_tools_then_answers():
    llm = ScriptedLlm(
        reply("", ToolCall("1", "add", {"a": 2, "b": 3}), ToolCall("2", "refuse", {"reason": "non"})),
        reply("Ça fait 5."),
    )
    hub, result, events = run_agent(llm)
    assert sorted(t.name for t in hub.tools) == ["add", "refuse", "wipe"]
    assert [t.risky for t in sorted(hub.tools, key=lambda t: t.name)] == [False, False, True]
    assert result.answer == "Ça fait 5." and not result.error
    assert [(a.tool, a.ok, a.result) for a in result.actions] == [
        ("add", True, "5"),
        ("refuse", False, "Error executing tool refuse: non"),
    ]
    assert events == ["tool", "result", "tool", "result"]
    second_call = llm.received[1][0]
    assert [m["role"] for m in second_call] == ["system", "user", "assistant", "tool", "tool"]
    assert second_call[3] == {"role": "tool", "tool_call_id": "1", "content": "5"}
    offered = llm.received[0][1]("m")  # tools offered per model: the risky one is denied without profile
    assert sorted(t["function"]["name"] for t in offered) == ["add", "refuse"]


def test_agent_records_model_fallbacks():
    first = reply("", ToolCall("1", "add", {"a": 1, "b": 1}))
    first.failures = ["a: HTTP 429 saturé"]
    last = reply("2")
    last.failures = ["a: HTTP 429 saturé", "b: ReadTimeout"]
    _hub, result, _events = run_agent(ScriptedLlm(first, last))
    assert result.fallbacks == ["a: HTTP 429 saturé", "b: ReadTimeout"]
    assert result.llm_s == [0.1, 0.1]


def test_agent_reports_bad_calls_to_the_model():
    llm = ScriptedLlm(
        reply("", ToolCall("1", "delete_everything", {}), ToolCall("2", "add", None, "{oops")),
        reply("Désolé."),
    )
    _, result, _ = run_agent(llm)
    assert [a.ok for a in result.actions] == [False, False]
    assert "inconnu" in result.actions[0].result and "invalides" in result.actions[1].result


def test_agent_must_conclude_on_the_last_turn():
    llm = ScriptedLlm(
        reply("", ToolCall("1", "add", {"a": 1, "b": 0})),
        reply("", ToolCall("2", "add", {"a": 2, "b": 0})),
        reply("Rien trouvé.", ToolCall("3", "add", {"a": 3, "b": 0})),  # call ignored on the last turn
    )
    _, result, _ = run_agent(llm, max_turns=3)
    assert result.turns == 3 and len(result.actions) == 2
    assert result.answer == "Rien trouvé." and not result.error
    assert [choice for _, _, choice in llm.received] == ["auto", "auto", "none"]
    assert "Limite d'actions" in llm.received[2][0][-1]["content"]


def test_agent_without_final_answer_reports_an_error():
    llm = ScriptedLlm(reply("", ToolCall("1", "add", {"a": 1, "b": 0})), reply(""))
    _, result, _ = run_agent(llm, max_turns=2)
    assert result.answer == "" and "Pas de réponse" in result.error


def test_agent_llm_failure_is_reported():
    _, result, _ = run_agent(ScriptedLlm())
    assert result.error == "no more replies"


def test_unavailable_server_is_skipped():
    broken = ServerSpec("broken", sys.executable, ["-c", "raise SystemExit(1)"])

    async def main():
        async with ToolHub([broken, TEST_SERVER]) as hub:
            return [t.name for t in hub.tools]

    assert sorted(asyncio.run(main())) == ["add", "refuse", "wipe"]


# --- configuration and prompt ----------------------------------------------------------------


def test_server_specs(monkeypatch):
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-1")
    config = McpConfig(
        builtin=["web"],
        servers=[{"name": "x", "command": "npx", "args": ["srv"], "env": {"K": "v"}}, {"name": "bad"}],
    )
    web, other = server_specs(config)
    assert web.args == ["-m", "aivoicecontrol.mcp_servers.web"]
    assert web.env["WAYLAND_DISPLAY"] == "wayland-1"  # built-in: whole environment
    assert (other.command, other.args, other.env) == ("npx", ["srv"], {"K": "v"})


def test_system_prompt_hides_the_user_name(tmp_path, monkeypatch):
    home = tmp_path / "jdupont"
    for name in ("Documents", "Téléchargements", "secret-projet"):
        (home / name).mkdir(parents=True)
    (tmp_path / "cfg").mkdir()
    (tmp_path / "cfg" / "user-dirs.dirs").write_text(
        'XDG_DOCUMENTS_DIR="$HOME/Documents"\nXDG_DOWNLOAD_DIR="$HOME/Téléchargements"\n'
        'XDG_MUSIC_DIR="$HOME/"\nXDG_VIDEOS_DIR="$HOME/Vidéos"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    assert standard_folders(home) == ["Documents", "Téléchargements"]
    prompt = system_prompt(datetime(2026, 12, 3, 9, 5), home)
    assert "jeudi 3 décembre 2026, 09:05" in prompt
    assert "Documents, Téléchargements" in prompt
    assert "jdupont" not in prompt and "secret" not in prompt
    assert "read_window" not in prompt  # the screen rule only when windows can be read
    assert "lis-la avec read_window" in system_prompt(home=home, screen=True)


def test_web_search_tool(monkeypatch):
    import asyncio

    from aivoicecontrol.desktop import page
    from aivoicecontrol.mcp_servers import web

    opened = []
    monkeypatch.setattr(web, "open_with_desktop", opened.append)
    pages = {"météo Lyon": "heading « Météo Lyon »\n  paragraph : Demain : 12 °C, averses"}

    async def read(query):
        return pages.get(query)

    monkeypatch.setattr(page, "read_search_page", read)
    out = asyncio.run(web.web_search("  météo Lyon "))
    assert opened == ["https://duckduckgo.com/?q=m%C3%A9t%C3%A9o+Lyon"]
    assert out.endswith("Page de résultats :\nheading « Météo Lyon »\n  paragraph : Demain : 12 °C, averses")
    assert "la lire avec read_window" in asyncio.run(web.web_search("introuvable"))
    monkeypatch.setenv("AIVC_DESKTOP", '{"read_windows": false}')
    assert asyncio.run(web.web_search("météo Lyon")) == "Recherche « météo Lyon » ouverte dans le navigateur."
    with pytest.raises(Exception, match="vide"):
        asyncio.run(web.web_search(" "))


# --- permissions ------------------------------------------------------------------------


def test_policy_resolution_order():
    config = PermissionsConfig(
        models={
            "vendor/model": {
                "risky": "confirm",
                "categories": {"files": "deny"},
                "tools": {"open_path": "allow"},
            },
            "nvidia/*": {"safe": "confirm"},
            "bad/model": {"risky": "maybe"},
        }
    )
    policy = Policy(config)
    assert policy.level("vendor/model", "open_path", "files", False) == "allow"  # tool
    assert policy.level("vendor/model", "search_files", "files", False) == "deny"  # category
    assert policy.level("vendor/model", "trash", "other", True) == "confirm"  # model's risky level
    assert policy.level("vendor/model", "web_search", "web", False) == "allow"  # global safe
    assert policy.level("nvidia/anything:free", "x", "y", False) == "confirm"  # pattern
    assert policy.level("unknown/model", "trash", "files", True) == "deny"  # no profile: risky denied
    assert policy.level("bad/model", "trash", "files", True) == "deny"  # invalid value ignored


def test_default_models_confirm_risky_tools():
    policy = Policy(PermissionsConfig())
    assert policy.level("nvidia/nemotron-3.5-lightning:free", "trash_path", "files", True) == "confirm"
    assert policy.level("nvidia/nemotron-3.5-lightning:free", "launch_app", "apps", False) == "allow"


def test_is_risky():
    from mcp.types import ToolAnnotations

    assert is_risky(None)
    assert is_risky(ToolAnnotations())
    assert is_risky(ToolAnnotations(destructive_hint=True))
    assert not is_risky(ToolAnnotations(read_only_hint=True))
    assert not is_risky(ToolAnnotations(destructive_hint=False))


def wipe_twice():
    return ScriptedLlm(
        reply("", ToolCall("1", "wipe", {"target": "a"}), ToolCall("2", "wipe", {"target": "b"})),
        reply("Fini."),
    )


def confirming(*answers):
    asked = []

    async def confirm(action, tool):
        asked.append((action.model, tool.name, action.arguments["target"]))
        return answers[len(asked) - 1]

    return confirm, asked


def test_risky_call_denied_without_profile():
    _, result, _ = run_agent(wipe_twice())
    assert [(a.decision, a.ok) for a in result.actions] == [("denied", False)] * 2
    assert "pas autorisé" in result.actions[0].result


def test_confirmation_yes_and_no():
    confirm, asked = confirming("yes", "no")
    policy = Policy(PermissionsConfig(models={"m": {"risky": "confirm"}}))
    _, result, _ = run_agent(wipe_twice(), policy=policy, confirm=confirm)
    assert asked == [("m", "wipe", "a"), ("m", "wipe", "b")]
    assert [(a.decision, a.ok, a.result) for a in result.actions] == [
        ("confirmed", True, "a effacé"),
        ("refused", False, "Action refusée par l'utilisateur. Ne pas réessayer ; le lui dire."),
    ]


def test_confirmation_for_the_session():
    confirm, asked = confirming("session")
    policy = Policy(PermissionsConfig(models={"m": {"risky": "confirm"}}))
    _, result, _ = run_agent(wipe_twice(), policy=policy, confirm=confirm)
    assert len(asked) == 1  # not asked again for the same model and tool
    assert [a.decision for a in result.actions] == ["session", "session"]
    assert all(a.ok for a in result.actions)


def test_confirmation_needed_but_impossible_is_a_refusal():
    policy = Policy(PermissionsConfig(models={"m": {"risky": "confirm"}}))
    _, result, _ = run_agent(wipe_twice(), policy=policy)
    assert [a.decision for a in result.actions] == ["refused", "refused"]


def test_null_words_in_optional_arguments_are_dropped():
    from aivoicecontrol.agent.agent import clean_arguments

    schema = {"properties": {"name": {}, "folder": {}, "ports": {}}, "required": ["name"]}
    assert clean_arguments({"name": "None", "folder": " None ", "ports": False}, schema) == {
        "name": "None",  # required: left to the tool
        "ports": False,
    }
    assert clean_arguments({"folder": "null"}, {}) == {}
    assert clean_arguments({"folder": "~/Nones"}, {}) == {"folder": "~/Nones"}


# --- requests taken back (hands-free catch-back) --------------------------------------------


def test_request_taken_back_before_a_tool_leaves_no_trace():
    from aivoicecontrol.agent.conversation import Conversation
    from aivoicecontrol.agent.ticket import RequestWithdrawn

    llm = ScriptedLlm(reply("", ToolCall("1", "add", {"a": 2, "b": 3})), reply("5"))
    conversation = Conversation(size=3)

    async def main():
        async with ToolHub([TEST_SERVER]) as hub:
            events = []
            agent = Agent(llm, hub, conversation=conversation)
            with pytest.raises(RequestWithdrawn):
                await agent.run("calcule", on_event=lambda k, a: events.append(k), commit=lambda: False)
            return events

    assert asyncio.run(main()) == []  # no tool called
    assert conversation.recent() == []


def test_request_taken_back_stops_waiting_for_the_model():
    from aivoicecontrol.agent.ticket import RequestWithdrawn

    class SlowLlm:
        cancelled = False

        async def chat(self, messages, tools, tool_choice="auto"):
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                SlowLlm.cancelled = True
                raise

    async def main():
        async with ToolHub([]) as hub:
            agent = Agent(SlowLlm(), hub)
            withdrawn = asyncio.Event()
            asyncio.get_running_loop().call_later(0.05, withdrawn.set)
            with pytest.raises(RequestWithdrawn):
                await asyncio.wait_for(
                    agent.run("calcule", commit=lambda: not withdrawn.is_set(), withdrawn=withdrawn), 5
                )
            await asyncio.sleep(0)

    asyncio.run(main())
    assert SlowLlm.cancelled


def test_request_cancelled_between_two_tools_keeps_what_was_done():
    """« Laisse tomber » after a first tool call: the second is not called; the first stays in
    the conversation and the journal."""
    from aivoicecontrol.agent.conversation import Conversation
    from aivoicecontrol.agent.ticket import RequestWithdrawn, Ticket

    llm = ScriptedLlm(
        reply("", ToolCall("1", "add", {"a": 2, "b": 3}), ToolCall("2", "add", {"a": 1, "b": 1}))
    )
    conversation, recorded, ticket = Conversation(size=3), [], Ticket()

    def on_event(kind, action):
        if kind == "result":
            ticket.cancel()  # the user speaks while the first tool runs

    async def main():
        async with ToolHub([TEST_SERVER]) as hub:
            agent = Agent(llm, hub, conversation=conversation)
            agent.journal = type("J", (), {"record": lambda self, r: recorded.append(r)})()
            with pytest.raises(RequestWithdrawn) as caught:
                await agent.run("calcule", on_event=on_event, commit=ticket.commit)
            return caught.value.args[0]

    result = asyncio.run(main())
    assert [(a.tool, a.result) for a in result.actions] == [("add", "5")]  # only the first
    assert recorded == [result] and "annulée" in result.error
    assert len(conversation.recent()) == 1


def test_request_cancelled_during_a_confirmation_calls_nothing():
    from aivoicecontrol.agent.ticket import RequestWithdrawn, Ticket

    ticket = Ticket()

    async def confirm(action, tool):
        ticket.cancel()  # « laisse tomber » while the question is asked
        return "no"

    policy = Policy(PermissionsConfig(models={"m": {"risky": "confirm"}}))
    with pytest.raises(RequestWithdrawn) as caught:
        run_agent(wipe_twice(), policy=policy, confirm=confirm, commit=ticket.commit)
    assert caught.value.args[0].actions == []
