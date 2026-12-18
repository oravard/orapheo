"""Deferred and repeated commands (agent/tasks.py): times, the scheduler, its tools, and the
permission of a scheduled call."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from aivoicecontrol.agent import tasks
from aivoicecontrol.agent.agent import Agent
from aivoicecontrol.agent.journal import ActionJournal, action_request, read_journal
from aivoicecontrol.agent.llm import LlmReply, ToolCall
from aivoicecontrol.agent.permissions import Policy
from aivoicecontrol.agent.tasks import Scheduler, Task, parse_time
from aivoicecontrol.agent.tools import ServerSpec, Tool, ToolHub, ToolResult
from aivoicecontrol.config import PermissionsConfig

NOW = datetime(2026, 12, 8, 16, 0).timestamp()


def test_times_said_by_the_model():
    now = datetime(2026, 12, 8, 16, 0)
    assert parse_time("17:30", now) == datetime(2026, 12, 8, 17, 30)
    assert parse_time("17h30", now) == datetime(2026, 12, 8, 17, 30)
    assert parse_time("9h", now) == datetime(2026, 12, 9, 9, 0)  # past today: tomorrow
    assert parse_time("demain 9:00", now) == datetime(2026, 12, 9, 9, 0)
    assert parse_time("demain à 18h", now) == datetime(2026, 12, 9, 18, 0)
    assert parse_time("2026-12-24 18:00", now) == datetime(2026, 12, 24, 18, 0)
    for bad in ("bientôt", "25:00", "", "2026-13-01 10:00"):
        with pytest.raises(ToolError):
            parse_time(bad, now)


def test_wording():
    task = Task(1, "reminder", next_run=NOW + 3600, created=NOW, message="Sortir le linge.")
    assert tasks.describe(task, NOW) == "rappel « Sortir le linge. » à 17:00"
    task.next_run = NOW + 86400
    assert tasks.describe(task, NOW).endswith("demain à 16:00")
    check = Task(2, "tool", next_run=NOW, created=NOW, tool="list_processes", arguments={"name": "firefox"})
    check.every_s, check.until, check.report = 300, NOW + 7200, "change"
    assert tasks.describe(check, NOW) == (
        "liste des programmes « firefox », prévient au premier changement du résultat toutes les 5 minutes "
        "jusqu'à 18:00"
    )
    assert tasks.every_text(60) == "chaque minute" and tasks.every_text(3600) == "chaque heure"
    action = {
        "tool": "schedule_tool",
        "arguments": {"tool": "trash_path", "arguments": {"path": "~/a.txt"}, "in_minutes": 10},
    }
    assert action_request(action) == "dans 10 minutes : mettre à la corbeille « ~/a.txt »"


def test_list_line_says_what_sort_of_task_it_is():
    reminder = Task(1, "reminder", next_run=NOW + 5400, created=NOW, message="Sortir le linge.")
    assert tasks.headline(reminder, NOW) == "1. Rappel à 17:30 : Sortir le linge."
    assert tasks.details(reminder, NOW) == [
        ("Ce qu'elle fait", "Dit « Sortir le linge. »"),
        ("Quand", "À 17:30"),
        ("Créée", "Aujourd'hui à 16:00"),
    ]
    later = Task(
        2, "tool", next_run=NOW + 86400, created=NOW, tool="trash_path", arguments={"path": "~/a.txt"}
    )
    assert tasks.headline(later, NOW) == "2. Action demain à 16:00 : mise à la corbeille « ~/a.txt »"
    request = Task(3, "request", next_run=NOW, created=NOW, request="résume la page " * 10, every_s=900)
    request.until = NOW + 7200
    assert tasks.headline(request, NOW).startswith("3. Demande toutes les 15 minutes : résume la page")
    assert len(tasks.headline(request, NOW)) == tasks.HEADLINE_CHARS
    assert tasks.headline(request, NOW)[-1] == "…"
    assert ("Fin", "À 18:00") in tasks.details(request, NOW)

    watch = Task(
        4, "tool", next_run=NOW + 300, created=NOW, tool="list_emails", arguments={"unread_only": True},
        report="new", keep=True, every_s=300, until=NOW + 7200, message="Nouveau mail.",
        runs=12, last_run=NOW - 60,
    )  # fmt: skip
    watch.created = NOW - 86400 - 3600
    assert tasks.headline(watch, NOW) == "4. Surveillance toutes les 5 minutes : liste des messages reçus"
    assert tasks.details(watch, NOW) == [
        ("Ce qu'elle fait", "Liste des messages reçus"),
        ("Ce qu'elle dit", "Prévient à chaque nouveauté"),
        ("Message", "Nouveau mail."),
        ("Quand", "Toutes les 5 minutes"),
        ("Prochaine fois", "Aujourd'hui à 16:05"),
        ("Fin", "À 18:00"),
        ("Créée", "Hier à 15:00"),
        ("Déjà faite", "12 fois, la dernière aujourd'hui à 15:59"),
    ]
    check = Task(5, "tool", next_run=NOW, created=NOW, tool="disk_usage", every_s=600, times=3, errors=2)
    assert tasks.headline(check, NOW) == "5. Vérification toutes les 10 minutes : espace disque"
    shown = tasks.details(check, NOW)
    assert ("Ce qu'elle dit", "Annonce le résultat") in shown and ("Fin", "Après encore 3 fois") in shown
    assert ("Prochaine fois", "Dès que possible") in shown and ("Déjà faite", "pas encore") in shown
    assert ("Échecs de suite", "2") in shown


# --- the scheduler, with a fake clock and fake tools -----------------------------------------


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


class FakeHub:
    def __init__(self, results):
        self.results = list(results)  # ToolResult or text, one per call
        self.calls = []

    def get(self, name):
        return Tool(name, "", {}, "test", risky=name == "wipe", read_only=name != "wipe")

    async def call(self, name, arguments, request=None):
        self.calls.append((name, arguments))
        result = self.results.pop(0)
        return result if isinstance(result, ToolResult) else ToolResult(result)


def scheduler(tmp_path, *results, level="allow"):
    said, requests = [], []
    clock = Clock()
    s = Scheduler(
        announce=lambda title, message, spoken: said.append((title, message, spoken)),
        submit=requests.append,
        path=tmp_path / "tasks.json",
        clock=clock,
    )
    hub = FakeHub(results)
    s.attach(hub, lambda tool: level, ActionJournal(tmp_path / "actions.jsonl"))
    return s, clock, hub, said, requests


def tick(s, clock, seconds):
    clock.now += seconds
    asyncio.run(s.run_due())


def test_reminder_said_once_then_gone(tmp_path):
    s, clock, _, said, _ = scheduler(tmp_path)
    s.add(Task(0, "reminder", next_run=NOW + 600, created=NOW, message="Sortir le linge."))
    tick(s, clock, 599)
    assert said == []
    tick(s, clock, 2)
    assert said == [("Rappel", "Sortir le linge.", "Sortir le linge.")]
    assert s.tasks() == []
    assert json.loads((tmp_path / "tasks.json").read_text(encoding="utf-8")) == {"tasks": []}


def test_tasks_survive_a_restart_and_a_missed_reminder_says_its_time(tmp_path):
    s, _clock, *_ = scheduler(tmp_path)
    s.add(Task(0, "reminder", next_run=NOW + 600, created=NOW, message="Appeler Paul."))
    s.add(
        Task(
            0,
            "request",
            next_run=NOW + 60,
            created=NOW,
            request="résume la page",
            every_s=900,
            until=NOW + 3600,
        )
    )
    assert [t.id for t in s.tasks()] == [1, 2]
    # Stopped, started again 20 minutes later
    s2, clock2, _, said, requests = scheduler(tmp_path)
    clock2.now = NOW + 1200
    asyncio.run(s2.run_due())
    assert said == [
        ("Rappel", "Rappel prévu à 16:10 : Appeler Paul.", "Rappel prévu à 16:10 : Appeler Paul.")
    ]
    assert requests == ["résume la page"]
    (left,) = s2.tasks()
    assert left.id == 2 and left.next_run == clock2.now + 1  # missed runs are not caught up
    assert left.runs == 1 and left.last_run == clock2.now  # shown in the tasks window


def test_repeated_check_reports_what_is_new_and_stops_at_its_end(tmp_path):
    s, clock, hub, said, _ = scheduler(tmp_path, "a\nb", "a\nb", "a\nb\nc", "c")
    s.add(Task(0, "tool", next_run=NOW, created=NOW, tool="mails", report="new", every_s=300, until=NOW + 900,
               message="Nouveau message.", keep=True))  # fmt: skip
    tick(s, clock, 0)  # first run: the reference, nothing said
    tick(s, clock, 300)
    assert said == []
    tick(s, clock, 300)
    assert said == [("Tâche n° 1", "Nouveau message.\nc", "Nouveau message.")]
    tick(s, clock, 300)  # the last run, at its end time
    assert len(hub.calls) == 4 and s.tasks() == []
    journal = read_journal(tmp_path / "actions.jsonl")
    assert len(journal) == 4 and journal[0]["actions"][0]["decision"] == "scheduled"


def test_a_watch_ends_once_it_has_reported_unless_kept(tmp_path):
    """« Dis-moi quand Firefox est ouvert », scheduled as "new": one notice, then the task ends;
    only a watch asked to go on (« à chaque nouveau mail ») keeps reporting."""
    gone = "Aucun programme en cours ne s'appelle « firefox »."
    running = "firefox : (12 processus)\n  pid 1\n  pid 2"
    more = "firefox : (13 processus)\n  pid 1\n  pid 2\n  pid 3"
    s, clock, hub, said, _ = scheduler(tmp_path, gone, running, more)
    s.add(Task(0, "tool", next_run=NOW, created=NOW, tool="list_processes", arguments={"name": "firefox"},
               report="new", every_s=60, until=NOW + 3600, message="Firefox est ouvert."))  # fmt: skip
    assert "prévient à la première nouveauté" in tasks.describe(s.tasks()[0], NOW)
    for _ in range(3):
        tick(s, clock, 60)
    assert [x[2] for x in said] == ["Firefox est ouvert."] and s.tasks() == [] and len(hub.calls) == 2

    s, clock, hub, said, _ = scheduler(tmp_path / "kept", gone, running, more)
    s.add(Task(0, "tool", next_run=NOW, created=NOW, tool="list_processes", arguments={"name": "firefox"},
               report="change", every_s=60, until=NOW + 3600, keep=True))  # fmt: skip
    assert "prévient à chaque changement" in tasks.describe(s.tasks()[0], NOW)
    for _ in range(3):
        tick(s, clock, 60)
    assert len(said) == 2 and s.tasks()


def test_remarks_are_not_news(tmp_path):
    """« Remarque : Thunderbird est fermé… » appearing is not a new message."""
    first = "Messages non lus :\n- 9/12 08:42 · Paul · Réunion"
    closed = first + "\nRemarque : Thunderbird est fermé, liste telle qu'il l'a laissée."
    s, clock, _, said, _ = scheduler(tmp_path, first, closed, closed + "\n- 9/12 10:05 · Jeanne · Devoirs")
    s.add(Task(0, "tool", next_run=NOW, created=NOW, tool="list_emails", report="new", every_s=300,
               until=NOW + 3600, keep=True))  # fmt: skip
    for _ in range(3):
        tick(s, clock, 300)
    assert said == [("Tâche n° 1", "- 9/12 10:05 · Jeanne · Devoirs", "9/12 10:05 · Jeanne · Devoirs")]


def test_mail_watch_reports_each_new_message_and_nothing_once_they_are_read(tmp_path):
    """The user's test (9 December 2026): two mails one after the other, then both read and
    deleted. « Aucun message non lu » replacing the list is not a new message; each notice
    goes to the conversation, so that « qui m'a envoyé le nouveau mail ? » finds the second."""
    from aivoicecontrol.agent.conversation import Conversation

    none = "Aucun message non lu (boîte de réception)."
    head = "Messages non lus les plus récents (boîte de réception) :"
    first, second = "- 9/12 10:40 · Paul · test", "- 9/12 10:43 · Paul · test2"
    results = [none, none, f"{head}\n{first}", f"{head}\n{second}\n{first}", none, none]
    s, clock, _, said, _ = scheduler(tmp_path, *results)
    conversation = Conversation(clock=clock)
    s.conversation = conversation
    s.add(Task(0, "tool", next_run=NOW, created=NOW, tool="list_emails", report="new", every_s=300,
               until=NOW + 7200, message="Vous avez reçu un nouveau mail.", keep=True))  # fmt: skip
    tick(s, clock, 0)
    for _ in range(5):
        tick(s, clock, 300)
    assert [x[1] for x in said] == [
        f"Vous avez reçu un nouveau mail.\n{first}",
        f"Vous avez reçu un nouveau mail.\n{second}",
    ]
    (notice,) = conversation.recent()  # the second notice replaced the first
    assert "test2" in conversation.describe([notice]) and "10:40" not in notice.answer
    assert "Annonce de l'assistant (tâche n° 1)" in conversation.describe([notice])


