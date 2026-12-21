import asyncio
import dataclasses
import json
import sys
from datetime import datetime
from pathlib import Path

import httpx
import pytest

from orapheo.agent.agent import Agent, standard_folders, system_prompt
from orapheo.agent.llm import LlmClient, LlmError, LlmReply, ToolCall
from orapheo.agent.permissions import Policy
from orapheo.agent.tools import ServerSpec, ToolHub, is_risky, server_specs
from orapheo.config import McpConfig, PermissionsConfig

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


def test_a_model_too_slow_to_answer_gives_way_to_the_next():
    # OpenRouter keeps a slow request alive: only a limit on the whole answer stops it
    async def handler(request):
        if json.loads(request.content)["model"] == "a":
            await asyncio.sleep(5)
        return completion({"content": "OK"}, "b")

    llm = llm_with(handler)
    llm.answer_timeout_s = 0.05
    reply = asyncio.run(llm.chat([{"role": "user", "content": "x"}], []))
    assert (reply.content, reply.model) == ("OK", "b")
    assert reply.failures == ["a: no answer within 0 s"]


def test_an_empty_answer_cut_at_the_length_limit_gives_way_to_the_next():
    # Nemotron reasoning up to 131 072 tokens, then nothing (18 December 2026)
    def handler(request):
        if json.loads(request.content)["model"] == "a":
            choice = {"message": {"content": ""}, "finish_reason": "length"}
            return httpx.Response(200, json={"model": "a", "choices": [choice]})
        return completion({"content": "OK"}, "b")

    reply = asyncio.run(llm_with(handler).chat([{"role": "user", "content": "x"}], []))
    assert (reply.content, reply.model) == ("OK", "b")
    assert reply.failures == ["a: cut short at its length limit, empty answer"]
    # a text cut short is still an answer
    cut = {"message": {"content": "Le circuit RC…"}, "finish_reason": "length"}
    kept = asyncio.run(llm_with(lambda r: httpx.Response(200, json={"choices": [cut]})).chat([], []))
    assert (kept.content, kept.model) == ("Le circuit RC…", "a")


def test_a_model_answering_404_is_not_asked_again_at_each_turn(monkeypatch):
    from orapheo.agent import llm as llm_module

    seen = []

    def handler(request):
        model = json.loads(request.content)["model"]
        seen.append(model)
        if model == "a":
            return httpx.Response(404, json={"error": {"message": "unavailable for free"}})
        if model == "b":
            return httpx.Response(429, json={"error": {"message": "busy"}})
        return completion({"content": "OK"}, "c")

    client = llm_with(handler, models=("a", "b", "c"))
    message = [{"role": "user", "content": "x"}]

    async def turns(n):
        return [await client.chat(message, []) for _ in range(n)]

    replies = asyncio.run(turns(2))
    assert seen == ["a", "b", "c", "b", "c"]  # 429 is passing: asked again; 404 set aside
    assert replies[1].failures == ["b: HTTP 429 busy"]
    now = llm_module.time.monotonic()
    monkeypatch.setattr(llm_module.time, "monotonic", lambda: now + llm_module.GONE_S)
    seen.clear()
    asyncio.run(turns(1))
    assert seen == ["a", "b", "c"]  # an hour later: tried again


def test_every_model_set_aside_they_are_all_tried_anyway():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content)["model"])
        return httpx.Response(404, json={"error": {"message": "gone"}})

    client = llm_with(handler)
    for _ in range(2):
        with pytest.raises(LlmError):
            asyncio.run(client.chat([{"role": "user", "content": "x"}], []))
    assert seen == ["a", "b", "a", "b"]


def test_llm_reply_counts_its_tokens():
    usage = {
        "prompt_tokens": 9800, "completion_tokens": 192, "cost": 0, "is_byok": False,
        "prompt_tokens_details": {"cached_tokens": 4000, "cache_write_tokens": 300},
        "completion_tokens_details": {"reasoning_tokens": 182},
    }  # fmt: skip
    tools = [{"type": "function", "function": {"name": n}} for n in ("a", "b", "c")]

    def handler(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}], "usage": usage})

    reply = asyncio.run(llm_with(handler).chat([{"role": "user", "content": "x"}], tools))
    assert reply.usage.as_record() == {
        "in": 9800,
        "out": 192,
        "cached": 4000,
        "written": 300,
        "reasoning": 182,
        "cost": 0.0,
        "tools": 3,
    }
    plain = asyncio.run(llm_with(lambda r: completion({"content": "OK"})).chat([], []))
    assert plain.usage is None  # an API that does not count (Ollama)


