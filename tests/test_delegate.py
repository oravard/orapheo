"""Work handed over to Claude Code (agent/delegate.py), with a program playing Claude Code: the
events are those seen from the real one (2.1.319, 25 December 2026)."""

import asyncio
import json
import sys
import time

import pytest

from orapheo.agent import delegate
from orapheo.agent.agent import CONFIRMED, INVALID, REFUSED, Agent, system_prompt
from orapheo.agent.conversation import Conversation
from orapheo.agent.delegate import DONE, FAILED, NEEDS_USER, PARTLY, RUNNING, STOPPED, Work, Works
from orapheo.agent.journal import ActionJournal, action_request, read_journal
from orapheo.agent.llm import ToolCall
from orapheo.agent.permissions import Policy
from orapheo.agent.tools import ServerSpec, ToolHub
from orapheo.config import ClaudeCodeConfig, Config, PermissionsConfig, load_config, save_config

FAKE = """#!{python}
import json, os, sys, time
work = sys.stdin.read()
with open(os.environ["FAKE_CLAUDE_LOG"], "a") as f:
    f.write(json.dumps({{"args": sys.argv[1:], "work": work, "cwd": os.getcwd(),
                        "marks": [k for k in os.environ if k.startswith("CLAUDECODE")]}}) + "\\n")
def say(**event): print(json.dumps(event), flush=True)
if "vieux" in work:
    sys.exit("error: unknown option '--permission-prompts'")
say(type="system", subtype="init", session_id="s1", permissionMode="auto")
print("not json", flush=True)
if "limite" in work:
    say(type="result", is_error=True, result="You've hit your session limit · resets 8pm")
    sys.exit(1)
say(type="assistant", message={{"content": [{{"type": "tool_use", "name": "Edit",
    "input": {{"file_path": os.getcwd() + "/stats.py"}}}}]}})
say(type="assistant", message={{"content": [{{"type": "tool_use", "name": "Bash",
    "input": {{"command": "python3 -m unittest"}}}}]}})
if "long" in work:
    time.sleep(30)
if "bref" in work:
    time.sleep(0.5)
status = "needs_user" if "question" in work else "partly" if "partie" in work else "done"
out = None if "sans résumé" in work else {{"spoken": "Fait : " + work, "status": status}}
say(type="result", subtype="success", is_error=False, result="Texte complet.", structured_output=out)
"""

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the fake program is a script")


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("ORAPHEO_PROJECT_DIRS", raising=False)
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(tmp_path / "calls.jsonl"))
    for name in ("Orapheo", "site web"):
        (tmp_path / "workspace" / name).mkdir(parents=True)
    program = tmp_path / "claude"
    program.write_text(FAKE.format(python=sys.executable))
    program.chmod(0o755)
    return tmp_path


def make(home, **config):
    said = []
    works = Works(
        announce=lambda *a: said.append(a),
        config=ClaudeCodeConfig(enabled=True, **config),
        path=home / "claude_code.json",
        program=lambda: str(home / "claude"),
    )
    works.journal = ActionJournal(home / "actions.jsonl")
    works.conversation = Conversation()
    return works, said


def calls(home):
    return [json.loads(line) for line in (home / "calls.jsonl").read_text().splitlines()]


async def until(condition, timeout=8.0):
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, "too long"
        await asyncio.sleep(0.02)


def test_work_done_announced_and_followed(home):
    works, said = make(home)

    async def main():
        told = works.start("corrige le bogue", "~/workspace/Orapheo", False)
        assert "arrière-plan" in told and works.running
        await until(lambda: not works.running)
        works.start("ajoute un test", "", True)
        await until(lambda: not works.running)

    asyncio.run(main())
    first, second = calls(home)
    assert first["work"] == "corrige le bogue" and first["cwd"] == str(home / "workspace" / "Orapheo")
    assert "--resume" not in first["args"]
    assert second["args"][second["args"].index("--resume") + 1] == "s1"
    assert second["cwd"] == first["cwd"]
    assert said[0] == (
        "Claude Code a terminé — Orapheo",
        "Fait : corrige le bogue",
        "Claude a terminé. Fait : corrige le bogue",
    )
    assert works.last.status == DONE and works.last.files == ["stats.py"] and works.last.actions == 2
    assert "Fichiers modifiés (au moins) : stats.py" in works.describe() and "terminé" in works.describe()
    assert "Claude Code a terminé" in works.conversation.recent()[-1].answer
    record = read_journal(home / "actions.jsonl")[-1]
    assert record["request"] == "Travail confié à Claude Code (~/workspace/Orapheo) : corrige le bogue"


