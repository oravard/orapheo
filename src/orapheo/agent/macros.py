"""Macros: a phrase of the user's that starts a recorded series of steps (« prépare le TP »).

A macro is a recorded plan (agent/plan.py): its steps are given to the model as the plan of
the request, without a planning turn, and run like any plan: one confirmation for all of
them when they change something, each step marked done, a failed step stops those that
depend on it. The model does the steps with the tools: it adapts to what it finds (a window
not yet open, a file already there), which a frozen series of calls would not.

Steps may hold parameters between braces (« créer le dossier ~/Documents/TP {numéro} »),
given when the macro is said (« prépare le TP 3 »).

Some may be under a condition (« SI la page affiche un nouveau bug », agent/conditions.py).

Two ways to make one, both confirmed by the user (the question reads the steps):

- told: « quand je dis "prépare le TP", tu crées le dossier, tu copies le modèle… »: the model
  writes the steps;
- from the previous request: « retiens ce que tu viens de faire sous le nom "prépare le TP" »:
  the steps are the actions really done, with their real file and folder names (built here,
  not by the model), the values that will change made parameters.

Kept in ``<user config dir>/orapheo/macros.toml``, which the user may edit by hand:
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

from orapheo.agent import conditions
from orapheo.agent.plan import MAX_STEPS, PLAN_SERVER, PLAN_TOOL, STEP_TOOL
from orapheo.agent.tools import Tool
from orapheo.appdirs import config_dir, replace_file
from orapheo.userdirs import normalize

if TYPE_CHECKING:
    from orapheo.agent.agent import Action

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
    "et se nomme dans params (sans params : les noms entre accolades sont pris). Une phrase\n"
    'entière dite à la suite du nom s\'écrit dans le nom : name = "demande à Paul {question}".\n'
    "changes = true si une étape crée, modifie, envoie ou supprime\n"
    "quelque chose (une confirmation est alors demandée au lancement).\n"
    "Étapes sous condition : une ligne SI et la question, en capitales, leurs étapes, une ligne\n"
    "SINON (facultative) et les siennes, puis une ligne FIN SI.\n"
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
    "\n"
    "[[macro]]\n"
    'name = "regarde les bugs"\n'
    "steps = [\n"
    '    "ouvrir la page https://exemple.org/bugs",\n'
    '    "SI la page affiche un nouveau bug",\n'
    '    "    envoyer à Paul un mail avec son titre",\n'
    '    "SINON",\n'
    "    \"    me dire qu'il n'y a rien de nouveau\",\n"
    '    "FIN SI",\n'
    '    "fermer l\'onglet",\n'
    "]\n"
)


def default_macros_path() -> Path:
    return config_dir() / "macros.toml"


def clean_name(name: str) -> str:
    """« "Prépare le TP." » -> « prépare le TP »: quotes and end punctuation left out."""
    name = " ".join(str(name).split()).strip(" \"'«»“”.!?,;:")
    return name[:1].lower() + name[1:] if name[:2] != name[:2].upper() else name


def name_key(name: str) -> str:
    """Compared without case, accents, punctuation nor articles' apostrophes."""
    return " ".join(re.sub(r"[^\w]+", " ", normalize(name)).split())


def macro_key(name: str) -> str:
    """A macro's name compared without its parameters: « demande à Paul {question} » is also
    « demande à Paul »."""
    return name_key(PARAM.sub(" ", clean_name(name)))


@dataclass
class Macro:
    name: str
    steps: list[str]
    params: list[str] = field(default_factory=list)
    changes: bool = True

    def spoken(self) -> str:
        from orapheo.agent.plan import Plan

        return Plan.of_lines(self.steps).spoken()

    def describe(self) -> str:
        """« « prépare le TP » (paramètre : numéro) : 1. créer… ; 2. copier… »."""
        params = f" (paramètres : {', '.join(self.params)})" if self.params else ""
        return f"« {self.name} »{params} : {conditions.listed(self.steps)}"

    def said(self, values: dict[str, Any]) -> str:
        """The name with the values of its parameters (« demande à Paul l'heure qu'il est »)."""
        given = {name_key(k): v for k, v in self.values(values).items()}
        return PARAM.sub(lambda m: given.get(name_key(m.group(1)), m.group(0)), self.name)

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


def found_params(name: str, steps: list[str]) -> list[str]:
    """The parameters between braces in the name, then in the steps: those of a macro that does
    not name them (written by hand, or by the model without params)."""
    found: list[str] = []
    for text in [name, *steps]:
        for param in PARAM.findall(text):
            if name_key(param) not in map(name_key, found):
                found.append(param.strip())
    return found


