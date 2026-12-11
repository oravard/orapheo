"""Macros: a phrase of the user's that starts a recorded series of steps (« prépare le TP »).

A macro is a recorded plan (agent/plan.py): its steps are given to the model as the plan of
the request, without a planning turn, and run like any plan: one confirmation for all of
them when they change something, each step marked done, a failed step stops those that
depend on it. The model does the steps with the tools: it adapts to what it finds (a window
not yet open, a file already there), which a frozen series of calls would not.

Steps may hold parameters between braces (« créer le dossier ~/Documents/TP {numéro} »),
given when the macro is said (« prépare le TP 3 »).

Two ways to make one, both confirmed by the user (the question reads the steps):

- told: « quand je dis "prépare le TP", tu crées le dossier, tu copies le modèle… »: the model
  writes the steps;
- from the previous request: « retiens ce que tu viens de faire sous le nom "prépare le TP" »:
  the steps are the actions really done, with their real file and folder names (built here,
  not by the model), the values that will change made parameters.

Kept in ``<user config dir>/aivoicecontrol/macros.toml``, which the user may edit by hand:
read again whenever it changes.

Built into the agent, not an MCP server: running a macro acts on the agent's own loop.
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import tomlkit
from platformdirs import user_config_path

from aivoicecontrol.agent.plan import MAX_STEPS, PLAN_SERVER, PLAN_TOOL, STEP_TOOL
from aivoicecontrol.agent.tools import Tool
from aivoicecontrol.userdirs import normalize

if TYPE_CHECKING:
    from aivoicecontrol.agent.agent import Action

log = logging.getLogger(__name__)

RUN_TOOL = "run_macro"
SAVE_TOOL = "save_macro"
LIST_TOOL = "list_macros"
DELETE_TOOL = "delete_macro"
MACRO_TOOL_NAMES = frozenset({RUN_TOOL, SAVE_TOOL, LIST_TOOL, DELETE_TOOL})

PARAM = re.compile(r"\{([^{}]+)\}")
HEADER = (
    "Macros de l'assistant vocal : une phrase (name) qui lance une suite d'étapes (steps).\n"
    "Ce qui change d'une fois à l'autre s'écrit entre accolades dans les étapes, ex. {numéro},\n"
    "et se nomme dans params. changes = true si une étape crée, modifie, envoie ou supprime\n"
    "quelque chose (une confirmation est alors demandée au lancement).\n"
    "Ce fichier peut être modifié à la main : il est relu à chaque changement.\n"
    "\n"
    "Exemple :\n"
    "[[macro]]\n"
    'name = "prépare le TP"\n'
    'params = ["numéro"]\n'
    "changes = true\n"
    "steps = [\n"
    '    "créer le dossier ~/Documents/TP {numéro}",\n'
    '    "copier ~/Documents/Modèles/TP.odt dans ~/Documents/TP {numéro}",\n'
    '    "ouvrir ~/Documents/TP {numéro}/TP.odt",\n'
    "]\n"
)


def default_macros_path() -> Path:
    return user_config_path("aivoicecontrol") / "macros.toml"


def clean_name(name: str) -> str:
    """« "Prépare le TP." » -> « prépare le TP »: quotes and end punctuation left out."""
    name = " ".join(str(name).split()).strip(" \"'«»“”.!?,;:")
    return name[:1].lower() + name[1:] if name[:2] != name[:2].upper() else name


def name_key(name: str) -> str:
    """Compared without case, accents, punctuation nor articles' apostrophes."""
    return " ".join(re.sub(r"[^\w]+", " ", normalize(name)).split())