def test_cache_marks_for_anthropic_models():
    from orapheo.agent.llm import CACHE_MARK, with_cache_marks

    def marked(message):
        content = message["content"]
        return isinstance(content, list) and any(p.get("cache_control") == CACHE_MARK for p in content)

    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}}
    messages = [
        {"role": "system", "content": "consignes"},
        {"role": "user", "content": "demande"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "1"}, {"id": "2"}]},
        {"role": "tool", "tool_call_id": "1", "content": "résultat 1"},
        {"role": "tool", "tool_call_id": "2", "content": ""},
        {"role": "user", "content": [{"type": "text", "text": "Image rendue :"}, image]},
    ]
    sent = with_cache_marks(messages)
    # the last message (written for the next turn), the end of the previous turn (read back)
    assert [marked(m) for m in sent] == [False, True, False, False, False, True]
    assert sent[1]["content"] == [{"type": "text", "text": "demande", "cache_control": CACHE_MARK}]
    assert sent[5]["content"][1] == image  # on the text, not the image
    assert messages[1]["content"] == "demande" and not marked(messages[5])  # left as they were
    first = with_cache_marks(messages[:2])  # first turn: the request alone
    assert [marked(m) for m in first] == [False, True]
    empty = with_cache_marks(messages[:5])  # an empty answer is skipped
    assert [marked(m) for m in empty] == [False, True, False, True, False]

    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return completion({"content": "OK"})

    for model in ("anthropic/claude-haiku-5.5", "nvidia/nemotron:free"):
        asyncio.run(llm_with(handler, [model]).chat(messages[:2], []))
    assert marked(bodies[0]["messages"][1])
    assert bodies[1]["messages"][1]["content"] == "demande"  # the others cache by themselves


def test_llm_error_when_every_model_fails():
    llm = llm_with(lambda r: httpx.Response(503, text="down"))
    with pytest.raises(LlmError, match=r"a: HTTP 503.*b: HTTP 503"):
        asyncio.run(llm.chat([], []))


def test_european_servers_asked_for_where_a_model_has_some():
    from orapheo.agent.eu import EuLookup, applies

    looked_up = []

    def eu_handler(request):
        looked_up.append(request.url.path)
        assert "authorization" not in request.headers  # a public list: no key sent there
        if "haiku" in request.url.path:
            endpoints = [
                {"tag": "google-vertex/europe", "provider_name": "Google"},
                {"tag": "amazon-bedrock/eu-west-1", "provider_name": "Amazon Bedrock"},
            ]
            return httpx.Response(200, json={"data": {"endpoints": endpoints}})
        if "nemotron" in request.url.path:
            return httpx.Response(200, json={"data": {"endpoints": []}})
        return httpx.Response(503, text="down")

    bodies = []

    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        if body["model"] == "anthropic/claude-haiku-5.5" and len(bodies) == 1:
            # its European servers all down: OpenRouter's 404, not a withdrawn model
            return httpx.Response(404, json={"error": {"message": "No allowed providers are available"}})
        return completion({"content": "OK"}, body["model"])

    eu_client = httpx.AsyncClient(base_url="https://eu.test/v1", transport=httpx.MockTransport(eu_handler))
    llm = llm_with(handler, ["anthropic/claude-haiku-5.5", "nvidia/nemotron:free", "other/model"])
    llm._eu = EuLookup(eu_client)

    async def run():
        first = await llm.chat([{"role": "user", "content": "x"}], [])
        second = await llm.chat([{"role": "user", "content": "x"}], [])
        return first, second

    first, second = asyncio.run(run())
    europe = {"only": ["google-vertex/europe", "amazon-bedrock/eu-west-1"], "allow_fallbacks": False}
    assert bodies[0]["provider"] == europe
    assert "provider" not in bodies[1]  # no European server: used as before
    assert first.model == "nvidia/nemotron:free"
    assert not llm.set_aside("anthropic/claude-haiku-5.5")  # asked again at the next request
    assert second.model == "anthropic/claude-haiku-5.5" and bodies[2]["provider"] == europe
    assert looked_up == [
        "/v1/models/anthropic/claude-haiku-5.5/endpoints",
        "/v1/models/nvidia/nemotron:free/endpoints",
    ]  # once per model

    llm = llm_with(
        lambda r: (bodies.append(json.loads(r.content)), completion({"content": "OK"}))[1], ["other/model"]
    )
    llm._eu = EuLookup(eu_client)
    asyncio.run(llm.chat([], []))
    assert "provider" not in bodies[-1]  # list unavailable: used as usual, asked again later

    assert applies("https://openrouter.ai/api/v1", True)
    assert not applies("https://openrouter.ai/api/v1", False)
    assert not applies("http://localhost:11434/v1", True)  # Ollama