def test_new_lines_of_a_one_line_tool():
    assert tasks.listed("Volume : 60 %", "Volume : 40 %") == ["Volume : 60 %"]
    assert tasks.listed("Aucun message.", "Messages :\n- a") == []
    assert tasks.listed("Messages :\n- a\n- b", "Aucun message.") == ["- a", "- b"]


def test_check_until_a_text_appears(tmp_path):
    s, clock, _, said, _ = scheduler(tmp_path, "en cours 40 %", "terminé")
    s.add(Task(0, "tool", next_run=NOW, created=NOW, tool="status", report="contains", text="Terminé",
               every_s=60, until=NOW + 3600))  # fmt: skip
    tick(s, clock, 0)
    assert said == [] and s.tasks()
    tick(s, clock, 60)
    assert said == [("Tâche n° 1", "terminé", "terminé")] and s.tasks() == []


def test_the_name_asked_for_is_not_the_text_looked_for(tmp_path):
    """« Préviens-moi quand Firefox se ferme »: the tool says « Aucun programme en cours ne
    s'appelle « firefox » », which must not count as Firefox still there (nor as started)."""
    running = "firefox : 8,4 Go de mémoire (25 processus)\n  pid 11714 : /usr/lib64/firefox/firefox"
    gone = "Aucun programme en cours ne s'appelle « firefox »."
    s, clock, _, said, _ = scheduler(tmp_path, running, gone)
    s.add(Task(0, "tool", next_run=NOW, created=NOW, tool="list_processes", arguments={"name": "Firefox"},
               report="absent", text="firefox", every_s=60, until=NOW + 3600,
               message="Firefox est fermé."))  # fmt: skip
    tick(s, clock, 0)
    assert said == []
    tick(s, clock, 60)
    assert said == [("Tâche n° 1", f"Firefox est fermé.\n{gone}", "Firefox est fermé.")] and s.tasks() == []

    s, clock, _, said, _ = scheduler(tmp_path / "2", gone, running)
    s.add(Task(0, "tool", next_run=NOW, created=NOW, tool="list_processes", arguments={"name": "firefox"},
               report="contains", text="firefox", every_s=60, until=NOW + 3600))  # fmt: skip
    tick(s, clock, 0)
    assert said == [] and s.tasks()
    tick(s, clock, 60)
    assert len(said) == 1 and s.tasks() == []