@dataclass
class Macro:
    name: str
    steps: list[str]
    params: list[str] = field(default_factory=list)
    changes: bool = True

    def spoken(self) -> str:
        from aivoicecontrol.agent.plan import Plan

        return Plan(list(self.steps)).spoken()

    def describe(self) -> str:
        """« « prépare le TP » (paramètre : numéro) : 1. créer… ; 2. copier… »."""
        params = f" (paramètres : {', '.join(self.params)})" if self.params else ""
        steps = " ; ".join(f"{i}. {s}" for i, s in enumerate(self.steps, 1))
        return f"« {self.name} »{params} : {steps}"

    def values(self, values: dict[str, Any]) -> dict[str, str]:
        """The values given for this macro's parameters, by their own names."""
        given = {name_key(k): str(v).strip() for k, v in (values or {}).items() if str(v).strip()}
        return {p: given[name_key(p)] for p in self.params if name_key(p) in given}

    def filled(self, values: dict[str, Any]) -> list[str] | str:
        """The steps with the parameters' values, or what is missing."""
        given = {name_key(k): str(v).strip() for k, v in (values or {}).items() if str(v).strip()}
        missing = [p for p in self.params if name_key(p) not in given]
        if missing:
            return ", ".join(missing)
        return [PARAM.sub(lambda m: given.get(name_key(m.group(1)), m.group(0)), s) for s in self.steps]


def check(name: str, steps: list[str], params: list[str]) -> str:
    """Why these steps cannot make a macro ("" when they can)."""
    if not name:
        return "Nom de la macro manquant (name) : la phrase qui la lancera."
    if not steps:
        return "Aucune étape (steps)."
    if len(steps) > MAX_STEPS:
        return f"Trop d'étapes ({len(steps)}) : {MAX_STEPS} au plus, regrouper les petites."
    used = {name_key(m) for s in steps for m in PARAM.findall(s)}
    declared = {name_key(p) for p in params}
    if unknown := sorted(used - declared):
        return f"Paramètres entre accolades non déclarés dans params : {', '.join(unknown)}."
    if unused := [p for p in params if name_key(p) not in used]:
        where = f"les écrire {{{unused[0]}}} dans les étapes"
        return f"Paramètres jamais employés ({where}) : {', '.join(unused)}."
    return ""


