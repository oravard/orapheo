"""The scheduled tasks window (ui/tasks.py): tasks listed, told in full, cancelled once confirmed."""

import os
from datetime import datetime

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from aivoicecontrol.agent.tasks import Scheduler, Task  # noqa: E402
from aivoicecontrol.ui.tasks import TasksWindow  # noqa: E402

NOW = datetime(2026, 12, 8, 16, 0).timestamp()


@pytest.fixture(scope="module")
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def scheduler(tmp_path):
    s = Scheduler(announce=lambda *_: None, path=tmp_path / "tasks.json", clock=lambda: NOW)
    s.add(Task(0, "reminder", next_run=NOW + 5400, created=NOW, message="Sortir le linge."))
    s.add(
        Task(0, "tool", next_run=NOW + 300, created=NOW, tool="list_emails", report="new", keep=True,
             every_s=300, until=NOW + 7200, last_result="- 8/12 15:40 · Jeanne · Devoirs")
    )  # fmt: skip
    return s


@pytest.fixture
def window(qapp, scheduler):
    holder = {"scheduler": scheduler}
    win = TasksWindow(lambda: holder["scheduler"], clock=lambda: NOW)
    win.holder = holder
    win.asked = []
    win.answer = False
    win.ask_cancel = lambda text: win.asked.append(text) or win.answer
    yield win
    win.close()


def lines(win):
    return [win.list.item(i).text() for i in range(win.list.count())]


def test_each_task_listed_and_told_in_full(window):
    assert lines(window) == [
        "1. Rappel à 17:30 : Sortir le linge.",
        "2. Surveillance toutes les 5 minutes : liste des messages reçus",
    ]
    assert window.title.text() == "<b>Tâche n° 1 : rappel</b>"
    assert ("Ce qu'elle fait :", "Dit « Sortir le linge. »") in window.facts_text()
    assert window.result.isHidden()  # a reminder has no result
    window.list.setCurrentRow(1)
    facts = dict(window.facts_text())
    assert facts["Ce qu'elle dit :"] == "Prévient à chaque nouveauté"
    assert facts["Prochaine fois :"] == "Aujourd'hui à 16:05" and facts["Fin :"] == "À 18:00"
    assert not window.result.isHidden()
    assert window.result.toPlainText() == "- 8/12 15:40 · Jeanne · Devoirs"
    assert window.cancel_all_button.isEnabled()


def test_cancelled_once_confirmed(window, scheduler):
    window.list.setCurrentRow(1)
    window.cancel_current()
    assert len(scheduler.tasks()) == 2 and window.asked[0].startswith("Annuler la tâche 2 ?")
    window.answer = True
    window.cancel_current()
    assert [t.id for t in scheduler.tasks()] == [1]
    assert lines(window) == ["1. Rappel à 17:30 : Sortir le linge."]
    assert window.message.text() == "Tâche 2 annulée."
    assert not window.cancel_all_button.isEnabled()  # a single task: « Annuler la tâche »


def test_all_cancelled_once_confirmed(window, scheduler):
    window.cancel_all()
    assert len(scheduler.tasks()) == 2 and window.asked == ["Annuler les 2 tâches programmées ?"]
    window.answer = True
    window.cancel_all()
    assert scheduler.tasks() == [] and lines(window) == []
    assert not window.detail.isEnabled() and window.message.text() == "2 tâches annulées."


def test_follows_the_tasks_made_by_voice_and_keeps_the_one_shown(window, scheduler):
    window.list.setCurrentRow(1)
    scheduler.cancel(1)
    scheduler.add(Task(0, "request", next_run=NOW + 60, created=NOW, request="résume la page"))
    window.refresh()
    assert lines(window)[1] == "2. Surveillance toutes les 5 minutes : liste des messages reçus"
    assert window.list.currentRow() == 1 and window.title.text() == "<b>Tâche n° 2 : surveillance</b>"


def test_voice_commands_not_started(window):
    window.holder["scheduler"] = None
    window.refresh()
    assert lines(window) == [] and not window.detail.isEnabled()
    assert window.message.text().startswith("Commandes vocales non démarrées")