def test_european_servers_answer_read():
    from orapheo.agent.eu import servers

    endpoints = [{"tag": "mistral/eu", "provider_name": "Mistral"}, {"provider_name": "no tag"}]
    assert servers(httpx.Response(200, json={"data": {"endpoints": endpoints}})) == [
        ("mistral/eu", "Mistral")
    ]
    assert servers(httpx.Response(404, json={"error": {"message": "Not Found"}})) == []  # unknown model
    assert servers(httpx.Response(500, text="down")) is None
    assert servers(httpx.Response(200, text="<html>")) is None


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
    assert sorted(t.name for t in hub.tools) == [
        "add",
        "export_to",
        "make",
        "refuse",
        "search_files",
        "snapshot",
        "trash_path",
        "wipe",
    ]
    assert [t.risky for t in sorted(hub.tools, key=lambda t: t.name)] == [
        False,
        True,
        True,
        False,
        False,
        False,
        True,
        True,
    ]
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
    assert sorted(t["function"]["name"] for t in offered) == [
        "add",
        "plan_steps",
        "refuse",
        "search_files",
        "snapshot",
        "step_done",
    ]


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

    assert sorted(asyncio.run(main())) == [
        "add",
        "export_to",
        "make",
        "refuse",
        "search_files",
        "snapshot",
        "trash_path",
        "wipe",
    ]


def test_a_tool_named_like_another_servers_is_renamed():
    """WordCraft's « type_text » beside the dictation's: offered under its server's name."""
    other = ServerSpec("word craft", TEST_SERVER.command, TEST_SERVER.args)

    async def main():
        async with ToolHub([TEST_SERVER, other]) as hub:
            names = [t.name for t in hub.tools]
            return names, await hub.call("word_craft_add", {"a": 2, "b": 3}), hub.get("word_craft_add").server

    names, result, server = asyncio.run(main())
    assert names.count("add") == 1 and "word_craft_add" in names
    assert result.text == "5" and not result.is_error and server == "word craft"


# --- configuration and prompt ----------------------------------------------------------------


def test_server_specs(monkeypatch):
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-1")
    config = McpConfig(
        builtin=["web"],
        servers=[{"name": "x", "command": "npx", "args": ["srv"], "env": {"K": "v"}}, {"name": "bad"}],
    )
    web, other = server_specs(config)
    assert web.args == ["-m", "orapheo.mcp_servers.web"]
    assert web.env["WAYLAND_DISPLAY"] == "wayland-1"  # built-in: whole environment
    assert (other.command, other.args, other.env) == ("npx", ["srv"], {"K": "v"})


def test_configured_server_tools_chosen_and_declared_safe():
    """An advanced user trims a big server (GIMP: 80 tools) and marks what only reads."""
    config = McpConfig(
        builtin=[],
        servers=[
            {
                "name": "test",
                "command": TEST_SERVER.command,
                "args": TEST_SERVER.args,
                "tools": ["add", "wipe", "make"],
                "hidden_tools": ["make"],
                "safe_tools": ["wipe"],
            }
        ],
    )

    async def main():
        async with ToolHub(server_specs(config)) as hub:
            return {t.name: (t.risky, t.read_only) for t in hub.tools}

    # « add » says it only reads: not believed of a server the user added (agent/trust.py)
    assert asyncio.run(main()) == {"add": (True, False), "wipe": (False, True)}


def test_system_prompt_asks_brief_answers_after_actions():
    """An action that went well: « C'est fait. », no list of the changes; the unexpected told."""
    prompt = system_prompt(plan=True)
    assert "C'est fait" in prompt and "Ne décris pas ce que tu as modifié" in prompt
    assert "ne s'est pas passé comme prévu" in prompt
    assert "sans raconter les étapes réussies" in prompt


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


