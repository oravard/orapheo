"""Process and session tools: signals on a real child process, session commands simulated."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from orapheo.mcp_servers import processes, session


@pytest.fixture
def child():
    # the base interpreter: on Windows, a venv's python.exe is a launcher starting another one
    proc = subprocess.Popen([sys._base_executable, "-c", "import time; time.sleep(60)"])
    yield proc
    proc.kill()
    proc.wait()


def status(pid: int, wanted: str) -> str:
    for _ in range(50):
        if (now := psutil.Process(pid).status()) == wanted:
            return now
        time.sleep(0.01)
    return now


def test_suspend_resume_and_stop_a_process(child):
    pid = str(child.pid)
    name = psutil.Process(child.pid).name().removesuffix(".exe")
    assert processes.signal_process(pid, "suspend") == f"« {name} » (pid {pid}) : suspendu (1 processus)."
    assert status(child.pid, psutil.STATUS_STOPPED) == psutil.STATUS_STOPPED
    program = next(n for n, prog in processes.snapshot(0).items() if child.pid in {q.pid for q in prog.procs})
    assert f"pid {pid} (suspendu)" in processes.list_processes(name=program, limit=30)
    processes.signal_process(pid, "resume")
    assert status(child.pid, psutil.STATUS_SLEEPING) != psutil.STATUS_STOPPED
    processes.signal_process(pid, "suspend")  # a suspended process still stops on request
    assert processes.signal_process(pid, "terminate") == f"« {name} » (pid {pid}) : arrêté."
    with pytest.raises(ToolError, match="aucun processus"):
        processes.signal_process("999999999", "kill")


def fake(pid, name, exe, ppid, uid=1000):
    owner = {"uids": SimpleNamespace(real=uid)} if processes.OWNER_ATTR == "uids" else {"username": f"u{uid}"}
    return SimpleNamespace(pid=pid, info={"name": name, "exe": exe, "ppid": ppid, **owner})


def test_processes_grouped_by_program():
    procs = [
        fake(10, "firefox", "/usr/lib64/firefox/firefox", 1),
        fake(11, "Isolated Web Co", "/usr/lib64/firefox/firefox", 10),
        fake(12, "bash", "/usr/bin/bash", 10),  # launched from Firefox: its own program
        fake(13, "orapheo", "/usr/bin/python3", 1),
        fake(14, "python", "/usr/bin/python3", 13),  # a tool server: the assistant
    ]
    assert processes._program_names(procs) == {
        10: "firefox",
        11: "firefox",
        12: "bash",
        13: "orapheo",
        14: "orapheo",
    }


def test_session_and_others_processes_refused(monkeypatch):
    monkeypatch.setattr(processes, "_me", lambda: 1000 if processes.OWNER_ATTR == "uids" else "u1000")
    with pytest.raises(ToolError, match="essentiel à la session"):
        processes._check("cosmic-comp", [fake(5, "cosmic-comp", "/usr/bin/cosmic-comp", 1)])
    with pytest.raises(ToolError, match="l'assistant lui-même"):
        processes._check("orapheo", [fake(13, "orapheo", "/usr/bin/python3", 1)])
    with pytest.raises(ToolError, match="un autre utilisateur"):
        processes._check("httpd", [fake(6, "httpd", "/usr/sbin/httpd", 1, uid=0)])
    processes._check("firefox", [fake(10, "firefox", "/usr/lib64/firefox/firefox", 1)])  # allowed


@pytest.fixture
def commands(monkeypatch):
    if os.name == "nt":
        pytest.skip("systemd and logind (Windows: test_windows_session.py)")
    calls = []
    state = {"timer": None}

    def run(args, timeout=5.0):
        calls.append(args)
        out = ""
        if args[:2] == ["busctl", "--system"]:
            out = '{"type":"s","data":["yes"]}'
        elif args[:3] == ["systemctl", "--user", "show"] and "Description" in args:
            out = f"active\nOrapheo : {state['timer']}\n" if state["timer"] else "inactive\n\n"
        elif args[0] == "systemd-run":
            state["timer"] = next(a for a in args if a.startswith("--description=")).split(" : ")[1]
        elif args[:3] == ["systemctl", "--user", "stop"]:
            state["timer"] = None
        return subprocess.CompletedProcess(args, 0, out, "")

    monkeypatch.setattr(session, "run", run)
    monkeypatch.setattr(session.shutil, "which", lambda cmd: f"/usr/bin/{cmd}")
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "COSMIC")
    return calls


def test_power_action_waits_and_can_be_cancelled(commands):
    assert session.power_action("suspend") == "Mise en veille dans 5 s."
    started = next(c for c in commands if c[0] == "systemd-run")
    assert "--on-active=5s" in started and started[-2:] == ["systemctl", "suspend"]
    out = session.power_action("poweroff", delay_minutes=60)
    assert out.startswith("Extinction à ") and "(remplace : mise en veille dans 5 s)" in out
    assert "--on-active=3600s" in [c for c in commands if c[0] == "systemd-run"][-1]
    assert session.cancel_power_action().startswith("Annulé : extinction à ")
    assert session.cancel_power_action() == "Aucune action programmée."


def test_logout_asks_the_desktop(commands):
    session.power_action("logout")
    started = [c for c in commands if c[0] == "systemd-run"][-1]
    assert started[-3:] == ["/com/system76/CosmicSession", "com.system76.CosmicSession", "Exit"]


def test_keep_awake(commands):
    assert session.keep_awake(30).startswith("Pas de mise en veille automatique jusqu'à ")
    started = [c for c in commands if c[0] == "systemd-run"][-1]
    assert "--what=idle:sleep" in started and started[-2:] == ["sleep", "1800"]


def test_command_shortens_paths_in_the_home_folder():
    home = str(Path.home())
    proc = SimpleNamespace(cmdline=lambda: ["python3", f"{home}/workspace/app.py", f"{home}2/x", "-v"])
    assert processes._command(proc) == f"python3 ~/workspace/app.py {home}2/x -v"