def test_failing_or_forbidden_tool_ends_the_task(tmp_path):
    error = ToolResult("injoignable", is_error=True)
    s, clock, _, said, _ = scheduler(tmp_path, error, error, error)
    s.add(Task(0, "tool", next_run=NOW, created=NOW, tool="status", every_s=60, until=NOW + 3600))
    for _ in range(3):
        tick(s, clock, 60)
    assert s.tasks() == [] and said[-1][1].endswith("Tâche arrêtée.") and all(not x[2] for x in said)

    s, clock, hub, said, _ = scheduler(tmp_path / "2", level="deny")
    s.add(Task(0, "tool", next_run=NOW, created=NOW, tool="status", every_s=60, until=NOW + 3600))
    tick(s, clock, 0)
    assert hub.calls == [] and s.tasks() == [] and "interdit" in said[0][1]


def test_cancel_from_any_thread_and_numbers_reused(tmp_path):
    s, *_ = scheduler(tmp_path)
    for message in ("a", "b", "c"):
        s.add(Task(0, "reminder", next_run=NOW + 60, created=NOW, message=message))
    assert s.cancel(2).message == "b" and s.cancel(2) is None
    assert s.add(Task(0, "reminder", next_run=NOW + 60, created=NOW, message="d")).id == 2
    assert s.cancel_all() == 3 and s.tasks() == []


