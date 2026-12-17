"""Deferred and repeated commands: tasks the model sets up, run later by the application.

Three kinds, the model being called only when it cannot be avoided:

- a **reminder**: a sentence said at the time given (no model, no tool);
- a **tool** task: one tool call, translated once by the model when the task is created, then
  replayed here alone; its result is announced always, when it changes, when new lines
  appear, or when it contains (or no longer contains) a text, which ends the task;
- a **request** replayed through the model each time (flexible, but costs a request: not
  more often than every 15 minutes).

Permissions: a repeated tool task may only read (tools marked read-only); a one-off action is
decided when it is created, like any call (the agent asks the user when needed: the question
says when it will happen). When it runs, a tool now forbidden ends the task. Every tool run
goes to the action journal.

Tasks live in the running application (the agent's event loop: they speak, notify and may call
the model) and are kept across restarts in ``<user state dir>/aivoicecontrol/tasks.json``. A
reminder missed while the application was stopped is said at start, with its planned time.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from aivoicecontrol.appdirs import replace_file, state_dir
from aivoicecontrol.mcp_servers._common import OPENS, READ_ONLY, REMARK

if TYPE_CHECKING:
    from aivoicecontrol.agent.conversation import Conversation
    from aivoicecontrol.agent.journal import ActionJournal
    from aivoicecontrol.agent.tools import Tool, ToolHub

from aivoicecontrol.translations import N_, tr

log = logging.getLogger(__name__)

SERVER = "tasks"
SCHEDULE_TOOL = "schedule_tool"  # its permission is that of the tool it schedules
DEFAULT_SPAN_S = 8 * 3600  # a repetition without an end stops after 8 hours
MIN_EVERY_S = 60.0
WATCH_EVERY_MINUTES = 1.0  # a watch given no time nor frequency (« préviens-moi quand… »)
MIN_REQUEST_EVERY_S = 15 * 60.0  # a request replayed through the model: the free quota
MAX_SLEEP_S = 30.0  # the clock is looked at again at least this often (suspend, clock change)
LATE_S = 120.0  # a reminder this late says when it was planned
MAX_ERRORS = 3  # consecutive failures of a tool task: the task ends
SPOKEN_CHARS = 200
NOTIFIED_CHARS = 600

Kind = Literal["reminder", "tool", "request"]
Report = Literal["always", "change", "new", "contains", "absent"]
REPORTS = ("always", "change", "new", "contains", "absent")
REPORT_LABELS = {  # translated where used
    "always": N_("annonce le résultat"),
    "change": N_("prévient au premier changement du résultat"),
    "new": N_("prévient à la première nouveauté"),
    "contains": N_("prévient quand le résultat contient « {text} »"),
    "absent": N_("prévient quand le résultat ne contient plus « {text} »"),
}
KEPT_LABELS = {
    "change": N_("prévient à chaque changement du résultat"), "new": N_("prévient à chaque nouveauté"),
}  # fmt: skip

# announce(title, message, spoken): a notification, and ``spoken`` read aloud ("" : not read)
Announce = Callable[[str, str, str], None]
Submit = Callable[[str], None]  # a request replayed through the model


@dataclass
class Task:
    id: int
    kind: Kind
    next_run: float  # epoch seconds
    created: float
    message: str = ""  # reminder: what is said; tool task: what is said when it reports
    tool: str = ""
    arguments: dict[str, Any] = field(default_factory=dict)
    report: Report = "always"
    text: str = ""  # for "contains" / "absent"
    request: str = ""
    every_s: float = 0.0  # 0: once
    until: float = 0.0  # epoch seconds, 0: no end time
    times: int = 0  # runs left, 0: no count
    keep: bool = False  # "change" / "new": goes on after reporting (otherwise: reports once, ends)
    last_result: str | None = None  # tool task: previous result ("change", "new")
    errors: int = 0  # consecutive tool failures
    runs: int = 0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Task:
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})


# --- times -----------------------------------------------------------------------------------

_AT = re.compile(
    r"^(?:(?P<date>\d{4}-\d{2}-\d{2})(?:[ t]+|$)|(?P<tomorrow>demain|tomorrow)\s*(?:(?:à|at)\s*)?)?"
    r"(?:(?P<h>\d{1,2})\s*(?:[:h]\s*(?P<m>\d{1,2})?)?(?::\d{2})?)?$"
)


def parse_time(text: str, now: datetime) -> datetime:
    """« 17:30 », « 17h30 », « 17h », « demain 9h », « 2026-12-09 08:00 »: the next such time
    (today's time already past: tomorrow)."""
    match = _AT.match(text.strip().lower())
    if not match or not (match["h"] or match["date"]):
        raise ToolError(f"heure illisible : « {text} » (attendu : 17:30, demain 9:00, 2026-12-24 18:00)")
    hour, minute = int(match["h"] or 0), int(match["m"] or 0)
    if hour > 23 or minute > 59:
        raise ToolError(f"heure impossible : « {text} »")
    if match["date"]:
        try:
            day = datetime.strptime(match["date"], "%Y-%m-%d")
        except ValueError:
            raise ToolError(f"date impossible : « {text} »") from None
        return day.replace(hour=hour, minute=minute)
    when = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if match["tomorrow"]:
        return when + timedelta(days=1)
    return when if when > now else when + timedelta(days=1)


def clock_text(epoch: float, now: float) -> str:
    """« 17:30 », « demain à 9:00 », « le 24/12 à 18:00 »."""
    when, today = datetime.fromtimestamp(epoch), datetime.fromtimestamp(now).date()
    hour = f"{when.hour}:{when.minute:02d}"
    if when.date() == today:
        return hour
    if when.date() == today + timedelta(days=1):
        return tr("demain à {hour}").format(hour=hour)
    return tr("le {day}/{month} à {hour}").format(day=when.day, month=when.month, hour=hour)


def minutes_text(seconds: float) -> str:
    """« 1 minute », « 5 minutes », « 2 heures », « 0.5 minutes »."""
    minutes = seconds / 60
    if minutes >= 60 and minutes % 60 == 0:
        hours = int(minutes // 60)
        return (tr("{count} heures") if hours > 1 else tr("{count} heure")).format(count=hours)
    return (tr("{count} minutes") if minutes > 1 else tr("{count} minute")).format(count=f"{minutes:g}")


def every_text(seconds: float) -> str:
    """« chaque minute », « chaque heure », « toutes les 5 minutes »."""
    if seconds == 60:
        return tr("chaque minute")
    if seconds == 3600:
        return tr("chaque heure")
    return tr("toutes les {duration}").format(duration=minutes_text(seconds))


def when_text(task: Task, now: float) -> str:
    """When the task runs, in French: « à 17:30 », « toutes les 5 minutes jusqu'à 18:00 »."""
    if not task.every_s:
        return at_text(task.next_run, now)
    text = every_text(task.every_s)
    if task.until:
        text += " " + tr("jusqu'à {time}").format(time=clock_text(task.until, now))
    if task.times:
        text += " " + tr("(encore {count} fois)").format(count=task.times)
    return text


def describe(task: Task, now: float | None = None) -> str:
    """« rappel « Sortir le linge. » à 17:30 »."""
    now = time.time() if now is None else now
    if task.kind == "reminder":
        what = tr("rappel « {text} »").format(text=task.message)
    elif task.kind == "request":
        what = tr("demande « {text} »").format(text=task.request)
    else:
        from aivoicecontrol.agent.journal import action_label

        labels = KEPT_LABELS if task.keep else REPORT_LABELS
        report = tr(labels.get(task.report, REPORT_LABELS[task.report])).format(text=task.text)
        what = f"{action_label({'tool': task.tool, 'arguments': task.arguments})}, {report}"
    return f"{what} {when_text(task, now)}"


# --- the tray menu: a line per task, and what it does when that line does not say it -------

HEADLINE_CHARS = 90


def shortened(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def at_text(epoch: float, now: float) -> str:
    """« à 17:30 », « demain à 9:00 », « le 24/12 à 18:00 »."""
    when = datetime.fromtimestamp(epoch)
    if when.date() == datetime.fromtimestamp(now).date():
        return tr("à {hour}").format(hour=f"{when.hour}:{when.minute:02d}")
    return clock_text(epoch, now)


def headline(task: Task, now: float | None = None) -> str:
    """The task's entry in the tray menu, starting with what sort of task it is:
    « 1. Rappel à 17:30 : Sortir le linge. », « 2. Surveillance toutes les 5 minutes : … »."""
    from aivoicecontrol.agent.journal import action_label

    now = time.time() if now is None else now
    when = every_text(task.every_s) if task.every_s else at_text(task.next_run, now)
    if task.kind == "reminder":
        kind, what = tr("Rappel"), task.message
    elif task.kind == "request":
        kind, what = tr("Demande"), task.request
    else:
        kind = (
            tr("Action")
            if not task.every_s
            else tr("Vérification")
            if task.report == "always"
            else tr("Surveillance")
        )
        what = action_label({"tool": task.tool, "arguments": task.arguments})
    return shortened(f"{task.id}. {kind} {when} : {what}", HEADLINE_CHARS)


def doing(task: Task, now: float | None = None) -> str:
    """What the menu says under the task's entry, « » when the entry says it all: when a
    watch speaks up, when a repetition ends."""
    now = time.time() if now is None else now
    parts = []
    if task.kind == "tool":
        labels = KEPT_LABELS if task.keep else REPORT_LABELS
        parts.append(tr(labels.get(task.report, REPORT_LABELS[task.report])).format(text=task.text))
    if task.every_s and task.until:
        parts.append(tr("jusqu'à {time}").format(time=clock_text(task.until, now)))
    if task.every_s and task.times:
        parts.append(tr("encore {count} fois").format(count=task.times))
    text = ", ".join(parts)
    return text[:1].upper() + text[1:]


# --- checks shared by the agent (before asking the user) and the tool server ---------------


def scheduled_arguments(arguments: Any) -> dict[str, Any]:
    """The arguments of the scheduled call: models sometimes write them as a JSON string."""
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments) if arguments.strip() else {}
        except json.JSONDecodeError:
            raise ToolError("arguments : un objet JSON est attendu") from None
    if arguments is None:
        return {}
    if not isinstance(arguments, dict):
        raise ToolError("arguments : un objet JSON est attendu")
    return arguments


def scheduled_tool(hub: ToolHub, arguments: dict[str, Any]) -> Tool | str:
    """The tool a ``schedule_tool`` call would run, or why it cannot be scheduled."""
    from aivoicecontrol.agent.permissions import ALWAYS_CONFIRM

    name = str(arguments.get("tool") or "").strip()
    tool = hub.get(name)
    if tool is None:
        return f"Outil inconnu : « {name} »."
    if tool.server == SERVER or name in ALWAYS_CONFIRM:
        return f"L'outil {name} ne peut pas être programmé."
    if arguments.get("every_minutes") and not tool.read_only:
        return (
            f"L'outil {name} agit : il ne peut pas être répété. Seuls les outils qui lisent "
            "(sans rien changer) peuvent l'être ; une action ne peut être que différée."
        )
    try:
        call_arguments = scheduled_arguments(arguments.get("arguments"))
    except ToolError as exc:
        return str(exc)
    missing = [k for k in tool.input_schema.get("required") or [] if k not in call_arguments]
    if missing:
        return f"Arguments manquants pour {name} : {', '.join(missing)}."
    return tool


def scheduled_request(arguments: dict[str, Any]) -> str:
    """What the confirmation says of a ``schedule_tool`` call: « dans 10 minutes : fermer… »."""
    from aivoicecontrol.agent.journal import action_request

    try:
        inner = {
            "tool": str(arguments.get("tool")),
            "arguments": scheduled_arguments(arguments.get("arguments")),
        }
    except ToolError:
        inner = {"tool": str(arguments.get("tool")), "arguments": {}}
    when = ""
    if arguments.get("at"):
        when = tr("à {time}").format(time=arguments["at"])
    elif arguments.get("in_minutes"):
        with contextlib.suppress(TypeError, ValueError):
            when = tr("dans {duration}").format(duration=minutes_text(float(arguments["in_minutes"]) * 60))
    if arguments.get("every_minutes"):
        with contextlib.suppress(TypeError, ValueError):
            every = every_text(float(arguments["every_minutes"]) * 60)
            when = tr("{when}, puis {every}").format(when=when, every=every) if when else every
    return f"{when or tr('plus tard')} : {action_request(inner)}"


def listed(result: str, other: str = "") -> list[str]:
    """The lines a "new" watch compares: what a result lists. A listing's first line is its
    heading (« Messages non lus… : », « 3 résultat(s)… »), and a result of a single line says
    there is nothing to list (« Aucun message non lu. »): new only when it replaces another
    single line (``other``: the result it is compared with), for tools answering in one line."""
    lines = [line for line in result.splitlines() if line.strip()]
    if len(lines) > 1:
        return lines[1:]
    single = len([line for line in other.splitlines() if line.strip()]) <= 1
    return lines if single else []


def without_remarks(result: str) -> str:
    """The result without the tool's remarks on its circumstances (``REMARK`` lines): they
    are neither news nor a change."""
    return "\n".join(line for line in result.splitlines() if not line.startswith(REMARK))


def without_echo(result: str, arguments: dict[str, Any]) -> str:
    """The result without the call's own words: « Aucun programme en cours ne s'appelle
    « firefox » » must not count as containing « firefox »."""
    values = [v for value in arguments.values() for v in (value if isinstance(value, list) else [value])]
    for value in values:
        if isinstance(value, str) and value.strip():
            result = re.sub(rf"«\s*{re.escape(value.strip())}\s*»", "«»", result, flags=re.IGNORECASE)
    return result


# --- the scheduler ----------------------------------------------------------------------------


def default_tasks_path() -> Path:
    return state_dir() / "tasks.json"


class Scheduler:
    """Tasks kept in a file and run on the agent's event loop (:meth:`run`). The listing and
    cancelling methods may be called from any thread (the tray menu)."""

    def __init__(
        self,
        *,
        announce: Announce,
        submit: Submit | None = None,
        path: Path | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.announce = announce
        self.submit = submit
        self.path = path or default_tasks_path()
        self.clock = clock
        self.hub: ToolHub | None = None
        self.level: Callable[[Tool], str] = lambda tool: "allow"  # the current model's permission
        self.journal: ActionJournal | None = None
        self.conversation: Conversation | None = None
        self._lock = threading.Lock()
        self._tasks: dict[int, Task] = self._load()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wakeup: asyncio.Event | None = None

    def attach(
        self,
        hub: ToolHub,
        level: Callable[[Tool], str],
        journal: ActionJournal | None = None,
        conversation: Conversation | None = None,
    ) -> None:
        """``conversation``: what the tasks announce goes there too, so that the model knows
        it (« qui m'a envoyé le nouveau mail ? » after a watch reported a second one)."""
        self.hub, self.level, self.journal = hub, level, journal
        self.conversation = conversation

    # --- store ---------------------------------------------------------------------------

    def _load(self) -> dict[int, Task]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            tasks = [Task.from_dict(t) for t in data.get("tasks", [])]
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, TypeError) as exc:
            log.warning("Scheduled tasks not read from %s: %s", self.path, exc)
            return {}
        if tasks:
            log.info("%d scheduled task(s) loaded", len(tasks))
        return {t.id: t for t in tasks}

    def _save(self) -> None:
        """Under the lock. Never raises: the tasks go on in memory."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            data = {"tasks": [asdict(t) for t in sorted(self._tasks.values(), key=lambda t: t.id)]}
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            replace_file(tmp, self.path)
        except OSError as exc:
            log.warning("Scheduled tasks not saved: %s", exc)

    # --- any thread ----------------------------------------------------------------------

    def tasks(self) -> list[Task]:
        with self._lock:
            return sorted(self._tasks.values(), key=lambda t: t.id)

    def add(self, task: Task) -> Task:
        """``task.id`` is chosen here: the smallest free number (« annule la tâche 1 »)."""
        with self._lock:
            task.id = next(i for i in range(1, len(self._tasks) + 2) if i not in self._tasks)
            self._tasks[task.id] = task
            self._save()
        log.info("Task %d scheduled: %s", task.id, describe(task, self.clock()))
        self._poke()
        return task

    def cancel(self, task_id: int) -> Task | None:
        with self._lock:
            task = self._tasks.pop(task_id, None)
            if task is not None:
                self._save()
        if task is not None:
            log.info("Task %d cancelled", task_id)
        return task

    def cancel_all(self) -> int:
        with self._lock:
            count = len(self._tasks)
            self._tasks.clear()
            self._save()
        return count

    def _poke(self) -> None:
        loop, wakeup = self._loop, self._wakeup
        if loop is not None and wakeup is not None and not loop.is_closed():
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(wakeup.set)

    # --- the loop ------------------------------------------------------------------------

    async def run(self) -> None:
        """Run the tasks when due, until cancelled."""
        self._loop, self._wakeup = asyncio.get_running_loop(), asyncio.Event()
        while True:
            self._wakeup.clear()
            await self.run_due()
            tasks = self.tasks()
            delay = min((t.next_run for t in tasks), default=self.clock() + MAX_SLEEP_S) - self.clock()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wakeup.wait(), max(0.05, min(delay, MAX_SLEEP_S)))

    async def run_due(self) -> None:
        now = self.clock()
        for task in [t for t in self.tasks() if t.next_run <= now]:
            try:
                await self._run(task)
            except Exception:
                log.exception("Task %d failed", task.id)
                self._end(task)

    def _tell(self, task: Task, title: str, message: str, spoken: str) -> None:
        """Announce, and remember it in the conversation with the model."""
        if self.conversation is not None:
            self.conversation.add_notice(f"tâche n° {task.id}", f"{title} : {message}")
        self.announce(title, message, spoken)

    async def _run(self, task: Task) -> None:
        now = self.clock()
        if task.until and now > task.until + LATE_S:  # the application was stopped meanwhile
            self._end(task)
            self._tell(
                task,
                tr("Tâche terminée"),
                tr("Fin de la tâche : {task}.").format(task=describe(task, now)),
                "",
            )
            return
        late = now - task.next_run > LATE_S
        finished = False
        if task.kind == "reminder":
            spoken = task.message
            if late:
                spoken = tr("Rappel prévu à {time} : {text}").format(
                    time=clock_text(task.next_run, now), text=task.message
                )
            self._tell(task, tr("Rappel"), spoken, spoken)
        elif task.kind == "request":
            if self.submit is not None:
                self.submit(task.request)
        else:
            finished = await self._run_tool(task)
        task.runs += 1
        self._reschedule(task, finished)

    async def _run_tool(self, task: Task) -> bool:
        """Call the tool, announce what the task asks for. True: the task is over."""
        from aivoicecontrol.agent.agent import DENIED, SCHEDULED, Action, AgentResult

        hub = self.hub
        tool = hub.get(task.tool) if hub is not None else None
        if tool is None:
            self._tell(
                task,
                tr("Tâche arrêtée"),
                tr("Outil {tool} indisponible : {task}.").format(tool=task.tool, task=describe(task)),
                "",
            )
            return True
        action = Action(task.tool, task.arguments, decision=SCHEDULED)
        level = self.level(tool)
        start = time.perf_counter()
        if level == "deny":
            action.decision = DENIED
            action.result = "Outil interdit au modèle en cours : tâche arrêtée."
        else:
            outcome = await hub.call(task.tool, task.arguments)
            action.result, action.ok = outcome.text, not outcome.is_error
        action.duration_s = time.perf_counter() - start
        if self.journal is not None:
            label = f"Tâche programmée n° {task.id} : {describe(task)}"
            self.journal.record(AgentResult(label, actions=[action], duration_s=action.duration_s))
        title = tr("Tâche n° {id}").format(id=task.id)
        if level == "deny":
            self._tell(task, title, f"{action.result}\n{describe(task)}", "")
            return True
        if not action.ok:
            task.errors += 1
            over = task.errors >= MAX_ERRORS or not task.every_s
            end = " " + tr("Tâche arrêtée.") if over and task.every_s else ""
            self._tell(
                task, title, tr("Échec : {error}").format(error=action.result[:NOTIFIED_CHARS]) + end, ""
            )
            return over
        task.errors = 0
        result, previous = without_remarks(action.result), task.last_result
        task.last_result = result
        news = result
        if task.report == "always":
            fire = True
        elif task.report == "change":
            fire = previous is not None and result != previous
        elif task.report == "new":
            seen = set(listed(previous or "", result))
            fresh = [line for line in listed(result, previous or "") if line not in seen]
            fire, news = previous is not None and bool(fresh), "\n".join(fresh)
        else:
            found = task.text.casefold() in without_echo(result, task.arguments).casefold()
            fire = found if task.report == "contains" else not found
        if not fire:
            return False
        excerpt = news.strip()[:NOTIFIED_CHARS]
        spoken = task.message
        if not spoken and excerpt:
            spoken = excerpt.splitlines()[0].lstrip("-• ")[:SPOKEN_CHARS]
        message = f"{task.message}\n{excerpt}" if task.message else excerpt
        self._tell(task, title, message, spoken)
        return task.report != "always" and not (task.keep and task.report in ("change", "new"))

    def _reschedule(self, task: Task, finished: bool) -> None:
        now = self.clock()
        with self._lock:
            if task.id not in self._tasks:  # cancelled while it ran
                return
            if task.times:
                task.times -= 1
                finished = finished or task.times == 0
            if task.every_s and not finished:
                task.next_run = max(task.next_run + task.every_s, now + 1)
                if task.until and task.next_run > task.until:
                    finished = True
            else:
                finished = True
            if finished:
                del self._tasks[task.id]
            self._save()

    def _end(self, task: Task) -> None:
        with self._lock:
            if self._tasks.pop(task.id, None) is not None:
                self._save()


# --- tools offered to the model ------------------------------------------------------------

MIN_TOOL_DELAY_S = 60.0  # a tool called sooner is the model waiting within its request (seen live)

InMinutes = Annotated[
    float | None, Field(description="Dans combien de minutes (ex. 10 ; 0,5 pour 30 secondes)", ge=0)
]
At = Annotated[
    str | None, Field(description="À quelle heure, au lieu de in_minutes : « 17:30 », « demain 9:00 »")
]
Every = Annotated[float | None, Field(description="Répéter toutes les N minutes (sinon : une seule fois)")]
Until = Annotated[
    str | None, Field(description="Répétition : jusqu'à quelle heure (« 18:00 ») ; sans fin : 8 heures")
]
Times = Annotated[int | None, Field(description="Répétition : combien de fois au plus", ge=1)]


def _timing(
    now: float,
    in_minutes: float | None,
    at: str | None,
    every_minutes: float | None,
    until: str | None,
    times: int | None,
    *,
    min_every_s: float = MIN_EVERY_S,
    start_now: bool = False,
) -> dict[str, Any]:
    """next_run, every_s, until, times. ``start_now``: a repetition without a start time runs
    at once (its first result is the reference for "change" / "new")."""
    now_dt = datetime.fromtimestamp(now)
    every_s = float(every_minutes or 0) * 60
    if every_s and every_s < min_every_s:
        raise ToolError(f"répétition trop fréquente : au plus {every_text(min_every_s)}")
    if at:
        next_run = parse_time(at, now_dt).timestamp()
    elif in_minutes:
        next_run = now + float(in_minutes) * 60
    elif every_s:
        next_run = now if start_now else now + every_s
    else:
        raise ToolError("quand ? donner in_minutes, at ou every_minutes")
    end = 0.0
    if until:
        if not every_s:
            raise ToolError("until ne sert qu'à une répétition (every_minutes)")
        end = parse_time(until, now_dt).timestamp()
    elif every_s and not times:
        end = next_run + DEFAULT_SPAN_S
    return {"next_run": next_run, "every_s": every_s, "until": end, "times": int(times or 0)}


def build_server(scheduler: Scheduler) -> MCPServer:
    server = MCPServer(SERVER, log_level="WARNING")

    def created(task: Task, until: str | None) -> str:
        task = scheduler.add(task)
        text = f"Tâche n° {task.id} programmée : {describe(task, scheduler.clock())}."
        if task.every_s and not until and not task.times:
            text += f" Sans fin donnée, elle s'arrête au bout de {minutes_text(DEFAULT_SPAN_S)}."
        return text

    @server.tool(annotations=OPENS)
    def schedule_reminder(
        message: Annotated[
            str, Field(description="Phrase dite à l'utilisateur, ex. « Il est temps de sortir le linge. »")
        ],
        in_minutes: InMinutes = None,
        at: At = None,
        every_minutes: Every = None,
        until: Until = None,
        times: Times = None,
    ) -> str:
        """Programmer un rappel : une phrase dite à l'heure voulue (« rappelle-moi dans 10 \
minutes de… », « à 17 h, dis-moi… »), éventuellement répétée."""
        if not message.strip():
            raise ToolError("message vide")
        now = scheduler.clock()
        timing = _timing(now, in_minutes, at, every_minutes, until, times)
        return created(Task(0, "reminder", created=now, message=message.strip(), **timing), until)

    @server.tool(annotations=OPENS)
    def schedule_tool(
        tool: Annotated[str, Field(description="Nom de l'outil à appeler plus tard, ex. list_processes")],
        arguments: Annotated[
            dict[str, Any] | None,
            Field(description="Arguments de cet outil, comme pour l'appeler maintenant"),
        ] = None,
        report: Annotated[
            Report,
            Field(
                description="always : annoncer le résultat à chaque fois ; contains : prévenir quand le "
                "résultat contient text (« préviens-moi quand Firefox démarre ») ; absent : prévenir "
                "quand il ne contient plus text (« quand Firefox se ferme ») ; change : prévenir quand "
                "le résultat change ; new : prévenir quand de nouvelles lignes apparaissent (nouveau "
                "message, nouveau fichier). Sauf always, la tâche s'arrête après avoir prévenu."
            ),
        ] = "always",
        keep_watching: Annotated[
            bool,
            Field(
                description="change / new seulement : true pour continuer après avoir prévenu, quand "
                "l'utilisateur veut être prévenu à chaque fois (« à chaque nouveau mail ») ; sinon false"
            ),
        ] = False,
        text: Annotated[str | None, Field(description="Texte cherché pour contains / absent")] = None,
        message: Annotated[
            str | None,
            Field(description="Phrase dite quand la tâche prévient, ex. « Le téléchargement est fini. »"),
        ] = None,
        in_minutes: InMinutes = None,
        at: At = None,
        every_minutes: Every = None,
        until: Until = None,
        times: Times = None,
    ) -> str:
        """Appeler un autre outil plus tard, ou régulièrement pour surveiller quelque chose \
(« préviens-moi quand… », « vérifie toutes les 5 minutes… », « dans 10 minutes, ferme… ») : \
l'appel est refait tel quel, sans toi. Seuls les outils qui lisent peuvent être répétés."""
        if scheduler.hub is None:
            raise ToolError("outils indisponibles")
        if in_minutes and float(in_minutes) * 60 < MIN_TOOL_DELAY_S and not (at or every_minutes):
            raise ToolError(
                "pas pour attendre pendant une demande : une tâche dans moins d'une minute s'annonce "
                "plus tard, hors de la demande. Après un clic, act attend déjà la fin du chargement "
                "de la page ; pour vérifier, relire la fenêtre avec read_window maintenant."
            )
        call_arguments = scheduled_arguments(arguments)
        if report != "always" and not (in_minutes or at or every_minutes):
            every_minutes = WATCH_EVERY_MINUTES  # small models often leave it out (bench 3.8)
        checked = scheduled_tool(
            scheduler.hub, {"tool": tool, "arguments": call_arguments, "every_minutes": every_minutes}
        )
        if isinstance(checked, str):
            raise ToolError(checked)
        if report in ("contains", "absent") and not (text or "").strip():
            raise ToolError(f"report={report} demande text")
        now = scheduler.clock()
        start_now = report != "always"
        timing = _timing(now, in_minutes, at, every_minutes, until, times, start_now=start_now)
        if not timing["every_s"] and report in ("change", "new"):
            report = "always"  # once: nothing to compare with
        task = Task(
            0, "tool", created=now, tool=checked.name, arguments=call_arguments, report=report,
            text=(text or "").strip(), message=(message or "").strip(),
            keep=bool(keep_watching) and report in ("change", "new"), **timing,
        )  # fmt: skip
        return created(task, until)

    @server.tool(annotations=OPENS)
    def schedule_request(
        request: Annotated[
            str, Field(description="La demande telle que tu la recevrais, ex. « résume la page ouverte »")
        ],
        in_minutes: InMinutes = None,
        at: At = None,
        every_minutes: Every = None,
        until: Until = None,
        times: Times = None,
    ) -> str:
        """Te refaire une demande plus tard, quand il faudra réfléchir (lire, résumer, \
choisir). Si un seul outil suffit, préférer schedule_tool. Répétition : au plus toutes les \
15 minutes."""
        if not request.strip():
            raise ToolError("demande vide")
        now = scheduler.clock()
        timing = _timing(now, in_minutes, at, every_minutes, until, times, min_every_s=MIN_REQUEST_EVERY_S)
        return created(Task(0, "request", created=now, request=request.strip(), **timing), until)

    @server.tool(annotations=READ_ONLY)
    def list_tasks() -> str:
        """Tâches programmées (rappels, surveillances, demandes différées), numérotées."""
        tasks = scheduler.tasks()
        if not tasks:
            return "Aucune tâche programmée."
        now = scheduler.clock()
        return "\n".join(f"{t.id}. {describe(t, now)}" for t in tasks)

    @server.tool(annotations=OPENS)
    def cancel_task(
        number: Annotated[int, Field(description="Numéro de la tâche (voir list_tasks) ; 0 : toutes", ge=0)],
    ) -> str:
        """Annuler une tâche programmée, ou toutes."""
        if number == 0:
            count = scheduler.cancel_all()
            return f"{count} tâche(s) annulée(s)." if count else "Aucune tâche programmée."
        task = scheduler.cancel(number)
        if task is None:
            raise ToolError(f"pas de tâche n° {number}")
        return f"Tâche n° {number} annulée : {describe(task, scheduler.clock())}."

    return server
