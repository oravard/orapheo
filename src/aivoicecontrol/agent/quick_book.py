"""The user's quick commands: a phrase of theirs that does again calls recorded once, without the model.

« Retiens ça comme commande rapide sous le nom "mon projet" » after the model opened the
project: from then on, « mon projet » opens it at once (agent/quick.py). Or told: « quand je
dis "musique", ouvre directement YouTube ». Unlike a macro (agent/macros.py), whose steps the
model does again and adapts, a quick command is made of frozen calls: only calls that do not
depend on what an earlier one found (a search whose result names the file to open is left
out: the call opening it has the real path).

Kept in ``<user config dir>/aivoicecontrol/quick.toml``, read again whenever it changes; the
user renames or deletes them (macros window, or by voice), never edits their calls: that needs
knowing the tools.
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import tomlkit

from aivoicecontrol.agent.macros import LEFT_OUT, clean_name, name_key, needless_searches
from aivoicecontrol.agent.plan import MAX_STEPS, PLAN_SERVER
from aivoicecontrol.agent.tools import Tool
from aivoicecontrol.appdirs import config_dir, replace_file

if TYPE_CHECKING:
    from aivoicecontrol.agent.agent import Action

log = logging.getLogger(__name__)

SAVE_QUICK_TOOL = "save_quick_command"
# Calls that cannot be done again as they were: an element numbered by a reading of the window
# (the numbers change), a dictation (what is said each time), the agent's own tools.
NOT_FROZEN = LEFT_OUT | {SAVE_QUICK_TOOL, "act", "dictate"}

HEADER = (
    "Commandes rapides de l'assistant vocal : une phrase (name) qui refait des appels d'outils\n"
    "enregistrés (calls), tout de suite et sans le modèle de langage. Elles se créent à la voix\n"
    "(« retiens ça comme commande rapide »). La phrase peut être changée ici ; les appels, mieux\n"
    "vaut les refaire à la voix. Ce fichier est relu à chaque changement.\n"
)


@dataclass
class QuickCommand:
    name: str
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def steps(self) -> list[str]:
        """The calls in plain words (« lancer « Firefox » »), as in a confirmation."""
        from aivoicecontrol.agent.agent import Action
        from aivoicecontrol.agent.journal import action_request

        return [action_request(Action(tool, arguments)) for tool, arguments in self.calls]

    def describe(self) -> str:
        return f"« {self.name} » : " + " ; ".join(f"{i}. {s}" for i, s in enumerate(self.steps(), 1))


def default_quick_path() -> Path:
    return config_dir() / "quick.toml"


def quick_key(name: str) -> str:
    return name_key(clean_name(name))


def check_calls(calls: list[tuple[str, dict[str, Any]]], known: set[str] | None = None) -> str:
    """Why these calls cannot make a quick command ("" when they can). ``known``: the tools
    there are (None: not checked)."""
    if not calls:
        return "Aucun appel (calls)."
    if len(calls) > MAX_STEPS:
        return f"Trop d'appels ({len(calls)}) : {MAX_STEPS} au plus."
    for tool, arguments in calls:
        if tool in NOT_FROZEN:
            return (
                f"{tool} ne peut pas être refait tel quel : une commande rapide n'est faite que d'appels "
                "figés. Proposer plutôt une macro (save_macro), que tu referas en t'adaptant."
            )
        if known is not None and tool not in known:
            return f"Outil inconnu : {tool}."
        if not isinstance(arguments, dict):
            return f"Arguments de {tool} invalides (un objet attendu)."
    return ""


def frozen_calls(actions: list[Action], read_only: set[str]) -> list[tuple[str, dict[str, Any]]]:
    """The calls of a request that can be done again as they were: those done (not failed nor
    refused), without the readings that only served to find a name used by the calls after
    them (``read_only``: those tools), the last one kept (its result is the answer: « quelle
    place reste-t-il sur le disque »). A repeated call is kept once."""
    done = [a for a in actions if a.ok and a.tool not in LEFT_OUT]
    done = needless_searches(done)
    calls: list[tuple[str, dict[str, Any]]] = []
    for i, action in enumerate(done):
        if action.tool in read_only and i < len(done) - 1:
            continue
        call = (action.tool, without_none(action.arguments or {}))
        if call not in calls:
            calls.append(call)
    return calls


class QuickBook:
    """The quick commands of ``path``, read again when the file changes. Thread-safe."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or default_quick_path()
        self._lock = threading.Lock()
        self._commands: list[QuickCommand] = []
        self._stamp: tuple[int, int] | None = None
        self.problem = ""

    def _reload(self) -> None:
        try:
            stat = self.path.stat()
        except FileNotFoundError:
            self._commands, self._stamp, self.problem = [], None, ""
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
        except (OSError, ValueError) as exc:
            self.problem = f"{self.path} illisible : {exc}"
            log.warning("Quick commands not read: %s", self.problem)
            return
        commands = []
        for entry in data.get("commande") or []:
            try:
                command = QuickCommand(
                    clean_name(entry["name"]),
                    [(str(c["tool"]), dict(c.get("arguments") or {})) for c in entry["calls"]],
                )
            except (KeyError, TypeError, AttributeError, ValueError) as exc:
                log.warning("Quick command left out of %s (%r): %s", self.path, entry, exc)
                continue
            if not quick_key(command.name) or (why := check_calls(command.calls)):
                log.warning("Quick command « %s » left out: %s", command.name, why or "no name")
                continue
            commands.append(command)
        self._commands, self.problem = commands, ""
        log.info("%d quick command(s) read from %s", len(commands), self.path)

    def _write(self) -> None:
        doc = tomlkit.document()
        for line in HEADER.splitlines():
            doc.add(tomlkit.comment(line))
        table = tomlkit.aot()
        for command in self._commands:
            entry = tomlkit.table()
            entry["name"] = command.name
            calls = tomlkit.array()
            calls.multiline(True)
            for tool, arguments in command.calls:
                call = tomlkit.inline_table()
                call["tool"] = tool
                args = tomlkit.inline_table()
                args.update(arguments)
                call["arguments"] = args
                calls.append(call)
            entry["calls"] = calls
            table.append(entry)
        if self._commands:
            doc["commande"] = table
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(tomlkit.dumps(doc), encoding="utf-8")
        replace_file(tmp, self.path)
        stat = self.path.stat()
        self._stamp = (stat.st_mtime_ns, stat.st_size)

    def commands(self) -> list[QuickCommand]:
        with self._lock:
            self._reload()
            return list(self._commands)

    def get(self, name: str) -> QuickCommand | None:
        key = quick_key(name)
        return next((c for c in self.commands() if quick_key(c.name) == key), None)

    def put(self, command: QuickCommand, replacing: str = "") -> bool:
        """Added, or in place of the one of the same name (True: replaced); ``replacing``: its
        name before it was renamed."""
        with self._lock:
            self._reload()
            if self.problem:  # the file could not be read: writing would lose what it holds
                raise OSError(self.problem)
            keys = {quick_key(command.name)} | ({quick_key(replacing)} if replacing else set())
            at = next((i for i, c in enumerate(self._commands) if quick_key(c.name) in keys), None)
            if at is None:
                self._commands.append(command)
            else:
                self._commands[at] = command
                self._commands = [
                    c for i, c in enumerate(self._commands) if i == at or quick_key(c.name) not in keys
                ]
            self._write()
        log.info("Quick command « %s » %s", command.name, "replaced" if at is not None else "saved")
        return at is not None

    def delete(self, name: str) -> QuickCommand | None:
        key = quick_key(name)
        with self._lock:
            self._reload()
            if self.problem:
                raise OSError(self.problem)
            gone = next((c for c in self._commands if quick_key(c.name) == key), None)
            if gone is not None:
                self._commands.remove(gone)
                self._write()
        return gone