def test_run_loop_wakes_up_for_a_new_task(tmp_path):
    said = []
    s = Scheduler(announce=lambda *a: said.append(a), path=tmp_path / "tasks.json")

    async def main():
        running = asyncio.create_task(s.run())
        await asyncio.sleep(0.05)
        import time

        s.add(Task(0, "reminder", next_run=time.time() + 0.1, created=0, message="Hop."))
        for _ in range(50):
            if said:
                break
            await asyncio.sleep(0.05)
        running.cancel()

    asyncio.run(main())
    assert said == [("Rappel", "Hop.", "Hop.")]


# --- the tools, through a real tool hub ------------------------------------------------------

other = MCPServer("test", log_level="WARNING")


@other.tool(annotations=ToolAnnotations(read_only_hint=True))
def status(name: str) -> str:
    """Lire un état."""
    return f"{name} : en cours"


@other.tool()
def wipe(target: str) -> str:
    """Effacer."""
    return f"{target} effacé"


def call_tools(tmp_path, calls, clock=None):
    s = Scheduler(announce=lambda *a: None, path=tmp_path / "tasks.json", clock=clock or Clock())

    async def main():
        specs = [
            ServerSpec("test", "", instance=other),
            ServerSpec("tasks", "", instance=tasks.build_server(s)),
        ]
        async with ToolHub(specs) as hub:
            s.attach(hub, lambda tool: "allow")
            return [await hub.call(name, args) for name, args in calls]

    return s, asyncio.run(main())


