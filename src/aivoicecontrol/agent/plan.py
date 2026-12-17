"""The plan of a request made of several steps (« ouvre…, ensuite vérifie…, puis envoie… »).

The model writes the steps first (``plan_steps``), then marks each one done (``step_done``).
The agent keeps the plan, not the model:

- the plan is repeated after each tool result (« étape 3/5 : … »): small models lose the thread
  of a long chain, forget a step or stop half-way;
- an answer given while steps remain is sent back once: do them, or say why they cannot be;
- one confirmation for the whole plan, asked at the start when it changes something (the user can
  then walk away, hands free): the plan's actions needing a confirmation are then approved,
  except the few always asked (PLAN_STILL_CONFIRMS);
- a plan gives the request more exchanges (``[llm] plan_max_turns``).

Built into the agent, not an MCP server: it acts on the agent's own loop.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aivoicecontrol.agent.permissions import ALWAYS_CONFIRM
from aivoicecontrol.agent.tools import Tool
from aivoicecontrol.translations import tr

PLAN_TOOL = "plan_steps"
STEP_TOOL = "step_done"
PLAN_SERVER = "agent"
MAX_STEPS = 12

# Asked each time even in an approved plan: unsaved work may be lost (stopping a program,
# shutting down), or the assistant's own rights would change.
PLAN_STILL_CONFIRMS = ALWAYS_CONFIRM | {"signal_process", "power_action"}

DONE, FAILED, SKIPPED = "fait", "échec", "sans objet"

# The end of a macro: the user wrote its steps and knows what it does; telling them again made
# long answers read aloud (« Macro terminée : la page… aucun nouveau bug, donc pas de mail… »,
# journal of 13-15 December 2026). Said briefly, with only what a step asks to tell and what
# went wrong.
MACRO_ANSWER = (
    "L'utilisateur a écrit les étapes de sa macro et sait ce qu'elle fait : réponds en une phrase courte, "
    "« C'est fait. », sans raconter les étapes faites ni celles sans objet ; ajoute seulement ce qu'une "
    "étape demande de lui dire (« tu me dis… »), et les problèmes s'il y en a eu (étape impossible, "
    "résultat inattendu), décrits simplement."
)

# Put in the trash within an approved plan without a question only when the request itself made
# it (a wrong copy redone, seen live): an existing file is asked even then (user's rule).
TRASH_TOOLS = frozenset({"trash_path"})
# What the file tools say when they make something new (mcp_servers/files.py, documents.py)
MADE = re.compile(
    r"^(?:Dossier créé|PDF créé) : (?P<one>.+)$"
    r"|^Copié : .+ → (?P<copy>.+)$"
    r"|^Copie corrigée enregistrée : (?P<fixed>.+?) \(\d+ correction"
    r"|^Fichier créé : (?P<text>.+?) \(\d+ caractères\)$",
    re.MULTILINE,
)
MOVED = re.compile(r"^Déplacé : .+ → (?P<dest>.+)$", re.MULTILINE)


class MadeHere:
    """The files and folders made by the request being run, from its tools' results: those it
    may put back in the trash within an approved plan. A folder into which something was moved
    holds what was there before: no longer counted."""

    def __init__(self, resolve) -> None:
        self.resolve = resolve  # the model's path -> a real path (userdirs.resolve_user_path)
        self.paths: set[Path] = set()

    def note(self, result: str) -> None:
        for m in MADE.finditer(result):
            made = m.group("one") or m.group("copy") or m.group("fixed") or m.group("text")
            self.paths.add(self.resolve(made))
        for m in MOVED.finditer(result):
            dest = self.resolve(m.group("dest"))
            self.paths -= {p for p in self.paths if dest.is_relative_to(p)}

    def __contains__(self, path: str) -> bool:
        return self.resolve(path) in self.paths


PLAN_SPEC = Tool(
    PLAN_TOOL,
    "Annoncer les étapes d'une demande qui en a plusieurs (« ouvre…, puis…, ensuite…, et quand c'est "
    "fait… »), AVANT d'agir. Les étapes sont courtes et dans l'ordre. Ensuite, faire chaque étape avec "
    "les outils, et appeler step_done à la fin de chacune.",
    {
        "type": "object",
        "properties": {
            "steps": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Les étapes, à l'infinitif, ex. « ouvrir le document », « corriger les fautes "
                "dans une copie », « créer le PDF », « l'envoyer à Gérard »",
            },
            "changes": {
                "type": "boolean",
                "description": "true seulement si une étape crée, modifie, envoie, déplace ou supprime "
                "un fichier ou un message, ou tape / clique dans une fenêtre (l'utilisateur approuve alors "
                "le plan une fois) ; ouvrir, chercher, lire : false",
            },
        },
        "required": ["steps", "changes"],
    },
    PLAN_SERVER,
    risky=False,
)

STEP_SPEC = Tool(
    STEP_TOOL,
    "Noter qu'une étape du plan est finie (ok=true), impossible (ok=false, avec la raison dans note), ou "
    "sans objet (skipped=true : une condition l'écarte, « si… sinon… », ou le but est déjà atteint). "
    "Les noter dans l'ordre, dans le même tour que l'outil de l'étape suivante, pour aller plus vite.",
    {
        "type": "object",
        "properties": {
            "step": {"type": "integer", "description": "Numéro de l'étape (1, 2…)"},
            "ok": {"type": "boolean", "description": "true : faite ; false : impossible"},
            "skipped": {
                "type": "boolean",
                "description": "true : étape inutile ici (condition non remplie, but déjà atteint) : ni "
                "faite ni échouée",
            },
            "note": {
                "type": "string",
                "description": "Résultat utile pour la suite (fichier créé…), ou la raison de l'échec",
            },
        },
        "required": ["step"],
    },
    PLAN_SERVER,
    risky=False,
)

PLAN_TOOLS = (PLAN_SPEC, STEP_SPEC)


@dataclass
class Plan:
    steps: list[str]
    changes: bool = False
    status: list[str] = field(default_factory=list)  # "" (to do), DONE, FAILED, SKIPPED
    notes: list[str] = field(default_factory=list)
    approved: bool = False  # the user said yes to the plan: its confirmations are given
    refused: bool = False
    reminded: bool = False  # an answer was sent back once for the steps left
    macro: str = ""  # the user's macro these steps come from: answered briefly (MACRO_ANSWER)

    def __post_init__(self) -> None:
        self.status = self.status or [""] * len(self.steps)
        self.notes = self.notes or [""] * len(self.steps)

    @property
    def left(self) -> list[int]:
        """Numbers (from 1) of the steps neither done, failed nor skipped."""
        return [i + 1 for i, s in enumerate(self.status) if not s]

    @property
    def finished(self) -> bool:
        return not self.left

    @property
    def failed(self) -> bool:
        """A step could not be done: the plan the user approved is no longer the one followed
        (a file, folder or contact missing), so its approval covers nothing from then on."""
        return FAILED in self.status

    def listing(self) -> str:
        """« 1. ouvrir le document (fait) ; 2. corriger… »."""
        marks = {DONE: " (fait)", FAILED: " (impossible)", SKIPPED: " (sans objet)"}
        return " ; ".join(f"{i}. {s}{marks.get(self.status[i - 1], '')}" for i, s in enumerate(self.steps, 1))

    def spoken(self, most: int = 0) -> str:
        """For the confirmation: « ouvrir le document, corriger…, puis l'envoyer à Gérard ».
        ``most``: no more steps said than this, the others counted (« et 3 autres étapes »)."""
        steps = [s.rstrip(" .") for s in self.steps]
        if most and len(steps) > most + 1:
            return ", ".join(steps[:most]) + tr(", et {count} autres étapes").format(count=len(steps) - most)
        return steps[0] if len(steps) == 1 else ", ".join(steps[:-1]) + tr(", puis ") + steps[-1]

    def reminder(self) -> str:
        """Joined to each tool result while steps are left."""
        if self.refused or self.finished:
            return ""
        current = self.left[0]
        return (
            f"\n\n[Plan : étape {current}/{len(self.steps)} : {self.steps[current - 1]}. "
            f"Étapes : {self.listing()}. Appeler step_done à la fin de chaque étape, dans l'ordre, "
            "avec l'outil de l'étape suivante.]"
        )

    def unfinished(self) -> str:
        """Sent back once when the model answers with steps left."""
        left = " ; ".join(f"{i}. {self.steps[i - 1]}" for i in self.left)
        answer = (
            f"puis réponds. {MACRO_ANSWER}"
            if self.macro
            else "puis réponds en disant ce qui a été fait (fichiers créés : leur nom) et ce qui ne "
            "l'a pas été."
        )
        return (
            f"Étapes du plan pas encore faites : {left}. Fais-les maintenant avec les outils. Si c'est "
            "impossible, appelle step_done avec ok=false et la raison ; si elles sont inutiles (condition "
            f"non remplie, but atteint), avec skipped=true ; {answer}"
        )

    def final(self) -> str:
        """Said to the model once every step is marked."""
        if self.macro:
            return f"Toutes les étapes de la macro sont terminées : réponds à l'utilisateur. {MACRO_ANSWER}"
        return (
            "Toutes les étapes sont terminées : réponds à l'utilisateur (ce qui a été fait, fichiers et "
            "dossiers créés avec leur nom, ce qui a échoué)."
        )

    def record(self) -> list[dict[str, Any]]:
        return [
            {"step": s, "status": st, "note": n}
            for s, st, n in zip(self.steps, self.status, self.notes, strict=True)
        ]


def new_plan(arguments: dict[str, Any]) -> Plan | str:
    """The plan asked by the model, or why it is refused."""
    steps = arguments.get("steps")
    if not isinstance(steps, list) or not steps:
        return "Plan vide : donner les étapes (steps)."
    steps = [" ".join(str(s).split()) for s in steps if str(s).strip()]
    if len(steps) > MAX_STEPS:
        return f"Trop d'étapes ({len(steps)}) : {MAX_STEPS} au plus, regrouper les petites."
    return Plan(steps, changes=bool(arguments.get("changes", True)))


def mark_step(plan: Plan | None, arguments: dict[str, Any]) -> str:
    if plan is None:
        return "Aucun plan en cours : step_done ne sert qu'après plan_steps."
    try:
        n = int(arguments.get("step"))
    except (TypeError, ValueError):
        return "Numéro d'étape manquant (step)."
    if not 1 <= n <= len(plan.steps):
        return f"Pas d'étape n° {n} : le plan en a {len(plan.steps)}."
    skipped = arguments.get("skipped") is True
    ok = skipped or arguments.get("ok", True) is not False
    earlier = [i for i in plan.left if i < n]
    plan.status[n - 1] = SKIPPED if skipped else DONE if ok else FAILED
    plan.notes[n - 1] = str(arguments.get("note") or "")
    marked = "sans objet" if skipped else "faite" if ok else "impossible"
    said = f"Étape {n}/{len(plan.steps)} notée {marked}."
    if earlier:
        said += f" L'étape {earlier[0]} n'est pas encore notée : la noter avant les suivantes."
    if not ok:
        said += (
            " Les étapes qui en dépendent (le même fichier, dossier ou contact) sont impossibles aussi : "
            "step_done ok=false pour elles, sans les faire. Ne prends jamais un autre fichier, dossier ou "
            "contact que celui demandé sans le demander à l'utilisateur. Le plan n'est plus approuvé : "
            "chaque action qui change quelque chose sera confirmée. Si l'étape est seulement inutile "
            "(condition non remplie, but déjà atteint), la renoter avec skipped=true : elle n'est alors "
            "pas un échec."
        )
    if plan.finished:
        return f"{said} {plan.final()}"
    following = plan.left[0]
    return f"{said} Suite : étape {following} : {plan.steps[following - 1]}."
