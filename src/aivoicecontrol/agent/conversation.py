"""Recent exchanges, given to the model so that a request is understood in its context.

« Quel est le dernier fichier .doc que j'ai ouvert ? » then « ouvre LibreOffice »: the
second request means Writer, maybe with that file. « oui » answers the question the model
has just asked.

Only a short account of each exchange is kept (request, answer, tools called with the
beginning of their result), built without calling the model: no added delay. The
conversation is forgotten after a while without requests, so that an old exchange does not
mislead the model.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from aivoicecontrol.translations import N_
from aivoicecontrol.userdirs import PLAIN_CHARS

if TYPE_CHECKING:
    from aivoicecontrol.agent.agent import Action, AgentResult

MAX_ACTIONS = 4  # per exchange; the others are counted
MAX_RESULT_CHARS = 300  # beginning of each tool result
MAX_ANSWER_CHARS = 400

# Requests answered without the model: the conversation starts again
FORGET_REQUESTS = {
    "oublie",
    "oublie tout",
    "oublie ça",
    "oublie cela",
    "oublie la conversation",
    "nouvelle conversation",
    "new conversation",
    "start a new conversation",
    "forget everything",
    "forget the conversation",
}
FORGOTTEN = N_("C'est oublié : nouvelle conversation.")  # said: translated where used


def is_forget_request(request: str) -> bool:
    words = re.sub(r"[^\w']+", " ", request.lower()).split()
    return " ".join(words) in FORGET_REQUESTS


def _shorten(text: str, limit: int) -> str:
    """One line, typographic dashes and spaces made plain: the model copies names from here."""
    text = text.translate(PLAIN_CHARS)
    text = " | ".join(line.strip() for line in text.strip().splitlines() if line.strip())
    return text if len(text) <= limit else text[:limit].rstrip() + " […]"


def summarize_action(action: Action) -> str:
    """« search_files {"name": "*.doc"} → 2 résultat(s)… | ~/Documents/rapport.doc »."""
    args = json.dumps(action.arguments or {}, ensure_ascii=False)
    return f"{action.tool} {args} → {_shorten(action.result, MAX_RESULT_CHARS) or '(rien)'}"


@dataclass
class Exchange:
    request: str
    answer: str
    actions: list[str] = field(default_factory=list)
    time: float = 0.0  # clock time at the end of the exchange
    source: str = ""  # not a request: what the assistant announced by itself (« tâche n° 2 »)


def _ago(seconds: float) -> str:
    minutes = int(seconds // 60)
    return "à l'instant" if minutes < 1 else f"il y a {minutes} min"


class Conversation:
    """The last ``size`` exchanges, forgotten ``timeout_s`` after the last one. Thread-safe:
    the interface may clear it while the agent works."""

    def __init__(
        self, size: int = 5, timeout_s: float = 600.0, *, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.size = size
        self.timeout_s = timeout_s
        self._clock = clock
        self._exchanges: list[Exchange] = []
        self._lock = threading.Lock()

    def recent(self) -> list[Exchange]:
        """The exchanges still remembered (all forgotten once the last one is too old)."""
        with self._lock:
            if self._exchanges and self._clock() - self._exchanges[-1].time > self.timeout_s:
                self._exchanges.clear()
            return list(self._exchanges)

    def add(self, result: AgentResult) -> None:
        """Remember a finished request. Failures without any action are left out: nothing
        happened that a following request could refer to."""
        if self.size <= 0 or not (result.answer or result.actions):
            return
        actions = [summarize_action(a) for a in result.actions[:MAX_ACTIONS]]
        if len(result.actions) > MAX_ACTIONS:
            actions.append(f"… et {len(result.actions) - MAX_ACTIONS} autre(s) action(s)")
        answer = _shorten(result.answer, MAX_ANSWER_CHARS) or f"(pas de réponse : {result.error})"
        with self._lock:
            self._exchanges.append(Exchange(result.request, answer, actions, self._clock()))
            del self._exchanges[: -self.size]

    def add_notice(self, source: str, message: str) -> None:
        """Something the assistant announced by itself (a scheduled task): a following request
        may be about it. It replaces the previous notice from the same ``source``."""
        if self.size <= 0 or not message.strip():
            return
        notice = Exchange("", _shorten(message, MAX_ANSWER_CHARS), time=self._clock(), source=source)
        with self._lock:
            self._exchanges = [e for e in self._exchanges if e.source != source]
            self._exchanges.append(notice)
            del self._exchanges[: -self.size]

    def clear(self) -> None:
        with self._lock:
            self._exchanges.clear()

    def describe(self, exchanges: list[Exchange]) -> str:
        """The exchanges as a section of the system prompt (empty without any)."""
        if not exchanges:
            return ""
        now = self._clock()
        lines = [
            "Échanges récents avec l'utilisateur, du plus ancien au plus récent. La nouvelle demande "
            "les prolonge souvent : sers-t'en pour la compléter. « oui » répond à ta dernière question ; "
            "« ouvre LibreOffice » juste après avoir parlé d'un fichier .doc veut dire Writer, et tu peux "
            "proposer d'ouvrir ce fichier. Le dernier dossier ouvert est celui où se trouve l'utilisateur : "
            "après ~/Documents, « ouvre le dossier cours » veut dire ~/Documents/cours (ouvre-le "
            "directement), « reviens en arrière » le dossier parent ; ne cherche ailleurs que s'il n'y "
            "est pas. Un fichier désigné sans son nom (« cette image », « le fichier que tu as ouvert », "
            "« celui que tu as chargé ») est le dernier de ce genre dans ces échanges, quelle que soit "
            "l'application qui l'a ouvert, ou celui de la fenêtre au premier plan : reprends son chemin "
            "exact tel qu'il est écrit dans l'action, sans le rechercher à nouveau ni le reconstruire. "
            "Une demande sans rapport avec eux se traite seule. Une annonce de l'assistant "
            "(tâche programmée) dit ce qu'il a trouvé de lui-même : elle est plus récente que ce qui précède."
        ]
        for ex in exchanges:
            if ex.source:
                when = _ago(now - ex.time)
                lines.append(f"[{when}] Annonce de l'assistant ({ex.source}) : « {ex.answer} »")
                continue
            lines.append(f"[{_ago(now - ex.time)}] Demande : « {ex.request} »")
            lines += [f"  Action : {a}" for a in ex.actions]
            lines.append(f"  Réponse : « {ex.answer} »")
        return "\n".join(lines)
