import json
import os
from datetime import datetime

import pytest

from orapheo.agent.agent import Action, AgentResult
from orapheo.agent.journal import (
    MAX_RESULT_CHARS,
    ActionJournal,
    account,
    action_label,
    default_journal_path,
    describe_action,
    notification,
    read_journal,
    to_record,
)


def sample_result():
    return AgentResult(
        request="mets brouillon.txt à la corbeille et ouvre Documents",
        answer="C'est fait.",
        actions=[
            Action(
                "trash_path",
                {"path": "~/Documents/brouillon.txt"},
                "Action refusée",
                False,
                0.001,
                "m",
                "refused",
            ),
            Action("open_path", {"path": "~/Documents"}, "Ouvert : ~/Documents", True, 0.02, "m", "auto"),
            Action("wipe", {}, "x" * (MAX_RESULT_CHARS + 50), True, 0.1, "vendor/m2:free", "confirmed"),
        ],
        models=["m", "m", "vendor/m2:free"],
        llm_s=[1.2, 0.8, 30.5],
        fallbacks=["m: HTTP 429 Provider returned error"],
        turns=3,
        duration_s=2.345,
    )


def test_record_and_read_back(tmp_path):
    path = tmp_path / "sub" / "actions.jsonl"
    journal = ActionJournal(path)
    journal.record(sample_result())
    journal.record(AgentResult(request="raconte une blague", answer="…", models=["m"], turns=1))
    path.open("a", encoding="utf-8").write("ligne abîmée\n")
    records = read_journal(path)
    assert [r["request"] for r in records] == ["raconte une blague", sample_result().request]  # latest first
    first = records[1]
    assert first["models"] == ["m", "vendor/m2:free"] and first["duration_s"] == 2.35
    assert first["fallbacks"] == ["m: HTTP 429 Provider returned error"]
    assert first["llm_s"] == [1.2, 0.8, 30.5]
    assert first["actions"][0] == {
        "tool": "trash_path",
        "arguments": {"path": "~/Documents/brouillon.txt"},
        "result": "Action refusée",
        "ok": False,
        "duration_s": 0.001,
        "model": "m",
        "decision": "refused",
    }
    assert first["actions"][2]["result"].endswith(" […]")
    assert read_journal(path, limit=1)[0]["request"] == "raconte une blague"
    assert read_journal(tmp_path / "absent.jsonl") == []


def test_journal_failure_is_not_fatal(tmp_path, caplog):
    blocker = tmp_path / "file"
    blocker.write_text("", encoding="utf-8")
    ActionJournal(blocker / "actions.jsonl").record(sample_result())
    assert "Journal not written" in caplog.text


def test_default_path_is_in_the_state_dir():
    assert os.environ["XDG_STATE_HOME"] in str(default_journal_path())


def test_record_time():
    assert to_record(sample_result(), datetime(2026, 12, 3, 10, 0, 5))["time"] == "2026-12-03T10:00:05"


def test_account_is_built_from_actions_not_from_the_answer():
    text = account(sample_result())
    assert text.splitlines() == [
        "2 action(s) effectuée(s) sur 3 demandée(s).",
        "- mise à la corbeille « ~/Documents/brouillon.txt » : refusé par l'utilisateur",
        "- ouverture « ~/Documents » : fait",
        "- wipe : fait",
    ]
    claimed = AgentResult(request="lance Firefox", answer="Voilà, Firefox est lancé.")
    assert account(claimed) == "Aucune action effectuée."


def test_describe_action_from_a_journal_record():
    record = json.loads(json.dumps(to_record(sample_result())))
    assert describe_action(record["actions"][1]) == "ouverture « ~/Documents » : fait"