def check(name: str, steps: list[str], params: list[str]) -> str:
    """Why these steps cannot make a macro ("" when they can)."""
    if not name or not macro_key(name):
        return "Nom de la macro manquant (name) : la phrase qui la lancera."
    if not any(conditions.kind(s)[0] == conditions.STEP for s in steps):
        return "Aucune étape (steps)."
    if why := conditions.problem(steps):
        return why
    if (count := len(conditions.parse(steps))) > MAX_STEPS:
        return f"Trop d'étapes ({count}) : {MAX_STEPS} au plus, regrouper les petites."
    used = {name_key(m) for s in steps for m in PARAM.findall(s)}
    declared = {name_key(p) for p in params}
    if unknown := sorted((used | {name_key(m) for m in PARAM.findall(name)}) - declared):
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
                macro.params = macro.params or found_params(macro.name, macro.steps)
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
            steps.extend(conditions.indented(m.steps))
            entry["steps"] = steps
            table.append(entry)
        if self._macros:  # none: the explanations alone (« macro = [] » would come before them)
            doc["macro"] = table
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(tomlkit.dumps(doc), encoding="utf-8")
        replace_file(tmp, self.path)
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
        key = macro_key(name)
        return next((m for m in self.macros() if macro_key(m.name) == key), None)

    def put(self, macro: Macro, replacing: str = "") -> bool:
        """Added, or in place of the one of the same name (True: replaced). ``replacing``: the
        macro's name before it was renamed (macros window), replaced where it was; another
        macro of the new name goes."""
        with self._lock:
            self._reload()
            if self.problem:  # the file could not be read: writing would lose what it holds
                raise OSError(self.problem)
            key = macro_key(macro.name)
            keys = {key, macro_key(replacing)} if replacing else {key}
            at = next((i for i, m in enumerate(self._macros) if macro_key(m.name) in keys), None)
            if at is None:
                self._macros.append(macro)
            else:
                self._macros[at] = macro
                self._macros = [
                    m for i, m in enumerate(self._macros) if i == at or macro_key(m.name) not in keys
                ]
            self._write()
        log.info("Macro « %s » %s", macro.name, "replaced" if at is not None else "saved")
        return at is not None

    def delete(self, name: str) -> Macro | None:
        key = macro_key(name)
        with self._lock:
            self._reload()
            if self.problem:
                raise OSError(self.problem)
            gone = next((m for m in self._macros if macro_key(m.name) == key), None)
            if gone is not None:
                self._macros.remove(gone)
                self._write()
        return gone


# --- from the previous request ---------------------------------------------------------------

LEFT_OUT = {PLAN_TOOL, STEP_TOOL, "save_quick_command"} | MACRO_TOOL_NAMES  # the agent's own tools
# Arguments the confirmation label leaves out, needed to do the step again
EXTRA = {"folder": "dans", "subject": "objet", "cc": "copie à", "attachments": "pièces jointes"}
SEARCH_TOOL = "search_files"
# A path listed by search_files: « ~/Documents/TP 3/  (dossier, modifié le …) »
FOUND = re.compile(r"^((?:~|/)[^\n]*?)/?  \(", re.MULTILINE)


def _paths(value: Any) -> list[str]:
    """The paths among an action's argument values, comparable to those found."""
    values = value if isinstance(value, list) else [value]
    return [
        str(Path(v.strip()).expanduser()).rstrip("/")
        for v in values
        if isinstance(v, str) and v.strip()[:1] in ("~", "/")
    ]


def needless_searches(actions: list[Action]) -> list[Action]:
    """``actions`` without the searches whose found file or folder a later action names by its
    path: once remembered, that action has the real path, the search is of no use."""
    kept = []
    for i, action in enumerate(actions):
        if action.tool == SEARCH_TOOL:
            found = {str(Path(p).expanduser()).rstrip("/") for p in FOUND.findall(action.result or "")}
            used = (
                path
                for later in actions[i + 1 :]
                if later.tool != SEARCH_TOOL
                for value in (later.arguments or {}).values()
                for path in _paths(value)
            )
            if found and any(p in found or any(p.startswith(f + "/") for f in found) for p in used):
                continue
        kept.append(action)
    return kept


def done_steps(actions: list[Action]) -> list[str]:
    """The actions really done, as steps (« créer le dossier « ~/Documents/TP 3 » »): those that
    failed, were refused or only kept the plan are left out, a repeated one counted once, a
    search whose result a later step names by its path too."""
    from orapheo.agent.journal import action_request  # the journal imports agent.py

    steps: list[str] = []
    actions = [a for a in actions if a.ok and a.tool not in LEFT_OUT]
    for action in needless_searches(actions):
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
                "description": "Valeur de chaque paramètre de la macro, tirée de la demande : un mot, un "
                'nombre ou toute une phrase, ex. {"numéro": "3"} pour « prépare le TP 3 », {"question": '
                '"quelle heure est-il"} pour « demande à Paul quelle heure est-il » (macro « demande à Paul '
                "{question} »)",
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
                "description": "La phrase qui lancera la macro, ex. « prépare le TP » ; un paramètre qui "
                "est toute une phrase dite à la suite s'écrit dans le nom à sa place, ex. « demande à Paul "
                "{question} »",
            },
            "steps": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Les étapes, à l'infinitif et précises (dossiers, fichiers, destinataires), "
                "ce qui changera d'une fois à l'autre entre accolades, ex. « créer le dossier ~/Documents/TP "
                "{numéro} ». Une condition (« si la page affiche X, fais A et B, sinon C ; dans tous les cas "
                "D ») prend ses propres éléments, en capitales : « SI la page affiche X », « A », « B », "
                "« SINON », « C », « FIN SI », « D » ; SINON seulement si l'utilisateur dit quoi faire alors",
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
        "avec ses paramètres), appelle run_macro, puis fais ses étapes ; une application, un fichier, un "
        "dossier ou un contact nommé dans une étape est celui à utiliser, jamais un autre à sa place sans le "
        "demander ; à la fin, réponds brièvement "
        "(« C'est fait. »), sans raconter les étapes : seulement ce qu'une étape demande de dire et les "
        "problèmes rencontrés. Un paramètre peut être un mot, un "
        "nombre ou toute une phrase : entre accolades dans le nom, c'est ce que l'utilisateur dit à cette "
        "place (« demande à Paul {question} » : question = tout ce qui suit « demande à Paul »)."
    )


def listing(book: MacroBook) -> str:
    macros = book.macros()
    if not macros:
        return "Aucune macro enregistrée." + (f" ({book.problem})" if book.problem else "")
    return "\n".join(m.describe() for m in macros)