class MacroBook:
    """The macros of ``path``, read again when the file changes (edited by hand). Thread-safe:
    the tray menu lists and deletes them."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or default_macros_path()
        self._lock = threading.Lock()
        self._macros: list[Macro] = []
        self._stamp: tuple[int, int] | None = None
        self.problem = ""  # why the file could not be read, if so

    def _reload(self) -> None:
        """Under the lock."""
        try:
            stat = self.path.stat()
        except FileNotFoundError:
            self._macros, self._stamp, self.problem = [], None, ""
            return
        except OSError as exc:
            self.problem = str(exc)
            return
        stamp = (stat.st_mtime_ns, stat.st_size)
        if stamp == self._stamp:
            return
        self._stamp = stamp
        try:
            data = tomlkit.parse(self.path.read_text(encoding="utf-8")).unwrap()
        except (OSError, ValueError) as exc:  # tomlkit's errors are ValueErrors
            self.problem = f"{self.path} illisible : {exc}"
            log.warning("Macros not read: %s", self.problem)
            return
        macros = []
        for entry in data.get("macro") or []:
            try:
                macro = Macro(
                    clean_name(entry["name"]),
                    [" ".join(str(s).split()) for s in entry["steps"] if str(s).strip()],
                    [str(p).strip() for p in entry.get("params") or [] if str(p).strip()],
                    bool(entry.get("changes", True)),
                )
            except (KeyError, TypeError, AttributeError) as exc:
                log.warning("Macro left out of %s (%r): %s", self.path, entry, exc)
                continue
            if why := check(macro.name, macro.steps, macro.params):
                log.warning("Macro « %s » left out: %s", macro.name, why)
                continue
            macros.append(macro)
        self._macros, self.problem = macros, ""
        log.info("%d macro(s) read from %s", len(macros), self.path)

    def _write(self) -> None:
        """Under the lock. Comments the user wrote are lost: the header says what to write."""
        doc = tomlkit.document()
        for line in HEADER.splitlines():
            doc.add(tomlkit.comment(line))
        table = tomlkit.aot()
        for m in self._macros:
            entry = tomlkit.table()
            entry["name"] = m.name
            if m.params:
                entry["params"] = m.params
            entry["changes"] = m.changes
            steps = tomlkit.array()
            steps.multiline(True)
            steps.extend(m.steps)
            entry["steps"] = steps
            table.append(entry)
        doc["macro"] = table
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(tomlkit.dumps(doc), encoding="utf-8")
        tmp.replace(self.path)
        stat = self.path.stat()
        self._stamp = (stat.st_mtime_ns, stat.st_size)

    def save_empty(self) -> None:
        """The file with its explanations and no macro, to be edited by hand."""
        with self._lock:
            self._reload()
            if not self.path.exists():
                self._write()

    def macros(self) -> list[Macro]:
        with self._lock:
            self._reload()
            return list(self._macros)

    def get(self, name: str) -> Macro | None:
        key = name_key(clean_name(name))
        return next((m for m in self.macros() if name_key(m.name) == key), None)

    def put(self, macro: Macro) -> bool:
        """Added, or in place of the one of the same name (True: replaced)."""
        with self._lock:
            self._reload()
            key = name_key(macro.name)
            at = next((i for i, m in enumerate(self._macros) if name_key(m.name) == key), None)
            if at is None:
                self._macros.append(macro)
            else:
                self._macros[at] = macro
            self._write()
        log.info("Macro « %s » %s", macro.name, "replaced" if at is not None else "saved")
        return at is not None

    def delete(self, name: str) -> Macro | None:
        key = name_key(clean_name(name))
        with self._lock:
            self._reload()
            gone = next((m for m in self._macros if name_key(m.name) == key), None)
            if gone is not None:
                self._macros.remove(gone)
                self._write()
        return gone


# --- from the previous request ---------------------------------------------------------------

LEFT_OUT = {PLAN_TOOL, STEP_TOOL} | MACRO_TOOL_NAMES
# Arguments the confirmation label leaves out, needed to do the step again
EXTRA = {"folder": "dans", "subject": "objet", "cc": "copie à", "attachments": "pièces jointes"}


def done_steps(actions: list[Action]) -> list[str]:
    """The actions really done, as steps (« créer le dossier « ~/Documents/TP 3 » »): those that
    failed, were refused or only kept the plan are left out, a repeated one counted once."""
    from aivoicecontrol.agent.journal import action_request  # the journal imports agent.py

    steps: list[str] = []
    for action in actions:
        if not action.ok or action.tool in LEFT_OUT:
            continue
        step = action_request(action)
        for key, label in EXTRA.items():
            value = (action.arguments or {}).get(key)
            if isinstance(value, list):
                value = ", ".join(str(v) for v in value)
            if value and str(value) not in step:
                step += f", {label} « {value} »"
        if step and step not in steps:
            steps.append(step)
    return steps


def with_params(steps: list[str], values: dict[str, Any]) -> tuple[list[str], list[str]]:
    """The value used last time made a parameter (« TP 3 » -> « TP {numéro} »): whole words or
    numbers only (« 3 » is not taken out of « 2023 »). Returns the steps and the parameters
    whose value was found nowhere."""
    missing = []
    for param, value in (values or {}).items():
        value = str(value).strip()
        if not value:
            continue
        edge_l = r"(?<!\w)" if value[0].isalnum() or value[0] == "_" else ""
        edge_r = r"(?!\w)" if value[-1].isalnum() or value[-1] == "_" else ""
        pattern = re.compile(edge_l + re.escape(value) + edge_r, re.IGNORECASE)
        replaced = [pattern.sub("{" + param + "}", s) for s in steps]
        if replaced == steps:
            missing.append(param)
        steps = replaced
    return steps, missing


# --- tools -----------------------------------------------------------------------------------

RUN_SPEC = Tool(
    RUN_TOOL,
    "Lancer une macro de l'utilisateur (liste dans les consignes) quand la demande la dit, même mal "
    "transcrite. Ses étapes deviennent le plan de la demande : les faire ensuite une à une avec les outils, "
    "et step_done à la fin de chacune (pas de plan_steps).",
    {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Nom de la macro, tel qu'il est enregistré"},
            "values": {
                "type": "object",
                "additionalProperties": {"type": "string"},
                "description": "Valeur de chaque paramètre de la macro, tirée de la demande, ex. "
                '{"numéro": "3"} pour « prépare le TP 3 »',
            },
        },
        "required": ["name"],
    },
    PLAN_SERVER,
    risky=False,
)

SAVE_SPEC = Tool(
    SAVE_TOOL,
    "Enregistrer une macro : une phrase de l'utilisateur qui lancera une suite d'étapes. L'utilisateur "
    "confirme (la question lit les étapes). « Quand je dis X, tu fais A, B et C » : name=X et steps. "
    "« Retiens ce que tu viens de faire sous le nom X » : name=X et from_previous=true, sans steps (les "
    "actions de la demande précédente, telles qu'elles ont été faites). Même nom qu'une macro existante : "
    "elle est remplacée.",
    {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "La phrase qui lancera la macro, ex. « prépare le TP »",
            },
            "steps": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Les étapes, à l'infinitif et précises (dossiers, fichiers, destinataires), "
                "ce qui changera d'une fois à l'autre entre accolades, ex. « créer le dossier ~/Documents/TP "
                "{numéro} »",
            },
            "params": {
                "type": "array",
                "items": {"type": "string"},
                "description": 'Noms des paramètres entre accolades dans steps, ex. ["numéro"]',
            },
            "changes": {
                "type": "boolean",
                "description": "true si une étape crée, modifie, envoie ou supprime quelque chose",
            },
            "from_previous": {
                "type": "boolean",
                "description": "true : les étapes sont les actions faites à la demande précédente",
            },
            "previous_values": {
                "type": "object",
                "additionalProperties": {"type": "string"},
                "description": "Avec from_previous : ce qui changera d'une fois à l'autre, paramètre -> "
                'valeur employée la dernière fois, ex. {"numéro": "3"} si c\'était le TP 3',
            },
        },
        "required": ["name"],
    },
    PLAN_SERVER,
    risky=False,
)

LIST_SPEC = Tool(
    LIST_TOOL,
    "Les macros de l'utilisateur, avec leurs étapes.",
    {"type": "object", "properties": {}},
    PLAN_SERVER,
    risky=False,
)

DELETE_SPEC = Tool(
    DELETE_TOOL,
    "Supprimer une macro (l'utilisateur confirme).",
    {
        "type": "object",
        "properties": {"name": {"type": "string", "description": "Nom de la macro"}},
        "required": ["name"],
    },
    PLAN_SERVER,
    risky=False,
)

MACRO_TOOLS = (RUN_SPEC, SAVE_SPEC, LIST_SPEC, DELETE_SPEC)


def macro_rule(book: MacroBook) -> str:
    """For the system prompt: the macros there are, and how to make one."""
    macros = book.macros()
    rule = (
        "\nMacros : une phrase de l'utilisateur qui lance une suite d'étapes enregistrée. « Quand je dis "
        "X, tu fais… » ou « retiens ce que tu viens de faire sous le nom X » : save_macro ; les lister, "
        "les supprimer : list_macros, delete_macro."
    )
    if not macros:
        return rule + " Aucune macro enregistrée pour l'instant."
    listed = " ; ".join(
        f"« {m.name} »" + (f" (paramètres : {', '.join(m.params)})" if m.params else "") for m in macros
    )
    return (
        rule + f" Macros enregistrées : {listed}. Quand la demande dit l'une d'elles (même mal transcrite, "
        "avec ses paramètres), appelle run_macro, puis fais ses étapes."
    )


def listing(book: MacroBook) -> str:
    macros = book.macros()
    if not macros:
        return "Aucune macro enregistrée." + (f" ({book.problem})" if book.problem else "")
    return "\n".join(m.describe() for m in macros)
