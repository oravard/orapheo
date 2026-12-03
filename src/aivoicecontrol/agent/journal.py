"""Journal of commands: what was asked, what the model did with which tools, and what came of it.

One JSON line per request, in ``<user state dir>/aivoicecontrol/actions.jsonl``
(``~/.local/state/aivoicecontrol/`` on Linux). Requests without any tool call are recorded
too: a model claiming an action it never performed shows up there. The file stays on this
computer.

The account given to the user (:func:`account`) is built from these records, never from
what the model says it did.
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

from platformdirs import user_state_path

from aivoicecontrol.agent.agent import AUTO, CONFIRMED, DENIED, INVALID, REFUSED, SESSION, Action, AgentResult

log = logging.getLogger(__name__)

MAX_RESULT_CHARS = 2000  # tool results kept in the journal

DECISION_LABELS = {
    AUTO: "autorisé",
    CONFIRMED: "confirmé",
    SESSION: "confirmé pour la session",
    REFUSED: "refusé par l'utilisateur",
    DENIED: "interdit à ce modèle",
    INVALID: "appel invalide",
}

# Short French descriptions of the built-in tools, for accounts and the journal window
TOOL_LABELS = {
    "web_search": "recherche web",
    "search_files": "recherche de fichiers",
    "open_path": "ouverture",
    "move_path": "déplacement",
    "trash_path": "mise à la corbeille",
    "launch_app": "lancement d'application",
    "open_project": "ouverture de projet",
}


def default_journal_path() -> Path:
    return user_state_path("aivoicecontrol") / "actions.jsonl"


def to_record(result: AgentResult, when: datetime | None = None) -> dict[str, Any]:
    actions = []
    for action in result.actions:
        entry = asdict(action)
        entry["duration_s"] = round(action.duration_s, 3)
        if len(entry["result"]) > MAX_RESULT_CHARS:
            entry["result"] = entry["result"][:MAX_RESULT_CHARS] + " […]"
        actions.append(entry)
    return {
        "time": (when or datetime.now()).isoformat(timespec="seconds"),
        "request": result.request,
        "answer": result.answer,
        "error": result.error,
        "models": list(dict.fromkeys(result.models)),
        "fallbacks": list(result.fallbacks),
        "turns": result.turns,
        "duration_s": round(result.duration_s, 2),
        "actions": actions,
    }


class ActionJournal:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or default_journal_path()
        self._lock = threading.Lock()

    def record(self, result: AgentResult) -> None:
        """Append one request. Never raises: a journal failure is logged, the command goes on."""
        line = json.dumps(to_record(result), ensure_ascii=False)
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
        except OSError as exc:
            log.error("Journal not written (%s): %s", self.path, exc)


def read_journal(path: Path | None = None, limit: int | None = None) -> list[dict[str, Any]]:
    """Recorded requests, most recent first. Damaged lines are skipped."""
    path = path or default_journal_path()
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    records = []
    for line in reversed(lines):
        try:
            records.append(json.loads(line))
        except ValueError:
            continue
        if limit is not None and len(records) >= limit:
            break
    return records


def short_model(model: str) -> str:
    """« nemotron-3.5-lightning:free » for « nvidia/nemotron-3.5-lightning:free »."""
    return model.rsplit("/", 1)[-1] if model else "-"


# --- accounts --------------------------------------------------------------------------------


def action_label(action: Action | dict[str, Any]) -> str:
    """« mise à la corbeille « ~/Documents/a.txt » »: the tool and its main argument."""
    a = action if isinstance(action, dict) else asdict(action)
    label = TOOL_LABELS.get(a["tool"], a["tool"])
    args = a.get("arguments") or {}
    target = next((str(args[k]) for k in ("path", "source", "project", "name", "query") if args.get(k)), "")
    return f"{label} « {target} »" if target else label


def describe_action(action: Action | dict[str, Any]) -> str:
    """« mise à la corbeille « ~/Documents/a.txt » : refusé par l'utilisateur »."""
    a = action if isinstance(action, dict) else asdict(action)
    text = action_label(a)
    if a.get("decision") in (REFUSED, DENIED, INVALID):
        return f"{text} : {DECISION_LABELS[a['decision']]}"
    return f"{text} : {'fait' if a.get('ok') else 'échec'}"


def account(result: AgentResult) -> str:
    """What was really done, from the recorded actions (not from the model's answer)."""
    if not result.actions:
        return "Aucune action effectuée."
    done = [a for a in result.actions if a.ok]
    lines = [f"{len(done)} action(s) effectuée(s) sur {len(result.actions)} demandée(s)."]
    lines += [f"- {describe_action(a)}" for a in result.actions]
    return "\n".join(lines)


MAX_NOTIFIED_ACTIONS = 4


def notification(result: AgentResult) -> str:
    """Notification text: the model's answer (or the error), then what was really done."""
    lines = [result.answer or (f"⚠ {result.error}" if result.error else "(pas de réponse)")]
    if result.error and result.answer:
        lines.append(f"⚠ {result.error}")
    if not result.actions:
        lines.append("Aucune action effectuée.")
    for a in result.actions[:MAX_NOTIFIED_ACTIONS]:
        lines.append(("✓ " if a.ok else "✗ ") + describe_action(a))
    if len(result.actions) > MAX_NOTIFIED_ACTIONS:
        lines.append(f"… et {len(result.actions) - MAX_NOTIFIED_ACTIONS} autre(s) (voir le journal)")
    return "\n".join(lines)