class FakeBrowser:
    """A browser window whose shown tab changes with the addresses opened or typed."""

    def __init__(self, monkeypatch, pages=None, activates=True):
        from orapheo.desktop import keys, page, wayland
        from orapheo.mcp_servers import web

        self.wayland = wayland
        self.pages = pages or {}
        self.windows: list = [wayland.Window("ed", "Notes — Éditeur", "gedit", {wayland.ACTIVATED})]
        self.opened: list[str] = []
        self.keys: list[str] = []
        self.activates = activates
        self.typed = ""
        monkeypatch.setattr(web, "_tab", None)
        monkeypatch.setattr(web, "open_with_desktop", self.open)
        monkeypatch.setattr(wayland, "list_windows", lambda: list(self.windows))
        monkeypatch.setattr(wayland, "activate", self.activate)
        monkeypatch.setattr(keys, "available", lambda: True)
        monkeypatch.setattr(keys, "press", self.press)
        monkeypatch.setattr(keys, "type_text", self.type_text)
        monkeypatch.setattr(page, "read_page", self.read_page)
        monkeypatch.setattr(web, "FOCUS_WAIT_S", 0.05)

    @staticmethod
    def title(url):
        from urllib.parse import parse_qs, urlparse

        query = parse_qs(urlparse(url).query).get("q")
        return f"{query[0]} at DuckDuckGo — Mozilla Firefox" if query else f"{url} — Mozilla Firefox"

    def browser(self):
        return next((w for w in self.windows if w.app_id == "firefox"), None)

    def focus(self, window):
        for w in self.windows:
            w.states.discard(self.wayland.ACTIVATED)
        window.states.add(self.wayland.ACTIVATED)

    def open(self, url):  # a new tab, in front
        self.opened.append(url)
        if (window := self.browser()) is None:
            window = self.wayland.Window("ff", "", "firefox", set())
            self.windows.append(window)
        window.title = self.title(url)
        self.focus(window)

    def activate(self, window_id):
        if self.activates:
            self.focus(next(w for w in self.windows if w.id == window_id))

    def press(self, keys):
        self.keys.append(keys)
        if keys == "Return":
            front = next(w for w in self.windows if w.active)
            front.title = self.title(self.typed)

    def type_text(self, text):
        self.keys.append(f"type:{text}")
        self.typed = text

    async def read_page(self, choose, max_chars=5000, controls_only=None):
        from orapheo.desktop.page import PageRead

        window = next((w for w in self.windows if choose(w)), None)
        if window is None or window.title not in self.pages:
            return None
        return PageRead(self.pages[window.title], window.id, window.title)


def ctx(request):
    from types import SimpleNamespace

    from orapheo.agent.tools import REQUEST_META

    return SimpleNamespace(request_context=SimpleNamespace(meta={REQUEST_META: request}))


def test_web_search_tool(monkeypatch):
    import asyncio

    from orapheo.mcp_servers import web

    lyon = "https://duckduckgo.com/?q=m%C3%A9t%C3%A9o+Lyon"
    b = FakeBrowser(monkeypatch)
    b.pages[b.title(lyon)] = "heading « Météo Lyon »\n  paragraph : Demain : 12 °C, averses"
    out = asyncio.run(web.web_search("  météo Lyon "))
    assert b.opened == [lyon]
    assert out == (
        "Recherche « météo Lyon » ouverte dans le navigateur (nouvel onglet). Page de résultats :\n"
        "heading « Météo Lyon »\n  paragraph : Demain : 12 °C, averses"
    )
    assert "la lire avec read_window" in asyncio.run(web.web_search("introuvable"))
    monkeypatch.setenv("ORAPHEO_DESKTOP", '{"read_windows": false}')
    assert asyncio.run(web.web_search("météo Lyon")) == (
        "Recherche « météo Lyon » ouverte dans le navigateur (nouvel onglet)."
    )
    with pytest.raises(Exception, match="vide"):
        asyncio.run(web.web_search(" "))


DDG_CHROME = """document web « météo Brest at DuckDuckGo » (focus)
  link « DuckDuckGo home »
    section : DuckDuckGo
  combo box « Faites une recherche privée » : météo Brest (modifiable)
  button « Recherche »
  button « Ouvrir le menu »
    section : Ouvrir le menu
  link « Images »
  list item « Plus »
    button « Plus »
      section : Plus
  list item « Search Assist »
  label « Filtrer par la région sélectionnée »
    toggle button « Filtrer par la région sélectionnée »
  button « Filtre parental : modérée »
    section : Filtre parental : modérée
"""
DDG_WEATHER = """  paragraph : Bruine
  list item « 00 H MostlyCloudy 10° »
    paragraph : 00 H
    paragraph : 10°
"""
DDG_RESULTS = """  list item « Loading... »
    section « Loading... »
      section : Recherche de sources…
  list item « Météo Brest demain : température, pluie et vent | MétéoMétéo.fr »
    link « Domaine de recherche meteometeo.fr »
    section : meteometeo.fr
    link « https://www.meteometeo.fr › brest › demain »
      section : https://www.meteometeo.fr › brest › demain
      link « Météo Brest demain : température, pluie et vent | MétéoMétéo.fr »
        section : Météo Brest demain : température, pluie et vent | MétéoMétéo.fr
    section : Demain à Brest : 11 °C, averses l'après-midi.
  button « Plus de résultats »"""