def test_scheduling_tools(tmp_path):
    _s, results = call_tools(tmp_path, [
        ("schedule_reminder", {"message": "Sortir le linge.", "in_minutes": 10}),
        ("schedule_tool", {"tool": "status", "arguments": {"name": "copie"}, "report": "contains",
                           "text": "fini", "every_minutes": 2}),
        ("schedule_tool", {"tool": "wipe", "arguments": {"target": "x"}, "every_minutes": 5}),
        ("schedule_tool", {"tool": "wipe", "arguments": '{"target": "x"}', "at": "17:30"}),
        ("schedule_tool", {"tool": "status", "arguments": {}, "in_minutes": 1}),
        ("schedule_tool", {"tool": "cancel_task", "arguments": {"number": 1}, "in_minutes": 1}),
        ("schedule_request", {"request": "résume la page", "every_minutes": 5}),
        ("schedule_request", {"request": "résume la page", "at": "demain 8h"}),
        ("schedule_reminder", {"message": "x"}),
        ("list_tasks", {}),
        ("cancel_task", {"number": 2}),
        ("cancel_task", {"number": 9}),
    ])  # fmt: skip
    (reminder, check, repeat_wipe, wipe_later, missing, scheduler_itself, too_often, request, no_time,
     listing, cancelled, unknown) = results  # fmt: skip
    assert reminder.text == "Tâche n° 1 programmée : rappel « Sortir le linge. » à 16:10."
    assert check.text.startswith("Tâche n° 2 programmée : ") and check.text.endswith(
        "toutes les 2 minutes jusqu'à demain à 0:00. Sans fin donnée, elle s'arrête au bout de 8 heures."
    )
    assert repeat_wipe.is_error and "ne peut pas être répété" in repeat_wipe.text
    assert not wipe_later.is_error and "à 17:30" in wipe_later.text
    assert missing.is_error and "manquants" in missing.text
    assert scheduler_itself.is_error
    assert too_often.is_error and "15 minutes" in too_often.text
    assert "demain à 8:00" in request.text
    assert no_time.is_error and "quand" in no_time.text
    assert listing.text.splitlines()[0] == "1. rappel « Sortir le linge. » à 16:10"
    assert "Tâche n° 2 annulée" in cancelled.text and unknown.is_error
    kept = json.loads((tmp_path / "tasks.json").read_text(encoding="utf-8"))["tasks"]
    assert [t["id"] for t in kept] == [1, 3, 4]
    assert kept[1]["arguments"] == {"target": "x"}  # given as a JSON string


def test_a_tool_is_not_scheduled_to_wait_within_a_request(tmp_path):
    """Seen live: a page read « in 0.1 minute » to wait for it to load, announced later, out of
    the request. A reminder in 30 seconds stays possible."""
    _s, (wait, reminder) = call_tools(tmp_path, [
        ("schedule_tool", {"tool": "status", "arguments": {"name": "page"}, "in_minutes": 0.1}),
        ("schedule_reminder", {"message": "Sortir.", "in_minutes": 0.5}),
    ])  # fmt: skip
    assert wait.is_error and "act attend déjà la fin du chargement" in wait.text
    assert not reminder.is_error


# --- the permission of a scheduled call is that of the tool it runs ------------------------


def reply(*calls, content=""):
    return LlmReply(content, list(calls), "m", 0.1, {"role": "assistant", "content": content})


class ScriptedLlm:
    def __init__(self, *replies):
        self.replies = list(replies)

    async def chat(self, messages, tools, tool_choice="auto"):
        return self.replies.pop(0)


def run_agent(tmp_path, call, policy, answers=()):
    s = Scheduler(announce=lambda *a: None, path=tmp_path / "tasks.json", clock=Clock())
    asked = []

    async def confirm(action, tool):
        asked.append(action_request(action))
        return answers[len(asked) - 1]

    async def main():
        specs = [
            ServerSpec("test", "", instance=other),
            ServerSpec("tasks", "", instance=tasks.build_server(s)),
        ]
        async with ToolHub(specs) as hub:
            s.attach(hub, lambda tool: "allow")
            agent = Agent(ScriptedLlm(reply(call), reply(content="ok")), hub, policy=policy, confirm=confirm)
            return await agent.run("plus tard", prompt="système")

    result = asyncio.run(main())
    return result.actions[0], asked, s.tasks()


def test_scheduled_action_confirmed_when_created(tmp_path):
    policy = Policy(PermissionsConfig(models={"m": {"risky": "confirm", "safe": "allow"}}))
    later = {"tool": "wipe", "arguments": {"target": "x"}, "in_minutes": 10}
    action, asked, kept = run_agent(tmp_path, ToolCall("1", "schedule_tool", later), policy, ["session"])
    assert asked == ["dans 10 minutes : wipe"]
    assert action.decision == "confirmed" and action.ok and len(kept) == 1

    action, asked, kept = run_agent(tmp_path / "no", ToolCall("1", "schedule_tool", later), policy, ["no"])
    assert action.decision == "refused" and kept == []

    deny = Policy(PermissionsConfig(models={"m": {"risky": "deny", "safe": "allow"}}))
    action, asked, kept = run_agent(tmp_path / "deny", ToolCall("1", "schedule_tool", later), deny)
    assert action.decision == "denied" and asked == [] and kept == []

    repeated = {"tool": "wipe", "arguments": {"target": "x"}, "every_minutes": 5}
    action, asked, kept = run_agent(tmp_path / "rep", ToolCall("1", "schedule_tool", repeated), policy)
    assert action.decision == "invalid" and asked == [] and "répété" in action.result

    reading = {"tool": "status", "arguments": {"name": "a"}, "every_minutes": 5}
    action, asked, kept = run_agent(tmp_path / "read", ToolCall("1", "schedule_tool", reading), policy)
    assert action.decision == "auto" and asked == [] and len(kept) == 1


