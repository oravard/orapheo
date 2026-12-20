"""Chat client for any OpenAI-compatible ``/chat/completions`` API with tool calling.

Works with OpenRouter (default), Ollama, Groq, OpenAI… Models are tried in order: when one
is saturated (429), failing (5xx, timeout) or refuses the request, the next one answers.
Free models come and go, hence the list.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from orapheo.agent.eu import EuLookup, provider_field

log = logging.getLogger(__name__)


class LlmError(RuntimeError):
    """No model could answer (bad key, every model unavailable…)."""


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] | None  # None: the model produced invalid JSON
    raw_arguments: str = ""


@dataclass
class Usage:
    """What a turn cost, as the API reports it (OpenRouter, OpenAI, Groq…; Ollama may not)."""

    prompt: int = 0  # tokens sent: instructions, history, tool definitions
    completion: int = 0  # tokens produced, reasoning included
    cached: int = 0  # of the prompt, read from the provider's cache
    written: int = 0  # of the prompt, written to the provider's cache (Anthropic: billed 1.25×)
    reasoning: int = 0  # of the completion, the model's hidden reasoning
    cost: float | None = None  # in the account's currency (OpenRouter: US dollars); None: not given
    tools: int = 0  # tool definitions sent with the turn

    def as_record(self) -> dict[str, Any]:
        record = {"in": self.prompt, "out": self.completion}
        if self.cached:
            record["cached"] = self.cached
        if self.written:
            record["written"] = self.written
        if self.reasoning:
            record["reasoning"] = self.reasoning
        if self.cost is not None:
            record["cost"] = self.cost
        record["tools"] = self.tools
        return record


@dataclass
class LlmReply:
    content: str
    tool_calls: list[ToolCall]
    model: str
    latency_s: float
    message: dict[str, Any] = field(default_factory=dict)  # assistant message, to send back as history
    failures: list[str] = field(default_factory=list)  # models tried before this one, and why they failed
    usage: Usage | None = None  # None: the API did not say


GONE_S = 3600.0  # a model answering 404 is set aside this long
# A whole answer, reasoning included. httpx's timeout only counts the silence between two
# pieces received, and OpenRouter keeps a slow request alive with blank lines: a model
# reasoning in a loop up to its token limit was waited for 1 202 s (18 December 2026).
ANSWER_TIMEOUT_S = 90.0


class LlmClient:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None,
        models: list[str],
        timeout_s: float = 30.0,
        answer_timeout_s: float = ANSWER_TIMEOUT_S,
        client: httpx.AsyncClient | None = None,
        eu: EuLookup | None = None,
    ) -> None:
        if not models:
            raise LlmError("No language model configured ([llm] models)")
        self.models = list(models)
        self._eu = eu  # European servers asked for, where a model has some (agent/eu.py)
        self.answer_timeout_s = answer_timeout_s
        headers = {"X-Title": "Orapheo"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self._client = client or httpx.AsyncClient(base_url=base_url, headers=headers, timeout=timeout_s)
        self._vision: dict[str, bool] | None = None  # model id -> takes images (asked once)
        # model id -> when it answered 404 (withdrawn, no longer free): not asked again for
        # GONE_S, rather than at each turn of each request
        self._gone: dict[str, float] = {}

    async def accepts_images(self, model: str) -> bool:
        """Whether ``model`` takes images, from the service's model list (OpenRouter's
        ``architecture.input_modalities``), asked once; unknown: no."""
        if self._vision is None:
            self._vision = {}
            try:
                resp = await self._client.get("/models", timeout=10.0)
                for entry in _json(resp).get("data", []) if resp.status_code == 200 else []:
                    modalities = (entry.get("architecture") or {}).get("input_modalities") or []
                    self._vision[str(entry.get("id"))] = "image" in modalities
            except (httpx.HTTPError, AttributeError, LlmError) as exc:
                log.warning("Model list unavailable, images not sent: %s", exc)
        return self._vision.get(model, False)

    def set_aside(self, model: str) -> bool:
        """Whether ``model`` answered 404 within the hour: not asked at the moment."""
        return time.monotonic() - self._gone.get(model, -GONE_S) < GONE_S

    async def aclose(self) -> None:
        await self._client.aclose()
        if self._eu is not None:
            await self._eu.aclose()

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | Callable[[str], list[dict[str, Any]]],
        *,
        tool_choice: str = "auto",
        extra: dict[str, Any] | None = None,
    ) -> LlmReply:
        """One completion. ``tools`` are in OpenAI function format, or a function giving the tools
        offered to a given model (permissions differ between models). ``tool_choice="none"``
        forbids calls. ``extra``: more fields for the request's body (OpenRouter's
        ``reasoning``). The reply's ``model`` is the configured id of the model that answered."""
        failures = []
        images = has_images(messages)
        now = time.monotonic()
        models = [m for m in self.models if now - self._gone.get(m, -GONE_S) >= GONE_S] or self.models
        for model in models:
            sent = messages
            if images and not await self.accepts_images(model):
                sent = without_images(messages)
            if caches_on_request(model):
                sent = with_cache_marks(sent)
            body: dict[str, Any] = {"model": model, "messages": sent, "temperature": 0, **(extra or {})}
            if self._eu is not None and (eu_tags := await self._eu.tags(model)):
                body["provider"] = provider_field(eu_tags)
            offered = tools(model) if callable(tools) else tools
            if offered:
                body["tools"] = offered
                body["tool_choice"] = tool_choice
            t = time.perf_counter()
            try:
                resp = await asyncio.wait_for(
                    self._client.post("/chat/completions", json=body), self.answer_timeout_s
                )
            except TimeoutError:
                failures.append(f"{model}: no answer within {self.answer_timeout_s:.0f} s")
                log.warning(
                    "LLM %s gave no answer within %.0f s, trying the next model",
                    model,
                    self.answer_timeout_s,
                )
                continue
            except httpx.HTTPError as exc:
                failures.append(f"{model}: {type(exc).__name__}")
                log.warning("LLM %s unreachable (%s), trying the next model", model, exc)
                continue
            latency = time.perf_counter() - t
            if resp.status_code in (401, 403):
                raise LlmError(f"LLM API rejected the key (HTTP {resp.status_code})")
            data = _json(resp)
            error = data.get("error") if isinstance(data, dict) else None
            if resp.status_code != 200 or error or not data.get("choices"):
                detail = (error or {}).get("message") if isinstance(error, dict) else error
                failures.append(f"{model}: HTTP {resp.status_code} {detail or resp.text[:120]}")
                # with its European servers only, a 404 may just say none of them is up
                gone = resp.status_code == 404 and "provider" not in body
                if gone:
                    self._gone[model] = time.monotonic()
                log.warning(
                    "LLM %s failed (HTTP %s: %s), trying the next model%s",
                    model,
                    resp.status_code,
                    detail,
                    f" (not asked again for {GONE_S / 60:.0f} min)" if gone else "",
                )
                continue
            self._gone.pop(model, None)
            reply = _parse_reply(data, model, latency)
            if not reply.content and not reply.tool_calls and _cut_short(data):
                # reasoned up to its token limit without saying or doing anything
                failures.append(f"{model}: cut short at its length limit, empty answer")
                log.warning(
                    "LLM %s stopped at its length limit with an empty answer (%.0f s), trying the next model",
                    model,
                    latency,
                )
                continue
            reply.failures = failures
            if reply.usage is not None:
                reply.usage.tools = len(offered or [])
            return reply
        raise LlmError("No language model answered: " + "; ".join(failures))


