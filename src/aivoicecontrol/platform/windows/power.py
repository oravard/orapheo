"""Power on Windows: sleep, hibernate, shut down, restart, log out, now or later, and keeping
the computer awake for a while.

What waits is a small process of its own (``python -m aivoicecontrol.platform.windows.power``),
started apart from the assistant: it waits, then acts (or, to keep the computer awake, holds
``SetThreadExecutionState`` while it lives). Cancelling stops it. Its pid and what it does are
written in the runtime folder (``power.json``, ``awake.json``), as systemd's transient units
are on Linux.
"""

from __future__ import annotations

import ctypes
import json
import subprocess
import sys
import time
from pathlib import Path

import psutil

from aivoicecontrol.appdirs import runtime_dir

ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
CREATE_BREAKAWAY_FROM_JOB = 0x01000000  # outlives the assistant when it is closed
EWX_LOGOFF = 0


def capabilities() -> dict[str, bool]:
    """What this computer allows: sleep, hibernation."""
    info = (ctypes.c_ubyte * 128)()
    if not ctypes.WinDLL("powrprof").GetPwrCapabilities(ctypes.byref(info)):
        return {}
    # SYSTEM_POWER_CAPABILITIES: SystemS1…S4 at 3…6, HiberFilePresent at 8, AoAc (modern standby) at 20
    return {"suspend": any(info[3:6]) or bool(info[20]), "hibernate": bool(info[6] and info[8])}


def act(action: str) -> None:
    """Now."""
    if action in ("suspend", "hibernate"):
        ctypes.WinDLL("powrprof").SetSuspendState(action == "hibernate", False, False)
    elif action in ("poweroff", "reboot"):
        subprocess.run(["shutdown.exe", "/s" if action == "poweroff" else "/r", "/t", "0"], check=False)
    elif action == "logout":
        ctypes.WinDLL("user32").ExitWindowsEx(EWX_LOGOFF, 0)
    else:
        raise ValueError(action)


# --- the waiting process ------------------------------------------------------------------------


def _state_file(kind: str) -> Path:
    return runtime_dir() / f"{kind}.json"


def _waiting(kind: str) -> tuple[psutil.Process, dict] | None:
    try:
        state = json.loads(_state_file(kind).read_text(encoding="utf-8"))
        process = psutil.Process(state["pid"])
        if abs(process.create_time() - state["created"]) > 1:
            return None  # another program got the pid since
        return process, state
    except (OSError, ValueError, KeyError, psutil.Error):
        return None


def scheduled(kind: str) -> str | None:
    """What is waiting (« extinction à 23:30 »), None if nothing."""
    found = _waiting(kind)
    return found[1]["description"] if found else None


def stop(kind: str) -> bool:
    """Stop what is waiting. True if something was."""
    found = _waiting(kind)
    _state_file(kind).unlink(missing_ok=True)
    if found is None:
        return False
    try:
        found[0].kill()
    except psutil.Error:
        return False
    return True


def _python() -> str:
    """pythonw.exe beside the interpreter: no console window."""
    windowed = Path(sys.executable).with_name("pythonw.exe")
    return str(windowed if windowed.is_file() else sys.executable)


def start(kind: str, action: str, seconds: float, description: str) -> None:
    """``kind`` « power » (``action`` done after ``seconds``) or « awake » (kept awake that long)."""
    stop(kind)
    command = [_python(), "-m", "aivoicecontrol.platform.windows.power", action, str(int(seconds))]
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
    options = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    try:
        process = subprocess.Popen(command, creationflags=flags | CREATE_BREAKAWAY_FROM_JOB, **options)
    except OSError:  # the assistant's job does not allow it: lives as long as the assistant
        process = subprocess.Popen(command, creationflags=flags, **options)
    path = _state_file(kind)
    path.parent.mkdir(parents=True, exist_ok=True)
    created = psutil.Process(process.pid).create_time()
    path.write_text(json.dumps({"pid": process.pid, "created": created, "description": description}),
                    encoding="utf-8")  # fmt: skip


def main(argv: list[str]) -> None:
    action, seconds = argv[0], int(argv[1])
    if action == "awake":
        ctypes.WinDLL("kernel32").SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
        time.sleep(seconds)
        return
    time.sleep(seconds)
    act(action)


if __name__ == "__main__":
    main(sys.argv[1:])