def test_search_results_without_the_engine_controls():
    from orapheo.mcp_servers.web import results_only

    assert results_only(DDG_CHROME + DDG_WEATHER + DDG_RESULTS) == (
        "document web « météo Brest at DuckDuckGo » (focus)\n"
        "  paragraph : Bruine\n"
        "  list item « 00 H MostlyCloudy 10° »\n"
        "  list item « Météo Brest demain : température, pluie et vent | MétéoMétéo.fr »\n"
        "    link « https://www.meteometeo.fr › brest › demain »\n"
        "    section : Demain à Brest : 11 °C, averses l'après-midi.\n"
        "  button « Plus de résultats »"
    )
    # results not reached (a long weather box): the controls before it are still left out
    assert results_only(DDG_CHROME + DDG_WEATHER.rstrip()).splitlines()[1:] == [
        "  paragraph : Bruine",
        "  list item « 00 H MostlyCloudy 10° »",
    ]
    # nothing but controls (another page, unknown layout): left as it is
    assert results_only(DDG_CHROME.rstrip()) == DDG_CHROME.rstrip()
    assert results_only("") == ""


def test_web_search_sends_the_results_only(monkeypatch):
    import asyncio

    from orapheo.mcp_servers import web

    b = FakeBrowser(monkeypatch)
    b.pages[b.title("https://duckduckgo.com/?q=m%C3%A9t%C3%A9o+Brest")] = DDG_CHROME + DDG_RESULTS
    out = asyncio.run(web.web_search("météo Brest"))
    assert "Demain à Brest : 11 °C" in out and "Filtre parental" not in out and "Loading" not in out


def test_the_pages_of_a_request_share_one_tab(monkeypatch):
    import asyncio

    from orapheo.mcp_servers import web

    b = FakeBrowser(monkeypatch)
    for query in ("DeepSeek gratuit", "DeepSeek API prix"):
        b.pages[b.title(web.search_url(query))] = f"résultats {query}"
    b.pages[b.title("https://api-docs.deepseek.com/pricing")] = "Tarifs"

    first = asyncio.run(web.web_search("DeepSeek gratuit", ctx("r1")))
    assert "(nouvel onglet)" in first and first.endswith("résultats DeepSeek gratuit")
    b.focus(b.windows[0])  # the user went back to their editor meanwhile
    second = asyncio.run(web.web_search("DeepSeek API prix", ctx("r1")))
    assert "(même onglet)" in second and second.endswith("résultats DeepSeek API prix")
    page = asyncio.run(web.open_url("api-docs.deepseek.com/pricing", ctx("r1")))  # https:// added
    assert page.endswith("Contenu :\nTarifs") and "(même onglet)" in page
    assert len(b.opened) == 1
    assert b.keys == [
        "ctrl+l", "BackSpace", "BackSpace", f"type:{web.search_url('DeepSeek API prix')}", "Delete", "Return",
        "ctrl+l", "BackSpace", "BackSpace", "type:https://api-docs.deepseek.com/pricing", "Delete", "Return",
    ]  # the search mode of a results page left first  # fmt: skip
    assert "(nouvel onglet)" in asyncio.run(web.web_search("DeepSeek gratuit", ctx("r2")))  # next request
    assert len(b.opened) == 2


