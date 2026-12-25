"""Deferred and repeated commands: tasks the model sets up, run later by the application.

Three kinds, the model being called only when it cannot be avoided:

- a **reminder**: a sentence said at the time given (no model, no tool);
- a **tool** task: one tool call, translated once by the model when the task is created, then
  replayed here alone; its result is announced always, when it changes, when new lines
  appear, or when it contains (or no longer contains) a text, which ends the task;
- a **request** replayed through the model each time (flexible, but costs a request: not
  more often than every 15 minutes).

When: once (in N minutes, at a time), every N minutes (8 hours at most unless given an end), or
by the **calendar** (days of the week and times of day, no end): « tous les jours à 9 h »,
« en semaine à 8:00 et 17:00 », « tous les jours » with no time (done at the time of day the
task was made). A calendar occurrence missed while the computer slept or was off is caught up,
once, if still useful: a task with no time until its next occurrence (never twice the same day),
otherwise as the model chose from what the user meant (``catch_up``: not at all, within the
hour, within the day); too late, it is skipped and said in a notification. Caught up a little
after the computer wakes up or the application starts (network, browser).

Permissions: a repeated tool task may only read (tools marked read-only); a one-off action is
decided when it is created, like any call (the agent asks the user when needed: the question
says when it will happen). When it runs, a tool now forbidden ends the task. Every tool run
goes to the action journal.

Tasks live in the running application (the agent's event loop: they speak, notify and may call
the model) and are kept across restarts in ``<user state dir>/orapheo/tasks.json``. A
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
from datetime import date, datetime, timedelta
from datetime import time as day_time
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from orapheo.appdirs import replace_file, state_dir
from orapheo.desktop.irreversible import of_call
from orapheo.mcp_servers._common import OPENS, READ_ONLY, REMARK

if TYPE_CHECKING:
    from orapheo.agent.conversation import Conversation
    from orapheo.agent.journal import ActionJournal
    from orapheo.agent.tools import Tool, ToolHub

from orapheo.translations import N_, ntr, tr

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
SETTLE_S = 90.0  # a calendar occurrence caught up this long after waking up or starting
GAP_S = 30.0  # the clock looked at this much later than expected: the computer slept
CATCH_UP_NONE_S = 600.0  # catch_up "none": the time matters, a few minutes late at most
CATCH_UPS = ("none", "hour", "day")  # chosen by the model; "next": a task given no time
SPOKEN_CHARS = 200
NOTIFIED_CHARS = 600

Kind = Literal["reminder", "tool", "request"]
CatchUp = Literal["none", "hour", "day"]
WEEKDAY_NAMES = (  # translated where used
    N_("lundi"), N_("mardi"), N_("mercredi"), N_("jeudi"), N_("vendredi"), N_("samedi"), N_("dimanche"),
)  # fmt: skip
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
    last_run: float = 0.0  # epoch seconds, 0: not run yet
    # calendar (days not empty): the days of the week (0: Monday) and times of day (« 9:00 »)
    days: list[int] = field(default_factory=list)
    hours: list[str] = field(default_factory=list)
    any_hour: bool = False  # no time given: the time of day the task was made
    catch_up: str = ""  # "none", "hour", "day", "next" (any_hour): missed, done late until when
    last_day: str = ""  # any_hour: the day it last ran (ISO), never twice the same day
    primed: bool = True  # False: a "change" / "new" watch's reference result is still to read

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


_DAY_SETS = {
    "tous les jours": range(7), "chaque jour": range(7), "daily": range(7), "every day": range(7),
    "en semaine": range(5), "jours de semaine": range(5), "weekdays": range(5),
    "week-end": (5, 6), "le week-end": (5, 6), "weekend": (5, 6), "the weekend": (5, 6),
}  # fmt: skip
_WEEKLY = ("chaque semaine", "toutes les semaines", "une fois par semaine", "weekly", "every week")
_DAY_WORDS = {
    "lundi": 0, "mardi": 1, "mercredi": 2, "jeudi": 3, "vendredi": 4, "samedi": 5, "dimanche": 6,
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6,
}  # fmt: skip


def parse_days(value: Any, today: date) -> list[int]:
    """« tous les jours », « en semaine », « le week-end », « chaque semaine » (today's day),
    « lundi », [« lundi », « jeudi »], « lundis et jeudis », English too: days of the week."""
    items = value if isinstance(value, list) else re.split(r"[,;/]|\s+(?:et|and)\s+", str(value or ""))
    days: set[int] = set()
    for item in items:
        word = " ".join(str(item).strip().lower().split()).rstrip(".")
        if not word:
            continue
        if word in _DAY_SETS:
            days.update(_DAY_SETS[word])
            continue
        if word in _WEEKLY:
            days.add(today.weekday())
            continue
        word = re.sub(r"^(?:le|les|chaque|tous les|every|on)\s+", "", word)
        word = word[:-1] if word.endswith("s") and word[:-1] in _DAY_WORDS else word
        if word not in _DAY_WORDS:
            raise ToolError(
                f"jour illisible : « {item} » (attendu : tous les jours, en semaine, le week-end, "
                "chaque semaine, lundi, mardi…)"
            )
        days.add(_DAY_WORDS[word])
    if not days:
        raise ToolError("days : quels jours ?")
    return sorted(days)


def parse_hour(text: str) -> str:
    """« 9h », « 17:15 », « 8 h 30 » → « 9:00 », « 17:15 », « 8:30 »."""
    match = _AT.match(" ".join(str(text).strip().lower().split()).replace(" h ", "h").replace(" h", "h"))
    if not match or not match["h"] or match["date"] or match["tomorrow"]:
        raise ToolError(f"heure du jour illisible : « {text} » (attendu : 9:00, 17h15)")
    hour, minute = int(match["h"]), int(match["m"] or 0)
    if hour > 23 or minute > 59:
        raise ToolError(f"heure impossible : « {text} »")
    return f"{hour}:{minute:02d}"


def _slots_on(days: list[int], hours: list[str], day: date) -> list[float]:
    if day.weekday() not in days:
        return []
    times = sorted(day_time(*map(int, h.split(":"))) for h in hours)
    return [datetime.combine(day, t).timestamp() for t in times]


def next_slot(days: list[int], hours: list[str], after: float) -> float:
    """The calendar's first occurrence after ``after`` (local time: summer time kept)."""
    start = datetime.fromtimestamp(after).date()
    for offset in range(8):
        for slot in _slots_on(days, hours, start + timedelta(days=offset)):
            if slot > after:
                return slot
    raise ValueError("empty calendar")


def latest_slot(days: list[int], hours: list[str], now: float) -> float:
    """The calendar's last occurrence at or before ``now``."""
    start = datetime.fromtimestamp(now).date()
    for offset in range(8):
        for slot in reversed(_slots_on(days, hours, start - timedelta(days=offset))):
            if slot <= now:
                return slot
    raise ValueError("empty calendar")


def catch_up_end(task: Task, slot: float) -> float:
    """Until when the occurrence at ``slot`` is still worth doing, missed meanwhile."""
    if task.catch_up == "none":
        return slot + CATCH_UP_NONE_S
    if task.catch_up == "hour":
        return slot + 3600
    if task.catch_up == "day":
        next_day = datetime.fromtimestamp(slot).date() + timedelta(days=1)
        return datetime.combine(next_day, day_time()).timestamp()
    return next_slot(task.days, task.hours, slot)  # "next": a task given no time


def days_text(days: list[int]) -> str:
    """« tous les jours », « en semaine », « le week-end », « chaque lundi », « le lundi et le jeudi »."""
    chosen = sorted(set(days))
    if chosen == list(range(7)):
        return tr("tous les jours")
    if chosen == list(range(5)):
        return tr("en semaine")
    if chosen == [5, 6]:
        return tr("le week-end")
    names = [tr(WEEKDAY_NAMES[d]) for d in chosen]
    if len(names) == 1:
        return tr("chaque {day}").format(day=names[0])
    listed_days = [tr("le {day}").format(day=n) for n in names]
    return tr("{first} et {last}").format(first=", ".join(listed_days[:-1]), last=listed_days[-1])


def calendar_text(task: Task) -> str:
    """« tous les jours à 9:00 », « en semaine à 8:00 et 17:00 », « tous les jours vers 14:32 »."""
    hours = sorted(task.hours, key=lambda h: tuple(map(int, h.split(":"))))
    if task.any_hour:
        return tr("{days} vers {hour}").format(days=days_text(task.days), hour=hours[0])
    joined = (
        hours[0]
        if len(hours) == 1
        else tr("{first} et {last}").format(first=", ".join(hours[:-1]), last=hours[-1])
    )
    return tr("{days} à {hours}").format(days=days_text(task.days), hours=joined)


CATCH_UP_TEXTS = {  # translated where used
    "next": N_("PC en veille ou éteint à ce moment-là : faite à son réveil"),
    "none": N_("PC en veille ou éteint à cette heure-là : sautée"),
    "hour": N_("PC en veille ou éteint à cette heure-là : faite au réveil dans l'heure, sinon sautée"),
    "day": N_("PC en veille ou éteint à cette heure-là : faite au réveil dans la journée, sinon sautée"),
}  # fmt: skip


def catch_up_text(task: Task) -> str:
    """What happens to an occurrence missed while the computer slept: « » for no calendar."""
    if not task.days:
        return ""
    return tr(CATCH_UP_TEXTS.get(task.catch_up, CATCH_UP_TEXTS["day"]))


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
    """When the task runs, in French: « à 17:30 », « toutes les 5 minutes jusqu'à 18:00 »,
    « tous les jours à 9:00 »."""
    if not task.every_s and not task.days:
        return at_text(task.next_run, now)
    text = calendar_text(task) if task.days else every_text(task.every_s)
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
        from orapheo.agent.journal import action_label

        labels = KEPT_LABELS if task.keep else REPORT_LABELS
        report = tr(labels.get(task.report, REPORT_LABELS[task.report])).format(text=task.text)
        what = f"{action_label({'tool': task.tool, 'arguments': task.arguments})}, {report}"
    return f"{what} {when_text(task, now)}"


# --- the tasks window: a line per task in the list, its details beside -----------------------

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


def past_text(epoch: float, now: float) -> str:
    """« aujourd'hui à 9:00 », « hier à 17:15 », « le 12/12 à 8:30 »."""
    when, today = datetime.fromtimestamp(epoch), datetime.fromtimestamp(now).date()
    hour = f"{when.hour}:{when.minute:02d}"
    if when.date() == today:
        return tr("aujourd'hui à {hour}").format(hour=hour)
    if when.date() == today - timedelta(days=1):
        return tr("hier à {hour}").format(hour=hour)
    return tr("le {day}/{month} à {hour}").format(day=when.day, month=when.month, hour=hour)


def coming_text(epoch: float, now: float) -> str:
    """« aujourd'hui à 17:15 », « demain à 9:00 », « jeudi 10/12 à 16:00 », « dès que possible »."""
    if epoch <= now:
        return tr("dès que possible")
    when, today = datetime.fromtimestamp(epoch), datetime.fromtimestamp(now).date()
    hour = f"{when.hour}:{when.minute:02d}"
    if when.date() == today:
        return tr("aujourd'hui à {hour}").format(hour=hour)
    if when.date() == today + timedelta(days=1):
        return tr("demain à {hour}").format(hour=hour)
    return tr("{weekday} {day}/{month} à {hour}").format(
        weekday=tr(WEEKDAY_NAMES[when.weekday()]), day=when.day, month=when.month, hour=hour
    )


def _rhythm(task: Task, now: float) -> str:
    """« tous les jours à 9:00 », « toutes les 5 minutes », « à 17:30 » (no end said)."""
    if task.days:
        return calendar_text(task)
    return every_text(task.every_s) if task.every_s else at_text(task.next_run, now)


def kind_text(task: Task) -> str:
    """« Rappel », « Demande », « Action » (a tool once), « Vérification », « Surveillance »."""
    if task.kind == "reminder":
        return tr("Rappel")
    if task.kind == "request":
        return tr("Demande")
    if not (task.every_s or task.days):
        return tr("Action")
    return tr("Vérification") if task.report == "always" else tr("Surveillance")


def headline(task: Task, now: float | None = None) -> str:
    """The task's line in the list, starting with what sort of task it is:
    « 1. Rappel à 17:30 : Sortir le linge. », « 2. Surveillance toutes les 5 minutes : … »."""
    from orapheo.agent.journal import action_label

    now = time.time() if now is None else now
    if task.kind == "reminder":
        what = task.message
    elif task.kind == "request":
        what = task.request
    else:
        what = action_label({"tool": task.tool, "arguments": task.arguments})
    return shortened(f"{task.id}. {kind_text(task)} {_rhythm(task, now)} : {what}", HEADLINE_CHARS)


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def details(task: Task, now: float | None = None) -> list[tuple[str, str]]:
    """The task told in full, (label, value) lines, for the tasks window."""
    from orapheo.agent.journal import action_label

    now = time.time() if now is None else now
    repeated = bool(task.every_s or task.days)
    lines: list[tuple[str, str]] = []
    if task.kind == "reminder":
        lines.append((tr("Ce qu'elle fait"), tr("Dit « {text} »").format(text=task.message)))
    elif task.kind == "request":
        request = tr("Refait la demande « {text} » par le modèle").format(text=task.request)
        lines.append((tr("Ce qu'elle fait"), request))
    else:
        label = action_label({"tool": task.tool, "arguments": task.arguments})
        lines.append((tr("Ce qu'elle fait"), _capital(label)))
        labels = KEPT_LABELS if task.keep else REPORT_LABELS
        report = tr(labels.get(task.report, REPORT_LABELS[task.report])).format(text=task.text)
        lines.append((tr("Ce qu'elle dit"), _capital(report)))
        if task.message:
            lines.append((tr("Message"), task.message))
    lines.append((tr("Quand"), _capital(_rhythm(task, now))))
    if repeated:
        lines.append((tr("Prochaine fois"), _capital(coming_text(task.next_run, now))))
        ends = []
        if task.until:
            ends.append(tr("à {time}").format(time=clock_text(task.until, now)))
        if task.times:
            ends.append(
                ntr("après encore {count} fois", "après encore {count} fois", task.times).format(
                    count=task.times
                )
            )
        lines.append((tr("Fin"), _capital(", ".join(ends) if ends else tr("aucune, jusqu'à son annulation"))))
    if task.days:
        lines.append((tr("Rattrapage"), _capital(catch_up_text(task))))
    lines.append((tr("Créée"), _capital(past_text(task.created, now))))
    if task.runs:
        runs = ntr("{count} fois", "{count} fois", task.runs).format(count=task.runs)
        if task.last_run:
            runs = tr("{runs}, la dernière {time}").format(runs=runs, time=past_text(task.last_run, now))
        lines.append((tr("Déjà faite"), runs))
    elif repeated:
        lines.append((tr("Déjà faite"), tr("pas encore")))
    if task.errors:
        lines.append((tr("Échecs de suite"), str(task.errors)))
    return lines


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
    from orapheo.agent.permissions import ALWAYS_CONFIRM

    name = str(arguments.get("tool") or "").strip()
    tool = hub.get(name)
    if tool is None:
        return f"Outil inconnu : « {name} »."
    if tool.server == SERVER or name in ALWAYS_CONFIRM:
        return f"L'outil {name} ne peut pas être programmé."
    if (arguments.get("every_minutes") or arguments.get("days")) and not tool.read_only:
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
    from orapheo.agent.journal import action_request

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
    if arguments.get("days"):
        with contextlib.suppress(ToolError):
            when = days_text(parse_days(arguments["days"], date.today()))
            hours = arguments.get("hours") or arguments.get("at")
            if hours:
                hours = [hours] if isinstance(hours, str) else list(hours)
                when += " " + tr("à {hours}").format(hours=", ".join(parse_hour(h) for h in hours))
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
    cancelling methods may be called from any thread (the tasks window)."""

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
        self._looked: float | None = None  # when the clock was last looked at (run_due)
        self._awake_since = 0.0  # started, or woken up (a gap in the clock)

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
            delay = min((self._due(t) for t in tasks), default=self.clock() + MAX_SLEEP_S) - self.clock()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wakeup.wait(), max(0.05, min(delay, MAX_SLEEP_S)))

    def _due(self, task: Task) -> float:
        """When the task runs: a calendar occurrence caught up waits a little after the
        computer woke up or the application started (network, browser, mail not ready)."""
        if task.days and self._looked is not None and self._looked - task.next_run > LATE_S:
            return max(task.next_run, self._awake_since + SETTLE_S)
        return task.next_run

    async def run_due(self) -> None:
        now = self.clock()
        if self._looked is None or now - self._looked > MAX_SLEEP_S + GAP_S:
            self._awake_since = now  # started, or the computer slept
        self._looked = now
        for task in [t for t in self.tasks() if self._due(t) <= now]:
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
        if task.days:
            await self._run_calendar(task, now)
            return
        finished = await self._perform(task, task.next_run, now)
        task.runs += 1
        task.last_run = now
        self._reschedule(task, finished)

    async def _perform(self, task: Task, planned: float, now: float) -> bool:
        """Do what the task does (``planned``: its time). True: the task is over."""
        if task.kind == "reminder":
            spoken = task.message
            if now - planned > LATE_S:
                spoken = tr("Rappel prévu à {time} : {text}").format(
                    time=clock_text(planned, now), text=task.message
                )
            self._tell(task, tr("Rappel"), spoken, spoken)
            return False
        if task.kind == "request":
            if self.submit is not None:
                self.submit(task.request)
            return False
        return await self._run_tool(task)

    async def _run_calendar(self, task: Task, now: float) -> None:
        """The calendar's latest occurrence: done if still worth it, said missed otherwise; a
        single one for all those missed meanwhile."""
        if not task.primed:  # a watch's first result: the reference, nothing said
            task.primed = True
            finished = await self._run_tool(task) if task.kind == "tool" else False
            self._reschedule_calendar(task, now, finished, ran=False)
            return
        slot = latest_slot(task.days, task.hours, now)
        today = datetime.fromtimestamp(now).date().isoformat()
        if now > catch_up_end(task, slot):
            self._tell(
                task,
                tr("Tâche manquée"),
                tr("Prévue {time}, le PC était en veille ou éteint : {task}.").format(
                    time=at_text(slot, now), task=describe(task, now)
                ),
                "",
            )
            self._reschedule_calendar(task, now, False, ran=False)
            return
        if task.any_hour and task.last_day == today:  # caught up earlier today
            self._reschedule_calendar(task, now, False, ran=False)
            return
        finished = await self._perform(task, slot, now)
        task.runs += 1
        task.last_run = now
        task.last_day = today
        self._reschedule_calendar(task, now, finished, ran=True)

    def _reschedule_calendar(self, task: Task, now: float, finished: bool, *, ran: bool) -> None:
        with self._lock:
            if task.id not in self._tasks:  # cancelled while it ran
                return
            if ran and task.times:
                task.times -= 1
                finished = finished or task.times == 0
            if not finished:
                task.next_run = next_slot(task.days, task.hours, now)
                finished = bool(task.until) and task.next_run > task.until
            if finished:
                del self._tasks[task.id]
            self._save()

    async def _run_tool(self, task: Task) -> bool:
        """Call the tool, announce what the task asks for. True: the task is over."""
        from orapheo.agent.agent import DENIED, SCHEDULED, Action, AgentResult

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
            # keys that cannot be undone (Ctrl+Entrée): agreed to when the task was made
            agreed = of_call(task.tool, task.arguments)
            outcome = await hub.call(task.tool, task.arguments, **({"confirmed": agreed} if agreed else {}))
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
            repeated = bool(task.every_s or task.days)
            over = task.errors >= MAX_ERRORS or not repeated
            end = " " + tr("Tâche arrêtée.") if over and repeated else ""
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
        if task.days:  # by the calendar: goes on until cancelled
            return False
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
Days = Annotated[
    list[str] | str | None,
    Field(
        description="Répétition au calendrier, sans fin (jusqu'à ce qu'on l'annule) : « tous les jours », "
        "« en semaine », « le week-end », « chaque semaine » (le jour d'aujourd'hui), ou des jours "
        "[« lundi », « jeudi »]. Heures dans hours ; sans heure dite par l'utilisateur, ne pas en mettre "
        "(faite à l'heure d'aujourd'hui, et au réveil du PC si elle a été manquée)"
    ),
]
Hours = Annotated[
    list[str] | None,
    Field(
        description="Avec days : heure(s) du jour, ex. [« 9:00 »] ou [« 8:00 », « 17:00 »] ; « deux fois par "
        "jour » sans heure dite : choisis des heures raisonnables (elles seront dites à l'utilisateur)"
    ),
]
CatchUpArg = Annotated[
    CatchUp | None,
    Field(
        description="Avec days et hours : si le PC est en veille ou éteint à l'heure prévue, jusqu'à quand "
        "la faire encore à son réveil, d'après le sens de la demande. none : après l'heure c'est trop "
        "tard (« à 17 h 15, rappelle-moi d'aller chercher mon fils ») ; hour : encore utile dans "
        "l'heure ; day : encore utile dans la journée (« vérifie mes mails à 9 h »)"
    ),
]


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
    days: Any = None,
    hours: list[str] | None = None,
    catch_up: str | None = None,
    reminder: bool = False,
) -> dict[str, Any]:
    """next_run, every_s, until, times, and the calendar's fields. ``start_now``: a repetition
    without a start time runs at once (its first result is the reference for "change" / "new")."""
    now_dt = datetime.fromtimestamp(now)
    if days:
        return _calendar_timing(now, days, hours, at, catch_up, until, times, in_minutes, every_minutes,
                                reminder=reminder)  # fmt: skip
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


def _calendar_timing(
    now: float,
    days: Any,
    hours: list[str] | None,
    at: str | None,
    catch_up: str | None,
    until: str | None,
    times: int | None,
    in_minutes: float | None,
    every_minutes: float | None,
    *,
    reminder: bool,
) -> dict[str, Any]:
    if in_minutes or every_minutes:
        raise ToolError("days ne se combine ni avec in_minutes ni avec every_minutes")
    now_dt = datetime.fromtimestamp(now)
    said = [h for h in ([hours] if isinstance(hours, str) else list(hours or [])) if str(h).strip()]
    if at:
        said.append(at)  # « tous les jours, at 9:00 »: the time of day
    chosen_days = parse_days(days, now_dt.date())
    chosen_hours = sorted({parse_hour(h) for h in said}, key=lambda h: tuple(map(int, h.split(":"))))
    any_hour = not chosen_hours
    if any_hour:  # done at the time of day it was made (the user's choice), today first
        chosen_hours = [f"{now_dt.hour}:{now_dt.minute:02d}"]
        next_run, catch = next_slot(chosen_days, chosen_hours, now - 60), "next"
    else:
        next_run = next_slot(chosen_days, chosen_hours, now)
        catch = catch_up if catch_up in CATCH_UPS else "none" if reminder else "day"
    end = parse_time(until, now_dt).timestamp() if until else 0.0
    return {
        "next_run": next_run, "every_s": 0.0, "until": end, "times": int(times or 0), "days": chosen_days,
        "hours": chosen_hours, "any_hour": any_hour, "catch_up": catch,
    }  # fmt: skip


def build_server(scheduler: Scheduler) -> MCPServer:
    server = MCPServer(SERVER, log_level="WARNING")

    def created(task: Task, until: str | None) -> str:
        task = scheduler.add(task)
        text = f"Tâche n° {task.id} programmée : {describe(task, scheduler.clock())}."
        if task.days:
            text += (
                f" {catch_up_text(task)}."
                + ("" if until or task.times else " Sans fin : jusqu'à ce qu'on l'annule.")
                + " Dis-le à l'utilisateur, il peut le changer."
            )
        elif task.every_s and not until and not task.times:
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
        days: Days = None,
        hours: Hours = None,
        catch_up: CatchUpArg = None,
    ) -> str:
        """Programmer un rappel : une phrase dite à l'heure voulue (« rappelle-moi dans 10 \
minutes de… », « à 17 h, dis-moi… »), éventuellement répétée, ou au calendrier (« tous les \
jours à 17 h 15, rappelle-moi… »)."""
        if not message.strip():
            raise ToolError("message vide")
        now = scheduler.clock()
        timing = _timing(
            now, in_minutes, at, every_minutes, until, times, days=days, hours=hours, catch_up=catch_up,
            reminder=True,
        )  # fmt: skip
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
        days: Days = None,
        hours: Hours = None,
        catch_up: CatchUpArg = None,
    ) -> str:
        """Appeler un autre outil plus tard, ou régulièrement pour surveiller quelque chose \
(« préviens-moi quand… », « vérifie toutes les 5 minutes… », « tous les jours à 9 h, \
liste mes mails », « dans 10 minutes, ferme… ») : l'appel est refait tel quel, sans toi. Seuls \
les outils qui lisent peuvent être répétés."""
        if scheduler.hub is None:
            raise ToolError("outils indisponibles")
        if in_minutes and float(in_minutes) * 60 < MIN_TOOL_DELAY_S and not (at or every_minutes):
            raise ToolError(
                "pas pour attendre pendant une demande : une tâche dans moins d'une minute s'annonce "
                "plus tard, hors de la demande. Après un clic, act attend déjà la fin du chargement "
                "de la page ; pour vérifier, relire la fenêtre avec read_window maintenant."
            )
        call_arguments = scheduled_arguments(arguments)
        if report != "always" and not (in_minutes or at or every_minutes or days):
            every_minutes = WATCH_EVERY_MINUTES  # small models often leave it out (bench 3.8)
        checked = scheduled_tool(
            scheduler.hub,
            {"tool": tool, "arguments": call_arguments, "every_minutes": every_minutes, "days": days},
        )
        if isinstance(checked, str):
            raise ToolError(checked)
        if report in ("contains", "absent") and not (text or "").strip():
            raise ToolError(f"report={report} demande text")
        now = scheduler.clock()
        start_now = report != "always"
        timing = _timing(
            now, in_minutes, at, every_minutes, until, times, start_now=start_now, days=days, hours=hours,
            catch_up=catch_up,
        )  # fmt: skip
        calendar = bool(timing.get("days"))
        if not timing["every_s"] and not calendar and report in ("change", "new"):
            report = "always"  # once: nothing to compare with
        task = Task(
            0, "tool", created=now, tool=checked.name, arguments=call_arguments, report=report,
            text=(text or "").strip(), message=(message or "").strip(),
            keep=calendar or (bool(keep_watching) and report in ("change", "new")), **timing,
        )  # fmt: skip
        if calendar and report in ("change", "new"):  # the reference result, read at once
            task.primed, task.next_run = False, now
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
        days: Days = None,
        hours: Hours = None,
        catch_up: CatchUpArg = None,
    ) -> str:
        """Te refaire une demande plus tard, quand il faudra réfléchir (lire, résumer, \
choisir), ou lancer une macro (« tous les jours, lance la macro … »). Si un seul outil \
suffit, préférer schedule_tool. Répétition : au plus toutes les 15 minutes."""
        if not request.strip():
            raise ToolError("demande vide")
        now = scheduler.clock()
        timing = _timing(
            now, in_minutes, at, every_minutes, until, times, min_every_s=MIN_REQUEST_EVERY_S, days=days,
            hours=hours, catch_up=catch_up,
        )  # fmt: skip
        return created(Task(0, "request", created=now, request=request.strip(), **timing), until)

    @server.tool(annotations=READ_ONLY)
    def list_tasks() -> str:
        """Tâches programmées (rappels, surveillances, demandes différées), numérotées."""
        tasks = scheduler.tasks()
        if not tasks:
            return "Aucune tâche programmée."
        now = scheduler.clock()
        return "\n".join(
            f"{t.id}. {describe(t, now)}" + (f" ({catch_up_text(t)})" if t.days else "") for t in tasks
        )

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
