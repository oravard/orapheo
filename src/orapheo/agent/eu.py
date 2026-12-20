"""A model's European servers on OpenRouter, used when the user asks for them (PLAN 3.36).

OpenRouter's own European address (``eu.openrouter.ai``) only takes requests from its Business
and Enterprise plans (HTTP 403 otherwise, checked on 20 December 2026). Any account can still
have a model run in Europe: on the usual address, the request names the model's European
servers (``provider.only``, without fallback); the EU price was billed (+10 % for Claude Haiku).
Those servers are only listed on the European address, readable without a key
(``/models/<id>/endpoints``: ``google-vertex/europe``, ``amazon-bedrock/eu-west-1`` for Haiku;
an empty list for the free Nemotron models). A model without one is used as before. The
request itself still goes through OpenRouter (United States).
"""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx

log = logging.getLogger(__name__)

EU_API = "https://eu.openrouter.ai/api/v1"
LOOKUP_TIMEOUT_S = 5.0
RETRY_S = 600.0  # after a failed lookup, the model is used as usual this long before asking again


def applies(api_base_url: str, wanted: bool) -> bool:
    """Whether European servers are asked for: the option is on and the API is OpenRouter's."""
    return wanted and "openrouter.ai" in api_base_url.lower()


def servers(response: httpx.Response) -> list[tuple[str, str]] | None:
    """(server's tag, provider's name) for each European server in an ``/endpoints`` answer;
    a model OpenRouter does not know has none; None: no answer to go by."""
    if response.status_code == 404:
        return []
    if response.status_code != 200:
        return None
    try:
        endpoints = response.json()["data"]["endpoints"]
        return [(str(e["tag"]), str(e.get("provider_name") or e["tag"])) for e in endpoints if e.get("tag")]
    except (ValueError, KeyError, TypeError):
        return None


def provider_field(tags: list[str]) -> dict[str, Any]:
    """The request's ``provider`` field: these servers only, no other if they fail (the next
    model in the list answers then)."""
    return {"only": list(tags), "allow_fallbacks": False}


class EuLookup:
    """Each model's European servers, asked once (no key sent: the list is public)."""

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._client = client
        self._found: dict[str, list[str]] = {}
        self._failed: dict[str, float] = {}  # model -> when its lookup failed

    async def tags(self, model: str) -> list[str]:
        """The model's European servers; none: used as usual."""
        if model in self._found:
            return self._found[model]
        if time.monotonic() - self._failed.get(model, -RETRY_S) < RETRY_S:
            return []
        if self._client is None:
            self._client = httpx.AsyncClient(base_url=EU_API, timeout=LOOKUP_TIMEOUT_S)
        try:
            found = servers(await self._client.get(f"/models/{model}/endpoints"))
        except httpx.HTTPError as exc:
            log.warning("European servers of %s unknown (%s): used as usual for now", model, exc)
            found = None
        if found is None:
            self._failed[model] = time.monotonic()
            return []
        self._found[model] = [tag for tag, _ in found]
        if found:
            log.info("LLM %s: European servers only (%s)", model, ", ".join(self._found[model]))
        else:
            log.info("LLM %s has no European server: used as usual", model)
        return self._found[model]

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()


def lookup_now(models: list[str]) -> dict[str, list[tuple[str, str]] | None]:
    """Each model's European servers, asked at once (the settings window, in a thread)."""
    result: dict[str, list[tuple[str, str]] | None] = {}
    with httpx.Client(base_url=EU_API, timeout=LOOKUP_TIMEOUT_S) as client:
        for model in models:
            try:
                result[model] = servers(client.get(f"/models/{model}/endpoints"))
            except httpx.HTTPError:
                result[model] = None
    return result