def test_a_new_tab_when_the_request_tab_is_not_shown(monkeypatch):
    import asyncio

    from orapheo.mcp_servers import web

    b = FakeBrowser(monkeypatch)
    b.pages[b.title(web.search_url("météo Brest"))] = "Brest"
    b.pages[b.title(web.search_url("météo Lyon"))] = "Lyon"
    asyncio.run(web.web_search("météo Brest", ctx("r1")))
    b.browser().title = "Ma banque — Mozilla Firefox"  # the user went to another tab
    assert "(nouvel onglet)" in asyncio.run(web.web_search("météo Lyon", ctx("r1")))
    assert b.keys == [] and len(b.opened) == 2

    b2 = FakeBrowser(monkeypatch, b.pages, activates=False)  # the window does not come to the front
    asyncio.run(web.web_search("météo Brest", ctx("r3")))
    b2.focus(b2.windows[0])
    assert "(nouvel onglet)" in asyncio.run(web.web_search("météo Lyon", ctx("r3")))
    assert b2.keys == []

    b3 = FakeBrowser(monkeypatch, b.pages)  # no request (a scheduled task): always a new tab
    asyncio.run(web.web_search("météo Brest"))
    asyncio.run(web.web_search("météo Lyon"))
    assert len(b3.opened) == 2 and b3.keys == []


def test_an_address_is_opened_not_searched(monkeypatch):
    import asyncio

    from orapheo.mcp_servers import web

    b = FakeBrowser(monkeypatch)
    url = "https://mwm.ai/fr/apps/deepsync-multi-ai-assistant/6760448998"
    b.pages[b.title(url)] = "DeepSync"
    out = asyncio.run(web.web_search(url, ctx("r1")))  # the model gave a link as a search
    assert b.opened == [url] and out.startswith(f"Page {url} ouverte") and out.endswith("DeepSync")
    assert web.as_url("fr.wikipedia.org/wiki/Brest") == "https://fr.wikipedia.org/wiki/Brest"
    assert web.as_url("météo Brest") is None and web.as_url("file:///etc/passwd") is None
    with pytest.raises(Exception, match="adresse web invalide"):
        asyncio.run(web.open_url("javascript:alert(1)"))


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


def test_suspend_follows_the_model_level_unlike_a_shutdown():
    config = PermissionsConfig(models={"m": {"risky": "allow"}, "c": {"risky": "confirm"}})
    policy = Policy(config)
    suspend, poweroff = {"action": "suspend"}, {"action": "poweroff"}
    assert policy.rule("m", "power_action", "session", True, suspend) == ("allow", "risk")
    assert policy.rule("m", "power_action", "session", True, poweroff) == ("confirm", "global")
    assert policy.rule("m", "power_action", "session", True) == ("confirm", "global")  # unknown: asked
    assert policy.level("c", "power_action", "session", True, suspend) == "confirm"
    assert policy.level("x", "power_action", "session", True, suspend) == "deny"  # no profile
    config.tools["power_action"] = "deny"  # set by the user: kept for a suspend too
    assert policy.level("m", "power_action", "session", True, suspend) == "deny"


def test_rule_reason_names_the_setting():
    from orapheo.agent.permissions import rule_reason

    assert "Autorisations" in rule_reason("m", "wipe", "test", True, "risk")
    assert "à risque avec confirmation" in rule_reason("m", "wipe", "test", True, "risk")
    assert "non listés" in rule_reason("m", "wipe", "test", True, "default")
    assert "Éteindre" in rule_reason("m", "power_action", "session", True, "global")
    assert "toujours demandé" in rule_reason("m", "set_model", "settings", True, "global")


def test_stricter_fallbacks_are_named():
    from orapheo.agent.permissions import stricter_fallbacks

    config = PermissionsConfig(
        models={"a": {"risky": "allow"}, "b": {"risky": "confirm"}, "c": {"risky": "allow"}}
    )
    assert stricter_fallbacks(config, ["a", "b", "c", "d"]) == [
        ("b", "à risque : avec confirmation"),
        ("d", "à risque : interdit"),  # no profile
    ]
    assert stricter_fallbacks(config, ["b", "a"]) == []  # less restricted: nothing to say
    assert stricter_fallbacks(config, ["a"]) == []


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


def test_a_call_only_reading_by_its_arguments_not_confirmed():
    """A tool reading or writing by an argument (Nelson's « calc_search »: search or replace):
    the reading call is as safe as a safe tool, the other one still asked."""
    confirm, asked = confirming("yes")
    policy = Policy(PermissionsConfig(models={"m": {"risky": "confirm"}}))
    spec = dataclasses.replace(TEST_SERVER, reading_calls={"wipe": {"target": ["a"]}})

    async def main():
        async with ToolHub([spec]) as hub:
            agent = Agent(wipe_twice(), hub, policy=policy, confirm=confirm)
            return await agent.run("efface", prompt="système")

    result = asyncio.run(main())
    assert asked == [("m", "wipe", "b")]
    assert [(a.decision, a.ok) for a in result.actions] == [("auto", True), ("confirmed", True)]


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