def test_agent_records_every_request(tmp_path):
    import asyncio

    from test_agent import TEST_SERVER, ScriptedLlm, ToolCall, reply

    from orapheo.agent.agent import Agent
    from orapheo.agent.tools import ToolHub

    journal = ActionJournal(tmp_path / "a.jsonl")

    async def main():
        async with ToolHub([TEST_SERVER]) as hub:
            llm = ScriptedLlm(reply("", ToolCall("1", "add", {"a": 1, "b": 2})), reply("3"))
            await Agent(llm, hub, journal=journal).run("calcule")
            await Agent(ScriptedLlm(), hub, journal=journal).run("échec")  # LLM error: recorded too

    asyncio.run(main())
    records = read_journal(journal.path)
    assert [(r["request"], len(r["actions"]), r["error"]) for r in records] == [
        ("échec", 0, "no more replies"),
        ("calcule", 1, ""),
    ]


def test_tokens_recorded_shown_and_counted(tmp_path):
    import asyncio

    from test_agent import TEST_SERVER, ScriptedLlm, ToolCall, reply

    from orapheo.agent.agent import Agent
    from orapheo.agent.journal import describe_tokens, token_stats
    from orapheo.agent.llm import Usage
    from orapheo.agent.tools import ToolHub

    journal = ActionJournal(tmp_path / "a.jsonl")
    first, second = reply("", ToolCall("1", "add", {"a": 1, "b": 2})), reply("3")
    first.usage = Usage(9000, 100, reasoning=60, cost=0.0, tools=61)
    second.usage = Usage(9500, 20, cached=9000, cost=0.0, tools=61)

    async def main():
        async with ToolHub([TEST_SERVER]) as hub:
            await Agent(ScriptedLlm(first, second), hub, journal=journal).run("calcule")
            await Agent(ScriptedLlm(reply("rien")), hub, journal=journal).run("sans décompte")

    asyncio.run(main())
    plain, record = read_journal(journal.path)
    assert "tokens" not in plain and describe_tokens(plain) == ""
    tokens = record["tokens"]
    assert {k: v for k, v in tokens.items() if k != "turns"} == {
        "in": 18500, "out": 120, "reasoning": 60, "cached": 9000, "cost": 0.0
    }  # fmt: skip
    assert tokens["turns"][0] == {
        "in": 9000,
        "out": 100,
        "reasoning": 60,
        "cost": 0.0,
        "tools": 61,
        "model": "m",
    }
    assert describe_tokens(record) == (
        "18\u202f500 jetons envoyés (dont 9\u202f000 en cache), 120 reçus (dont 60 de réflexion), "
        "61 outils offerts, gratuit"
    )
    stats = "\n".join(token_stats([plain, record]))
    assert "1 demandes envoyées à un modèle, 2 échanges" in stats
    assert "m : 2 échanges, 18\u202f500 envoyés (9\u202f250 par échange)" in stats
    assert token_stats([plain]) == ["Aucune demande avec un décompte de jetons dans le journal."]


def test_requests_grouped_by_kind_of_action():
    from orapheo.agent.journal import request_family, token_stats

    def record(*tools, cost=0.01):
        actions = [{"tool": tool, "server": server} for server, tool in tools]
        turns = [
            {"in": 20000 + 1000 * i, "out": 50, "tools": 70, "model": "m"} for i in range(len(tools) + 1)
        ]
        return {
            "time": "2026-12-19T10:00:00",
            "request": "r",
            "actions": actions,
            "tokens": {"in": sum(t["in"] for t in turns), "out": 50, "cost": cost, "turns": turns},
        }

    editor = record(("vscode", "editor_state"), ("desktop", "read_window"), ("vscode", "editor_read"))
    assert request_family(editor) == "Éditeur VS Code"  # most of its calls
    assert request_family(record(("", "step_done"), ("", "run_macro"))) == "Macros, commandes rapides"
    assert request_family(record(("", "plan_steps"))) == "Sans outil"  # around actions, none done
    assert request_family(record(("desktop", "act"), ("files", "open_path"))) == "Fenêtres, presse-papiers"
    assert request_family(record(("newapp", "do"))) == "newapp"
    stats = "\n".join(token_stats([editor, record(cost=0.02)]))
    assert "Par famille d'action" in stats
    line = next(line for line in stats.splitlines() if line.strip().startswith("Éditeur VS Code"))
    assert "  1  86\u202f000 / 86\u202f000" in line and line.endswith("0.010 $")


