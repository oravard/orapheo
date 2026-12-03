"""Chat client for any OpenAI-compatible ``/chat/completions`` API with tool calling.

Works with OpenRouter (default), Ollama, Groq, OpenAI… Models are tried in order: when one
is saturated (429), failing (5xx, timeout) or refuses the request, the next one answers.
Free models come and go, hence the list.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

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
class LlmReply:
    content: str
    tool_calls: list[ToolCall]
    model: str
    latency_s: float
    message: dict[str, Any] = field(default_factory=dict)  # assistant message, to send back as history
    failures: list[str] = field(default_factory=list)  # models tried before this one, and why they failed


class LlmClient:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None,
        models: list[str],
        timeout_s: float = 30.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not models:
            raise LlmError("No language model configured ([llm] models)")
        self.models = list(models)
        headers = {"X-Title": "AIVoiceControl"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self._client = client or httpx.AsyncClient(base_url=base_url, headers=headers, timeout=timeout_s)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | Callable[[str], list[dict[str, Any]]],
        *,
        tool_choice: str = "auto",
    ) -> LlmReply:
        """One completion. ``tools`` are in OpenAI function format, or a function giving the tools
        offered to a given model (permissions differ between models). ``tool_choice="none"``
        forbids calls. The reply's ``model`` is the configured id of the model that answered."""
        failures = []
        for model in self.models:
            body: dict[str, Any] = {"model": model, "messages": messages, "temperature": 0}
            offered = tools(model) if callable(tools) else tools
            if offered:
                body["tools"] = offered
                body["tool_choice"] = tool_choice
            t = time.perf_counter()
            try:
                resp = await self._client.post("/chat/completions", json=body)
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
                log.warning(
                    "LLM %s failed (HTTP %s: %s), trying the next model", model, resp.status_code, detail
                )
                continue
            reply = _parse_reply(data, model, latency)
            reply.failures = failures
            return reply
        raise LlmError("No language model answered: " + "; ".join(failures))


def _json(resp: httpx.Response) -> Any:
    try:
        return resp.json()
    except ValueError:
        return {}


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
    )