class FallbackLlm(ScriptedLlm):
    """The first model ("main") failed: "m" answers."""

    models = ["main", "m"]

    def __init__(self, *replies, failures=("main: HTTP 404 unavailable for free",)):
        super().__init__(*replies)
        for r in self.replies:
            r.failures = list(failures)


def asking():
    asked = []

    async def confirm(action, tool):
        asked.append(action)
        return "yes"

    return confirm, asked


def test_confirmation_says_why_it_is_asked():
    confirm, asked = asking()
    policy = Policy(PermissionsConfig(models={"m": {"risky": "confirm"}}))
    run_agent(wipe_twice(), policy=policy, confirm=confirm)
    assert asked[0].why == "Le modèle m fait ses actions à risque avec confirmation (onglet Autorisations)."
    assert asked[0].for_session and not asked[0].fallback


def test_confirmation_asked_by_a_fallback_model_says_so():
    confirm, asked = asking()
    policy = Policy(PermissionsConfig(models={"main": {"risky": "allow"}, "m": {"risky": "confirm"}}))
    llm = FallbackLlm(*wipe_twice().replies)
    _, result, _ = run_agent(llm, policy=policy, confirm=confirm)
    assert asked[0].fallback == "main"
    assert asked[0].why.startswith(
        "Modèle de secours : le modèle principal main n'a pas répondu (retiré ou plus gratuit) ; lui "
        "l'aurait fait sans demander. Le modèle m fait ses actions à risque"
    )
    assert result.actions[0].why == asked[0].why  # in the journal too


def test_fallback_after_a_model_set_aside_says_why():
    confirm, asked = asking()
    policy = Policy(PermissionsConfig(models={"m": {"risky": "confirm"}}))
    llm = FallbackLlm(*wipe_twice().replies, failures=())
    llm.set_aside = lambda model: model == "main"  # answered 404 at a previous request
    run_agent(llm, policy=policy, confirm=confirm)
    assert "n'a pas répondu (retiré ou plus gratuit, mis de côté pour une heure)." in asked[0].why
    assert "lui l'aurait fait" not in asked[0].why  # main has no more rights


def test_null_words_in_optional_arguments_are_dropped():
    from orapheo.agent.agent import clean_arguments

    schema = {"properties": {"name": {}, "folder": {}, "ports": {}}, "required": ["name"]}
    assert clean_arguments({"name": "None", "folder": " None ", "ports": False}, schema) == {
        "name": "None",  # required: left to the tool
        "ports": False,
    }
    assert clean_arguments({"folder": "null"}, {}) == {}
    assert clean_arguments({"folder": "~/Nones"}, {}) == {"folder": "~/Nones"}


# --- requests taken back (hands-free catch-back) --------------------------------------------


def test_request_taken_back_before_a_tool_leaves_no_trace():
    from orapheo.agent.conversation import Conversation
    from orapheo.agent.ticket import RequestWithdrawn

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
    from orapheo.agent.ticket import RequestWithdrawn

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
    from orapheo.agent.conversation import Conversation
    from orapheo.agent.ticket import RequestWithdrawn, Ticket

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
    from orapheo.agent.ticket import RequestWithdrawn, Ticket

    ticket = Ticket()

    async def confirm(action, tool):
        ticket.cancel()  # « laisse tomber » while the question is asked
        return "no"

    policy = Policy(PermissionsConfig(models={"m": {"risky": "confirm"}}))
    with pytest.raises(RequestWithdrawn) as caught:
        run_agent(wipe_twice(), policy=policy, confirm=confirm, commit=ticket.commit)
    assert caught.value.args[0].actions == []


def test_a_search_through_the_whole_home_folder_is_asked_unless_said(monkeypatch, tmp_path):
    """The names found go to the model: only when the request says so, else asked, even for a
    model allowed everything (models give folder="~" of themselves)."""
    from orapheo.agent.journal import action_request

    monkeypatch.setenv("HOME", str(tmp_path))

    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # Path.home() on Windows
    free = Policy(PermissionsConfig(models={"m": {"risky": "allow"}}))
    asked = []

    async def confirm(action, tool):
        asked.append(action_request(action))
        return "no"

    def search(request, folder):
        llm = ScriptedLlm(
            reply("", ToolCall("1", "search_files", {"name": "*musée*", "folder": folder})), reply("ok")
        )
        return run_agent(llm, request=request, policy=free, confirm=confirm)[1].actions[0]

    refused = search("cherche le compte rendu du musée", "~")
    assert refused.decision == "refused" and not refused.ok
    assert asked == ["chercher « *musée* » dans tout le dossier personnel"]
    assert (
        search("cherche le compte rendu du musée", str(tmp_path)).decision == "refused"
    )  # the same, written out
    assert search("cherche-le dans tout mon dossier personnel", "~").decision == "auto"
    assert search("cherche partout le compte rendu", "~").decision == "auto"
    assert search("cherche le compte rendu du musée", "~/Documents").decision == "auto"
    assert search("cherche l'Homère", "~").decision == "refused"  # « home » as a word only
    assert len(asked) == 3