def test_a_watch_without_frequency_checks_every_minute(tmp_path):
    """« Préviens-moi à chaque nouveau mail » without every_minutes (bench 3.8: super-vl 4 times
    out of 4): checked every minute instead of refused."""
    s, clock, _, _, _ = scheduler(tmp_path)
    server = tasks.build_server(s)
    tool = asyncio.run(
        server.call_tool("schedule_tool", {"tool": "mails", "report": "new", "keep_watching": True})
    )
    assert "chaque minute" in str(tool)
    (task,) = s.tasks()
    assert task.every_s == 60 and task.next_run == clock.now


# --- by the calendar (PLAN 3.17): days and times of day, missed while the computer slept --------

TUESDAY = datetime(2026, 12, 8, 16, 0)  # NOW's day


def settle(s, clock):
    """The time the scheduler waits after waking up, looking at the clock as its loop does."""
    for _ in range(int(tasks.SETTLE_S // tasks.MAX_SLEEP_S)):
        tick(s, clock, tasks.MAX_SLEEP_S)


def at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute).timestamp()


def test_days_and_hours_said_by_the_model():
    tuesday = TUESDAY.date()
    assert tasks.parse_days("tous les jours", tuesday) == list(range(7))
    assert tasks.parse_days(["en semaine"], tuesday) == [0, 1, 2, 3, 4]
    assert tasks.parse_days("le week-end", tuesday) == [5, 6]
    assert tasks.parse_days("chaque semaine", tuesday) == [1]  # today's day
    assert tasks.parse_days(["lundi", "Jeudi"], tuesday) == [0, 3]
    assert tasks.parse_days("les lundis et les jeudis", tuesday) == [0, 3]
    assert tasks.parse_days(["monday", "friday"], tuesday) == [0, 4]
    for bad in ("bientôt", "", []):
        with pytest.raises(ToolError):
            tasks.parse_days(bad, tuesday)
    hours = [tasks.parse_hour(h) for h in ("9h", "17:15", "8 h 30", "08:05")]
    assert hours == ["9:00", "17:15", "8:30", "8:05"]
    for bad in ("demain 9h", "25:00", "midi"):
        with pytest.raises(ToolError):
            tasks.parse_hour(bad)


def test_calendar_wording():
    pick_up = Task(1, "reminder", next_run=at(8, 17, 15), created=NOW, message="Aller chercher Léo.",
                   days=list(range(7)), hours=["17:15"], catch_up="none")  # fmt: skip
    assert tasks.describe(pick_up, NOW) == "rappel « Aller chercher Léo. » tous les jours à 17:15"
    assert tasks.headline(pick_up, NOW) == "1. Rappel tous les jours à 17:15 : Aller chercher Léo."
    shown = dict(tasks.details(pick_up, NOW))
    assert shown["Prochaine fois"] == "Aujourd'hui à 17:15"
    assert shown["Fin"] == "Aucune, jusqu'à son annulation"
    assert shown["Rattrapage"] == "PC en veille ou éteint à cette heure-là : sautée"
    mails = Task(2, "tool", next_run=at(9, 9), created=NOW, tool="disk_usage", days=[0, 1, 2, 3, 4],
                 hours=["8:00", "17:00"], catch_up="day")  # fmt: skip
    assert tasks.headline(mails, NOW) == "2. Vérification en semaine à 8:00 et 17:00 : espace disque"
    shown = dict(tasks.details(mails, NOW))
    assert shown["Prochaine fois"] == "Demain à 9:00" and shown["Ce qu'elle dit"] == "Annonce le résultat"
    assert shown["Rattrapage"] == (
        "PC en veille ou éteint à cette heure-là : faite au réveil dans la journée, sinon sautée"
    )
    bugs = Task(3, "request", next_run=NOW, created=NOW, request="regarde les bugs", days=[0, 3],
                hours=["16:00"], any_hour=True, catch_up="next")  # fmt: skip
    assert tasks.headline(bugs, NOW) == "3. Demande le lundi et le jeudi vers 16:00 : regarde les bugs"
    bugs.next_run = at(10, 16)
    shown = dict(tasks.details(bugs, NOW))
    assert shown["Ce qu'elle fait"] == "Refait la demande « regarde les bugs » par le modèle"
    assert shown["Prochaine fois"] == "Jeudi 10/12 à 16:00"
    assert shown["Rattrapage"] == "PC en veille ou éteint à ce moment-là : faite à son réveil"
    weekly = {"tool": "wipe", "arguments": {}, "days": "chaque lundi", "hours": ["9h"]}
    assert tasks.scheduled_request(weekly) == "chaque lundi à 9:00 : wipe"


def test_a_time_that_matters_is_skipped_when_missed(tmp_path):
    """« Tous les jours à 17 h 15, rappelle-moi d'aller chercher mon fils »: asleep at 17:15,
    too late at 19:00: a notification, not read aloud."""
    s, clock, _, said, _ = scheduler(tmp_path)
    s.add(Task(0, "reminder", next_run=at(8, 17, 15), created=NOW, message="Aller chercher Léo.",
               days=list(range(7)), hours=["17:15"], catch_up="none"))  # fmt: skip
    tick(s, clock, at(8, 17, 15) - clock.now)
    assert said == [("Rappel", "Aller chercher Léo.", "Aller chercher Léo.")]
    (task,) = s.tasks()
    assert task.next_run == at(9, 17, 15)
    tick(s, clock, at(9, 19, 0) - clock.now)  # woke up the next day at 19:00
    assert len(said) == 1  # caught up a little after waking up
    settle(s, clock)
    title, message, spoken = said[1]
    assert title == "Tâche manquée" and spoken == ""
    assert message.startswith("Prévue à 17:15, le PC était en veille ou éteint : rappel « Aller chercher")
    assert s.tasks()[0].next_run == at(10, 17, 15)
    tick(s, clock, at(10, 17, 20) - clock.now)  # five minutes late: still said, with its time
    settle(s, clock)
    assert said[2][2] == "Rappel prévu à 17:15 : Aller chercher Léo."


def test_a_time_that_can_wait_is_caught_up_once_within_its_limit(tmp_path):
    """« Vérifie mes mails à 9 h », caught up within the day; three days off: done once."""
    s, clock, hub, said, _ = scheduler(tmp_path, "3 messages", "4 messages", "5 messages")
    s.add(Task(0, "tool", next_run=at(9, 9), created=NOW, tool="mails", days=list(range(7)),
               hours=["9:00"], catch_up="day"))  # fmt: skip
    tick(s, clock, at(9, 9, 10) - clock.now)  # woke up at 9:10
    assert hub.calls == []
    settle(s, clock)
    assert said == [("Tâche n° 1", "3 messages", "3 messages")]
    assert s.tasks()[0].next_run == at(10, 9)
    tick(s, clock, at(13, 20) - clock.now)  # off from the 10th to the 13th, 20:00
    settle(s, clock)
    assert len(hub.calls) == 2 and said[1][1] == "4 messages"  # the 13th's, once
    assert s.tasks()[0].next_run == at(14, 9)
    tick(s, clock, at(15, 0, 30) - clock.now)  # the 14th missed, woken after midnight: too late
    settle(s, clock)
    assert len(hub.calls) == 2 and said[2][0] == "Tâche manquée"
    hour = Task(0, "tool", next_run=at(15, 9), created=NOW, tool="mails", days=list(range(7)),
                hours=["9:00"], catch_up="hour")  # fmt: skip
    assert tasks.catch_up_end(hour, at(15, 9)) == at(15, 10)


def test_a_task_given_no_time_runs_once_a_day_whenever_the_computer_is_on(tmp_path):
    """« Tous les jours, regarde les bugs » said at 16:00: done now, then at 16:00; missed:
    done on waking up, never twice the same day."""
    s, clock, _, said, requests = scheduler(tmp_path)
    server = tasks.build_server(s)
    text = str(asyncio.run(server.call_tool("schedule_request", {"request": "regarde les bugs",
                                                                 "days": "tous les jours"})))  # fmt: skip
    assert "tous les jours vers 16:00" in text and "faite à son réveil" in text and "annule" in text
    tick(s, clock, 0)
    assert requests == ["regarde les bugs"]
    assert s.tasks()[0].next_run == at(9, 16)
    tick(s, clock, at(9, 22) - clock.now)  # asleep at 16:00 on the 9th, woke up at 22:00
    settle(s, clock)
    assert len(requests) == 2
    tick(s, clock, at(11, 10) - clock.now)  # the 10th missed altogether, woke up on the 11th at 10:00
    settle(s, clock)
    assert len(requests) == 3 and s.tasks()[0].next_run == at(11, 16)
    tick(s, clock, at(11, 16) - clock.now)  # already done today
    assert len(requests) == 3 and s.tasks()[0].next_run == at(12, 16)
    tick(s, clock, at(12, 16) - clock.now)
    assert len(requests) == 4
    assert not [t for t in said if t[0] == "Tâche manquée"]


def test_calendar_kept_across_a_restart(tmp_path):
    s, *_ = scheduler(tmp_path)
    s.add(Task(0, "reminder", next_run=at(9, 9), created=NOW, message="Café.", days=[1, 2],
               hours=["9:00"], catch_up="hour"))  # fmt: skip
    s2, clock2, _, said, _ = scheduler(tmp_path)
    (task,) = s2.tasks()
    assert (task.days, task.hours, task.catch_up) == ([1, 2], ["9:00"], "hour")
    clock2.now = at(9, 9, 30)  # started at 9:30
    asyncio.run(s2.run_due())
    assert said == []
    settle(s2, clock2)
    assert said == [("Rappel", "Rappel prévu à 9:00 : Café.", "Rappel prévu à 9:00 : Café.")]
    assert s2.tasks()[0].next_run == at(15, 9)  # Wednesday, then Tuesday


def test_summer_time_keeps_the_time_of_day(monkeypatch):
    import time as clock_module

    monkeypatch.setenv("TZ", "Europe/Paris")
    clock_module.tzset()
    try:
        before = datetime(2027, 3, 27, 10, 0).timestamp()
        after = tasks.next_slot(list(range(7)), ["9:00"], before)
        assert datetime.fromtimestamp(after) == datetime(2027, 3, 28, 9, 0)
        assert after - before == 22 * 3600  # 23 hours on the clock, the night an hour shorter
    finally:
        monkeypatch.delenv("TZ")
        clock_module.tzset()


def test_calendar_tools(tmp_path):
    clock = Clock()
    s, results = call_tools(tmp_path, [
        ("schedule_reminder", {"message": "Aller chercher Léo.", "days": "tous les jours", "at": "17h15"}),
        ("schedule_tool", {"tool": "status", "arguments": {"name": "mail"}, "days": ["en semaine"],
                           "hours": ["8:00", "13:00"], "catch_up": "hour"}),
        ("schedule_tool", {"tool": "wipe", "arguments": {"target": "x"}, "days": "tous les jours"}),
        ("schedule_reminder", {"message": "x", "days": "tous les jours", "every_minutes": 5}),
        ("schedule_tool", {"tool": "status", "arguments": {"name": "bugs"}, "report": "new",
                           "days": "chaque semaine"}),
        ("schedule_reminder", {"message": "x", "days": "parfois"}),
    ], clock)  # fmt: skip
    pick_up, check, repeat_wipe, mixed, watch, unreadable = results
    assert pick_up.text == (
        "Tâche n° 1 programmée : rappel « Aller chercher Léo. » tous les jours à 17:15. PC en veille ou "
        "éteint à cette heure-là : sautée. Sans fin : jusqu'à ce qu'on l'annule. Dis-le à l'utilisateur, "
        "il peut le changer."
    )
    assert "en semaine à 8:00 et 13:00" in check.text and "dans l'heure" in check.text
    assert repeat_wipe.is_error and "ne peut pas être répété" in repeat_wipe.text
    assert mixed.is_error and "every_minutes" in mixed.text
    assert not watch.is_error and unreadable.is_error
    first, second, third = s.tasks()
    assert first.catch_up == "none" and first.next_run == at(8, 17, 15)
    assert second.next_run == at(9, 8) and second.until == 0
    assert third.days == [1] and third.keep and not third.primed and third.next_run == clock.now


def test_a_calendar_watch_reads_its_reference_at_once_and_goes_on(tmp_path):
    results = ("Bugs :\n- a", "Bugs :\n- a", "Bugs :\n- a\n- b", "Bugs :\n- a")
    s, clock, hub, said, _ = scheduler(tmp_path, *results)
    s.add(Task(0, "tool", next_run=NOW, created=NOW, tool="bugs", report="new", keep=True, primed=False,
               days=list(range(7)), hours=["16:00"], any_hour=True, catch_up="next"))  # fmt: skip
    tick(s, clock, 0)  # the reference: today's, nothing said
    assert len(hub.calls) == 1 and said == [] and s.tasks()[0].next_run == at(9, 16)
    tick(s, clock, at(9, 16) - clock.now)
    tick(s, clock, at(10, 16) - clock.now)
    assert said == [("Tâche n° 1", "- b", "b")]
    tick(s, clock, at(11, 16) - clock.now)
    assert len(s.tasks()) == 1  # by the calendar: goes on after reporting