# --- window ------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def test_journal_window_shows_requests_and_actions(qapp, tmp_path):
    from orapheo.ui.journal import JournalWindow

    path = tmp_path / "actions.jsonl"
    window = JournalWindow(path)  # no file yet
    assert window.tree.topLevelItemCount() == 0
    ActionJournal(path).record(sample_result())
    window.reload()
    item = window.tree.topLevelItem(0)
    assert item.text(3) == "3 action(s)" and item.childCount() == 3
    assert item.text(2) == "m, m2:free (repli)"
    assert "HTTP 429" in item.toolTip(2)
    refused = item.child(0)
    assert refused.text(1).startswith("✗ mise à la corbeille")
    assert refused.text(2) == "m" and refused.text(3) == "refusé par l'utilisateur"
    assert item.child(1).text(1).startswith("✓ ouverture")
    assert item.child(2).text(2) == "m2:free" and item.child(2).toolTip(2) == "vendor/m2:free"
    assert "1 demande(s), 3 action(s)" in window.summary.text()
    window.close()


def test_notification_shows_answer_then_what_was_really_done():
    text = notification(sample_result())
    assert text.splitlines() == [
        "C'est fait.",
        "✗ mise à la corbeille « ~/Documents/brouillon.txt » : refusé par l'utilisateur",
        "✓ ouverture « ~/Documents » : fait",
        "✓ wipe : fait",
    ]
    assert action_label(sample_result().actions[0]) == "mise à la corbeille « ~/Documents/brouillon.txt »"


def test_notification_without_action_or_with_error():
    assert (
        notification(AgentResult("blague", answer="Une blague.")) == "Une blague.\nAucune action effectuée."
    )
    failed = AgentResult("x", error="No language model answered")
    assert notification(failed).startswith("⚠ No language model answered")
    many = AgentResult("x", answer="ok", actions=[Action("open_path", {}, ok=True)] * 6)
    assert notification(many).splitlines()[-1] == "… et 2 autre(s) (voir le journal)"


def test_notification_without_markdown():
    from orapheo.agent.journal import plain_text

    answer = "## Bilan\nIl reste **320 Go** libres sur `/`.   \n\n\n- `~/.cache/` : 54 Go"
    assert plain_text(answer) == "Bilan\nIl reste 320 Go libres sur /.\n\n- ~/.cache/ : 54 Go"
    assert plain_text("2 * 3 = 6") == "2 * 3 = 6"


def test_voice_details_are_recorded(tmp_path):
    from orapheo.agent.journal import heard_differently

    voice = {"heard": " Ouvre workspace slash surveo.", "audio_s": 2.4, "speech_s": 1.9, "stt_s": 0.31}
    path = tmp_path / "actions.jsonl"
    ActionJournal(path).record(AgentResult("Ouvre workspace/surveo.", answer="ok", voice=voice))
    ActionJournal(path).record(AgentResult("blague", answer="ok"))  # typed: no voice details
    typed, spoken = read_journal(path)
    assert spoken["voice"] == voice and "voice" not in typed
    assert heard_differently(spoken) == " Ouvre workspace slash surveo."
    spoken["voice"]["heard"] = " Ouvre workspace/surveo. "
    assert heard_differently(spoken) == ""


def test_process_and_power_actions_said_plainly():
    from orapheo.agent.journal import action_request

    def said(tool, **args):
        return action_request({"tool": tool, "arguments": args})

    assert said("signal_process", target="firefox", action="kill") == "forcer l'arrêt de « firefox »"
    assert said("signal_process", target="4023", action="suspend") == "suspendre le processus 4023"
    assert said("power_action", action="poweroff", delay_minutes=60) == "éteindre l'ordinateur dans 60 min"
    assert said("power_action", action="suspend") == "mettre l'ordinateur en veille"