def test_home_hidden_from_and_given_to_outside_servers(monkeypatch, tmp_path):
    """GIMP answers with full paths (the user name), and takes none written with « ~ »."""
    from orapheo.agent.tools import home_as_tilde, with_full_home

    home = "/home/jdupont"
    text = "Exporté : /home/jdupont/Téléchargements/a.jpg, /home/jdupont, /home/jdupont2/x"
    assert home_as_tilde(text, home) == "Exporté : ~/Téléchargements/a.jpg, ~, /home/jdupont2/x"
    windows = "C:\\Users\\loulo"
    assert home_as_tilde('{"p": "C:\\\\Users\\\\loulo\\\\Documents"} C:/Users/loulo/x', windows) == (
        '{"p": "~\\\\Documents"} ~/x'
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    assert with_full_home({"a": ["~/Images", {"b": "~"}], "c": "texte ~/"}) == {
        "a": [f"{tmp_path}/Images", {"b": str(tmp_path)}],
        "c": "texte ~/",
    }
    assert ServerSpec("gimp", "uvx", ["gimp3-mcp"]).outside
    assert not ServerSpec("web", sys.executable, ["-m", "orapheo.mcp_servers.web"]).outside


# --- images rendered by tools (GIMP's snapshot) ------------------------------------------------


def test_images_sent_only_to_models_that_see_them():
    """The fallback model sees no images: it gets a line instead (its request would fail)."""
    sent, lists = {}, []

    def handler(request):
        if request.url.path.endswith("/models"):
            lists.append(1)
            data = [
                {"id": "a", "architecture": {"input_modalities": ["text", "image"]}},
                {"id": "b", "architecture": {"input_modalities": ["text"]}},
            ]
            return httpx.Response(200, json={"data": data})
        body = json.loads(request.content)
        sent.setdefault(body["model"], body["messages"][-1]["content"])
        if body["model"] == "a":
            return httpx.Response(429, json={"error": {"message": "busy"}})
        return completion({"content": "ok"}, "b")

    llm = llm_with(handler)
    image = [{"type": "text", "text": "Image :"}, {"type": "image_url", "image_url": {"url": "data:x"}}]
    asyncio.run(llm.chat([{"role": "user", "content": image}], []))
    asyncio.run(llm.chat([{"role": "user", "content": "sans image"}], []))
    assert sent["a"][1]["type"] == "image_url"
    assert sent["b"][1]["type"] == "text" and "ne voit pas les images" in sent["b"][1]["text"]
    assert lists == [1]  # asked once, and not for messages without images


def test_only_the_last_images_kept():
    from orapheo.agent.agent import IMAGE_REMOVED, add_images

    messages = [{"role": "user", "content": "voir"}]
    for n in range(3):
        add_images(messages, [("snapshot", "image/png", f"d{n}")])
    urls = [p.get("image_url", {}).get("url") or p["text"] for m in messages[1:] for p in m["content"]]
    assert urls == [
        "Image rendue par snapshot :",
        IMAGE_REMOVED,
        "Image rendue par snapshot :",
        "data:image/png;base64,d1",
        "Image rendue par snapshot :",
        "data:image/png;base64,d2",
    ]


def test_tool_image_follows_the_tools_answers():
    llm = ScriptedLlm(reply("", ToolCall("1", "snapshot", {})), reply("Je vois l'image."))
    hub, result, events = run_agent(llm)
    messages = llm.received[1][0]
    assert messages[-2]["role"] == "tool" and "jointe au message suivant" in messages[-2]["content"]
    assert messages[-1]["role"] == "user" and messages[-1]["content"][1]["image_url"]["url"].startswith(
        "data:image/png;base64,"
    )
    from orapheo.agent.journal import to_record

    assert "base64" not in json.dumps(to_record(result))  # never in the journal