def test_command_line_guards(home):
    line = delegate.command_line("claude", ClaudeCodeConfig(), language="en", session="", own_settings=False)
    text = " ".join(line)
    assert "--permission-mode auto --permission-prompts none --strict-mcp-config" in text
    assert "--setting-sources user" in text and "--model" not in line and "in English" in text
    denied = line[line.index("--disallowedTools") + 1 :]
    assert {"Bash(git commit *)", "Bash(git push *)", "RemoteTrigger"} <= set(denied)
    config = ClaudeCodeConfig(mode="acceptEdits", model="opus")
    line = delegate.command_line("claude", config, language="fr", session="s", own_settings=True)
    assert "acceptEdits" in line and "opus" in line and "--setting-sources" not in line


def test_folder_settings_only_when_trusted(home):
    folder = home / "workspace" / "Orapheo"
    assert not delegate.trusted(folder)
    projects = {str(home / "workspace"): {"hasTrustDialogAccepted": True}, str(folder): {}}
    (home / ".claude.json").write_text(json.dumps({"projects": projects}))
    assert delegate.trusted(folder) and not delegate.trusted(home)
    (home / ".claude.json").write_text("[]")
    assert not delegate.trusted(folder)


def test_question_partial_and_failures(home):
    works, said = make(home)

    async def run(work):
        works.start(work, "~/workspace/Orapheo", False)
        await until(lambda: not works.running)
        return works.last.status, said[-1][2]

    async def main():
        assert await run("pose une question") == (
            NEEDS_USER,
            "Claude a une question. Fait : pose une question",
        )
        assert (await run("une partie"))[0] == PARTLY
        assert await run("sans résumé") == (DONE, "Claude a terminé. Texte complet.")
        status, spoken = await run("limite")
        assert status == FAILED and "limite de votre forfait" in spoken and "resets 8pm" in spoken
        status, spoken = await run("vieux")
        assert status == FAILED and "claude update" in spoken

    asyncio.run(main())
    assert "connecté" in delegate.failure_text("Not logged in · Please run /login")


def test_stop_and_one_at_a_time(home):
    works, said = make(home)

    async def main():
        assert "ne travaille pas" in await works.stop()
        works.start("long travail", "~/workspace/Orapheo", False)
        await until(lambda: works.last.actions == 2)
        assert "en cours" in works.describe() and "python3 -m unittest" in works.describe()
        assert "un seul travail" in await works.prepare({"work": "autre", "folder": "site web"})
        assert "gardée" in works.start("et un test", "", True)
        start = time.monotonic()
        told = await works.stop()
        assert time.monotonic() - start < 5
        assert "stats.py" in told and not works.running

    asyncio.run(main())
    assert works.last.status == STOPPED and works.waiting == [] and said == []
    assert len(calls(home)) == 1  # the waiting instruction is not run


def test_instruction_kept_while_it_works(home):
    works, said = make(home)

    async def main():
        works.start("bref travail", "~/workspace/Orapheo", False)
        await until(lambda: works.last.session)
        works.start("et un test", "", True)
        await until(lambda: not works.running)

    asyncio.run(main())
    assert [c["work"] for c in calls(home)] == ["bref travail", "et un test"]
    assert "--resume" in calls(home)[1]["args"] and len(said) == 2


def test_interrupted_by_the_assistant_said_at_its_next_start(home):
    works, said = make(home)

    async def main():
        works.start("long travail", "~/workspace/Orapheo", False)
        await until(lambda: works.last.session)
        await works.close()

    asyncio.run(main())
    assert said == [] and json.loads((home / "claude_code.json").read_text())["status"] == RUNNING
    again, said = make(home)
    again.opened()
    assert "interrompu" in said[0][2] and again.last.status == STOPPED
    third, said = make(home)
    third.opened()  # said once
    assert said == []
    assert asyncio.run(third.prepare(arguments := {"work": "continue", "follow": "true"})) == ""
    assert arguments["folder"] == "~/workspace/Orapheo"


