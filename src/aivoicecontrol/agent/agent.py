"""Agent loop: the language model reads the request, calls tools, and answers.

Every tool call is recorded as an :class:`Action` (what was really done), independently of
what the model says it did: the account given to the user is built from these records.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from aivoicecontrol.agent.llm import LlmClient, LlmError, ToolCall
from aivoicecontrol.agent.tools import ToolHub

log = logging.getLogger(__name__)

WEEKDAYS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MONTHS = [
    "janvier", "février", "mars", "avril", "mai", "juin",
    "juillet", "août", "septembre", "octobre", "novembre", "décembre",
]  # fmt: skip


def standard_folders(home: Path | None = None) -> list[str]:
    """The user's standard folders (Documents, Téléchargements…), relative to the home folder.

    Only these are described to the model: other folder names may be private.
    """
    home = home or Path.home()
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "user-dirs.dirs"
    try:
        text = config.read_text(encoding="utf-8")
    except OSError:
        return []
    found = []
    for value in re.findall(r'^XDG_\w+_DIR="\$HOME/([^"]+)"', text, re.MULTILINE):
        if value not in found and (home / value).is_dir():
            found.append(value)
    return found


def system_prompt(now: datetime | None = None, home: Path | None = None) -> str:
    """French system prompt. The home folder is written ``~``: the user name is never sent."""
    now = now or datetime.now()
    folders = standard_folders(home)
    date = f"{WEEKDAYS[now.weekday()]} {now.day} {MONTHS[now.month - 1]} {now.year}"
    return f"""Tu es l'assistant vocal d'un ordinateur sous Linux.
Les demandes de l'utilisateur sont dictées en français puis transcrites automatiquement : \
elles peuvent contenir des erreurs de transcription (mots mal entendus, noms déformés).
Utilise les outils pour agir. Si la demande ne nécessite aucun outil, réponds sans outil.
N'affirme jamais avoir fait une action sans avoir appelé l'outil correspondant et reçu son résultat.
Réponds en une ou deux phrases courtes, sans mise en forme : la réponse peut être lue à voix haute.
Date : {date}, {now:%H:%M}.
Dossier personnel : ~ (dossiers usuels : {", ".join(folders) or "non précisés"})."""


@dataclass
class Action:
    """A tool call requested by the model, and what came of it."""

    tool: str
    arguments: dict[str, Any] | None
    result: str
    ok: bool
    duration_s: float


@dataclass
class AgentResult:
    request: str
    answer: str = ""
    actions: list[Action] = field(default_factory=list)
    models: list[str] = field(default_factory=list)  # model of each turn (fallbacks show here)
    turns: int = 0
    duration_s: float = 0.0
    error: str = ""


# Progress events for interfaces: ("tool", Action before the call) / ("result", Action).
EventCallback = Callable[[str, Action], None]


class Agent:
    def __init__(self, llm: LlmClient, hub: ToolHub, *, max_turns: int = 6) -> None:
        self.llm = llm
        self.hub = hub
        self.max_turns = max_turns

    async def run(
        self, request: str, *, on_event: EventCallback = lambda kind, action: None, prompt: str | None = None
    ) -> AgentResult:
        start = time.perf_counter()
        result = AgentResult(request)
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": prompt or system_prompt()},
            {"role": "user", "content": request},
        ]
        tools = [t.as_openai() for t in self.hub.tools]
        try:
            while True:
                if result.turns >= self.max_turns:
                    result.error = (
                        f"Arrêt après {self.max_turns} échanges avec le modèle, sans réponse finale."
                    )
                    break
                reply = await self.llm.chat(messages, tools)
                result.turns += 1
                result.models.append(reply.model)
                if not reply.tool_calls:
                    result.answer = reply.content
                    break
                messages.append(reply.message)
                for call in reply.tool_calls:
                    action = await self._execute(call, on_event)
                    result.actions.append(action)
                    messages.append({"role": "tool", "tool_call_id": call.id, "content": action.result})
        except LlmError as exc:
            result.error = str(exc)
        result.duration_s = time.perf_counter() - start
        return result

    async def _execute(self, call: ToolCall, on_event: EventCallback) -> Action:
        action = Action(call.name, call.arguments, "", False, 0.0)
        on_event("tool", action)
        t = time.perf_counter()
        if call.arguments is None:
            action.result = f"Arguments invalides (JSON attendu) : {call.raw_arguments[:200]}"
        elif self.hub.get(call.name) is None:
            action.result = f"Outil inconnu : {call.name}"
        else:
            outcome = await self.hub.call(call.name, call.arguments)
            action.result, action.ok = outcome.text, not outcome.is_error
        action.duration_s = time.perf_counter() - t
        log.info(
            "Tool %s(%s) -> %s",
            call.name,
            json.dumps(call.arguments, ensure_ascii=False),
            action.result[:200],
        )
        on_event("result", action)
        return action