def given_calls(value: Any) -> list[tuple[str, dict[str, Any]]] | str:
    """The calls the model gives (a list of {tool, arguments}), or why they are not valid."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return "calls : une liste d'objets {tool, arguments} attendue."
    if not isinstance(value, list):
        return "calls : une liste d'objets {tool, arguments} attendue."
    calls = []
    for item in value:
        if not isinstance(item, dict) or not isinstance(item.get("tool"), str):
            return "calls : chaque appel est un objet {tool, arguments}."
        arguments = item.get("arguments") or {}
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except ValueError:
                return f"Arguments de {item['tool']} invalides (JSON attendu)."
        if not isinstance(arguments, dict):
            return f"Arguments de {item['tool']} invalides (un objet attendu)."
        calls.append((item["tool"], without_none(arguments)))
    return calls


def without_none(arguments: dict[str, Any]) -> dict[str, Any]:
    """Arguments left unset are not written (TOML has no null)."""
    return {k: v for k, v in arguments.items() if v is not None}


SAVE_QUICK_SPEC = Tool(
    SAVE_QUICK_TOOL,
    "Enregistrer une commande rapide : une phrase de l'utilisateur qui refera des appels d'outils "
    "enregistrés, tout de suite et sans toi (seulement des appels qui ne dépendent pas du résultat d'un "
    "autre). L'utilisateur confirme. « Retiens ça comme commande rapide sous le nom X » : name=X et "
    "from_previous=true (les appels faits à la demande précédente). « Quand je dis X, fais directement "
    "… » : name=X et calls. Même nom qu'une commande rapide existante : elle est remplacée. Ce qui demande "
    "de s'adapter (chercher, lire une fenêtre puis agir) est une macro (save_macro).",
    {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "La phrase qui la lancera, ex. « mon projet »"},
            "from_previous": {
                "type": "boolean",
                "description": "true : les appels faits à la demande précédente",
            },
            "calls": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "tool": {"type": "string", "description": "Nom de l'outil"},
                        "arguments": {"type": "object", "description": "Ses arguments"},
                    },
                    "required": ["tool"],
                },
                "description": 'Sans from_previous : les appels, ex. [{"tool": "launch_app", "arguments": '
                '{"name": "Firefox"}}]',
            },
        },
        "required": ["name"],
    },
    PLAN_SERVER,
    risky=False,
)


def quick_rule(book: QuickBook) -> str:
    """For the system prompt: the user's quick commands, and how to make one."""
    rule = (
        " Commande rapide : une phrase qui refait des appels enregistrés, sans toi (« retiens ça comme "
        "commande rapide », « quand je dis X, fais directement … ») : save_quick_command ; list_macros et "
        "delete_macro les listent et les suppriment aussi."
    )
    commands = book.commands()
    if commands:
        rule += " Commandes rapides enregistrées : " + " ; ".join(f"« {c.name} »" for c in commands) + "."
    return rule


def listing(book: QuickBook) -> str:
    commands = book.commands()
    if not commands:
        return "Aucune commande rapide enregistrée." + (f" ({book.problem})" if book.problem else "")
    return "Commandes rapides :\n" + "\n".join(c.describe() for c in commands)