IMAGE_NOT_SEEN = (
    "[image non transmise : ce modèle ne voit pas les images ; juge avec les outils de mesure, "
    "ou demande à l'utilisateur ce qu'il voit]"
)


def has_images(messages: list[dict[str, Any]]) -> bool:
    return any(
        isinstance(m.get("content"), list) and any(p.get("type") == "image_url" for p in m["content"])
        for m in messages
    )


def without_images(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The messages for a model that sees no images: each image becomes a line of text."""
    out = []
    for message in messages:
        content = message.get("content")
        if isinstance(content, list):
            parts = [
                {"type": "text", "text": IMAGE_NOT_SEEN} if p.get("type") == "image_url" else p
                for p in content
            ]
            message = {**message, "content": parts}
        out.append(message)
    return out


# Anthropic's models cache a prompt only up to blocks marked so (OpenRouter passes the mark on):
# written at 1.25× the price, read back at 0.1× for 5 minutes. The other providers cache by
# themselves. Within a request, each turn sends the previous one again, plus the answers of
# the tools: on 17–19 December 2026, Haiku's cost was cut by 44 % (estimate from the journal).
CACHE_MARK = {"type": "ephemeral"}


def caches_on_request(model: str) -> bool:
    return model.startswith("anthropic/")


def with_cache_marks(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The messages with two cache marks: on the last one (written, for the next turn), and
    on the last one before the model's latest answer, where the previous turn ended (read
    back; the provider looks only 20 blocks behind a mark, fewer than several tools'
    answers and images may take). The messages given are left as they are."""
    marks = []
    if (last := _markable_before(messages, len(messages))) is not None:
        marks.append(last)
    answers = [i for i, m in enumerate(messages) if m.get("role") == "assistant"]
    if answers and (previous := _markable_before(messages, answers[-1])) is not None:
        marks.append(previous)
    return [_marked(m) if i in marks else m for i, m in enumerate(messages)]


def _markable_before(messages: list[dict[str, Any]], end: int) -> int | None:
    """The last message before ``end`` that can carry a mark: not the model's, with text."""
    for i in range(end - 1, -1, -1):
        message = messages[i]
        if message.get("role") == "assistant":
            continue
        content = message.get("content")
        if (isinstance(content, str) and content) or (
            isinstance(content, list) and any(p.get("type") == "text" and p.get("text") for p in content)
        ):
            return i
    return None


def _marked(message: dict[str, Any]) -> dict[str, Any]:
    content = message["content"]
    if isinstance(content, str):
        return {**message, "content": [{"type": "text", "text": content, "cache_control": CACHE_MARK}]}
    last = max(i for i, p in enumerate(content) if p.get("type") == "text" and p.get("text"))
    parts = [{**p, "cache_control": CACHE_MARK} if i == last else p for i, p in enumerate(content)]
    return {**message, "content": parts}


def _json(resp: httpx.Response) -> Any:
    try:
        return resp.json()
    except ValueError:
        return {}


def _cut_short(data: dict[str, Any]) -> bool:
    """Whether the answer stopped at the token limit rather than ending on its own."""
    choice = data["choices"][0]
    return choice.get("finish_reason") == "length" or choice.get("native_finish_reason") in (
        "length",
        "max_tokens",
        "MAX_TOKENS",
    )


def _number(value: Any) -> int:
    return int(value) if isinstance(value, int | float) and not isinstance(value, bool) else 0


def _usage(data: dict[str, Any]) -> Usage | None:
    usage = data.get("usage")
    if not isinstance(usage, dict) or "prompt_tokens" not in usage:
        return None
    prompt_details = usage.get("prompt_tokens_details") or {}
    completion_details = usage.get("completion_tokens_details") or {}
    cost = usage.get("cost")
    return Usage(
        prompt=_number(usage.get("prompt_tokens")),
        completion=_number(usage.get("completion_tokens")),
        cached=_number(prompt_details.get("cached_tokens")) if isinstance(prompt_details, dict) else 0,
        written=_number(prompt_details.get("cache_write_tokens")) if isinstance(prompt_details, dict) else 0,
        reasoning=_number(completion_details.get("reasoning_tokens"))
        if isinstance(completion_details, dict)
        else 0,
        cost=float(cost) if isinstance(cost, int | float) and not isinstance(cost, bool) else None,
    )


def _parse_reply(data: dict[str, Any], model: str, latency: float) -> LlmReply:
    message = data["choices"][0].get("message") or {}
    calls = []
    for i, call in enumerate(message.get("tool_calls") or []):
        fn = call.get("function") or {}
        raw = fn.get("arguments") or "{}"
        try:
            args = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            args = None
        if args is not None and not isinstance(args, dict):
            args = None
        calls.append(ToolCall(call.get("id") or f"call_{i}", fn.get("name") or "", args, str(raw)))
    history = {"role": "assistant", "content": message.get("content") or ""}
    if calls:
        history["tool_calls"] = [
            {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.raw_arguments}}
            for c in calls
        ]
    return LlmReply(
        content=(message.get("content") or "").strip(),
        tool_calls=calls,
        model=model,  # the id permissions are configured with (the API may report a variant)
        latency_s=latency,
        message=history,
        usage=_usage(data),
    )