def test_folder_found_before_asking(home):
    works, _said = make(home)

    async def ask(**arguments):
        return await works.prepare(arguments), arguments.get("folder")

    async def main():
        assert await ask(work="x", folder="orapheo") == ("", "~/workspace/Orapheo")
        assert await ask(work="x", folder="site-web") == ("", "~/workspace/site web")
        assert "Projets connus : Orapheo, site web" in (await ask(work="x", folder="bidule"))[0]
        assert "personnel" in (await ask(work="x", folder="~"))[0]
        assert "personnel" in (await ask(work="x", folder="/"))[0]
        assert "introuvable" in (await ask(work="x", folder="~/nulle part"))[0]
        assert "Quel projet" in (await ask(work="x"))[0]
        assert "vide" in (await ask(work=" "))[0]
        assert "Aucun travail à poursuivre" in (await ask(work="x", follow=True))[0]

        async def editor():
            return "Dossiers de la fenêtre : ~/workspace/Orapheo\nAucun fichier actif."

        works.editor_state = editor
        assert await ask(work="x") == ("", "~/workspace/Orapheo")
        works.program = lambda: ""
        assert "pas installé" in (await ask(work="x"))[0]

    asyncio.run(main())
    assert delegate.folders_of_editor("Dossiers de la fenêtre : ~/a, ~/b\n…") == ["~/a", "~/b"]
    assert delegate.folders_of_editor("Aucun dossier ouvert dans cette fenêtre.") == []
    assert delegate.folders_of_editor(None) == []


def test_no_mark_of_a_claude_session(monkeypatch):
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "x")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/c")
    env = delegate.child_env()
    assert "CLAUDECODE" not in env and "CLAUDE_CODE_SESSION_ID" not in env
    assert env["CLAUDE_CONFIG_DIR"] == "/c"
    monkeypatch.delenv("CLAUDECODE")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "t")  # the user's own
    assert delegate.child_env()["CLAUDE_CODE_OAUTH_TOKEN"] == "t"


@pytest.mark.parametrize("answer", ["yes", "no"])
def test_always_asked_with_its_folder(home, answer):
    """Even to a model allowed everything; « pour la session » does not hold."""
    works, _said = make(home)
    asked = []

    async def confirm(action, tool):
        asked.append((action_request(action), action.why, action.for_session))
        return answer

    async def main():
        specs = [ServerSpec(delegate.SERVER, "", instance=delegate.build_server(works))]
        async with ToolHub(specs) as hub:
            policy = Policy(PermissionsConfig(models={"m": {"risky": "allow"}}))
            agent = Agent(None, hub, policy=policy, confirm=confirm)
            agent.works = works
            results = []
            for arguments in (
                {"work": "corrige le bogue", "folder": "orapheo"},
                {"work": "x", "folder": "zzz"},
            ):
                call = ToolCall("1", "delegate_work", arguments, json.dumps(arguments))
                results.append(await agent._execute(call, "m", lambda *a: None))
            await until(lambda: not works.running)
            return results

    done, unknown = asyncio.run(main())
    assert unknown.decision == INVALID and len(asked) == 1  # no such project: not asked
    request, why, for_session = asked[0]
    assert request == "confier à Claude Code, dans « ~/workspace/Orapheo » : « corrige le bogue »"
    assert "Anthropic" in why and not for_session
    assert done.decision == (CONFIRMED if answer == "yes" else REFUSED)
    assert (home / "calls.jsonl").exists() == (answer == "yes")


def test_durations():
    assert [delegate._lasted(s) for s in (-1, 3.04, 59, 125, 3900)] == [
        "0 s",
        "3 s",
        "59 s",
        "2 min",
        "1 h 05",
    ]


def test_denied_to_a_model_without_profile():
    assert Policy(PermissionsConfig()).level("x", "delegate_work", delegate.SERVER, True) == "deny"


def test_rule_and_settings(tmp_path):
    assert "delegate_work" in system_prompt(delegate=True) and "delegate_work" not in system_prompt()
    assert not Config().claude_code.enabled and Config().claude_code.mode == "auto"
    config = Config(claude_code=ClaudeCodeConfig(enabled=True, mode="acceptEdits"))
    save_config(config, tmp_path / "c.toml")
    assert load_config(tmp_path / "c.toml").claude_code == config.claude_code


def test_damaged_store_ignored(home):
    (home / "claude_code.json").write_text("{")
    assert make(home)[0].last is None
    (home / "claude_code.json").write_text(json.dumps({"folder": "/x", "work": "w", "later": 1}))
    assert make(home)[0].last == Work("/x", "w")
