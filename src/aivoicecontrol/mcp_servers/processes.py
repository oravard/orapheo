"""Process tools: the programs using the most memory or processor, and signals sent to them
(stop, force to stop, suspend, resume).

Programs are processes grouped by name (Firefox's dozens of processes count as one program).
Only the user's own processes can receive a signal; those the session needs (compositor,
sound, D-Bus…) and the assistant itself are refused, whatever the model asks.
"""

from __future__ import annotations

import os
import signal
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

import psutil
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from aivoicecontrol.mcp_servers._common import DESTRUCTIVE, READ_ONLY, human_size
from aivoicecontrol.userdirs import display_path, normalize

server = MCPServer("processes", log_level="WARNING")  # expected tool errors are not logged

SAMPLE_S = 0.5  # processor use measured over this time
STOP_WAIT_S = 3.0  # a program asked to stop has this long before being reported still running
MAX_DETAILS = 15  # processes detailed for one program
MAX_COMMAND = 100

# Processes the session needs: stopping or suspending one closes the session, freezes the
# screen or cuts the sound (and the assistant's voice).
ESSENTIAL = {
    "systemd", "init", "dbus-daemon", "dbus-broker", "dbus-broker-launch", "dbus-launch",
    "pipewire", "pipewire-pulse", "wireplumber", "pulseaudio",
    "cosmic-comp", "cosmic-session", "cosmic-panel", "cosmic-greeter", "cosmic-osd",
    "cosmic-settings-daemon", "cosmic-workspaces", "cosmic-bg",
    "gnome-shell", "gnome-session-binary", "gnome-session-service", "gnome-session-ctl",
    "kwin_wayland", "kwin_x11", "plasmashell", "ksmserver",
    "xwayland", "xorg", "x", "gdm", "gdm-wayland-session", "sddm", "lightdm", "login", "sshd",
    "gnome-keyring-daemon", "polkitd", "xdg-desktop-portal", "xdg-permission-store",
    "at-spi-bus-launcher", "at-spi2-registryd",
}  # fmt: skip
ASSISTANT = {"aivc", "aivoicecontrol"}

ACTIONS = {
    "terminate": (signal.SIGTERM, "arrêt demandé"),
    "kill": (signal.SIGKILL, "arrêt forcé"),
    "suspend": (signal.SIGSTOP, "suspendu"),
    "resume": (signal.SIGCONT, "repris"),
}


@dataclass
class Program:
    name: str
    procs: list[psutil.Process] = field(default_factory=list)
    memory: int = 0
    cpu: float = 0.0  # share of the whole machine, %
    stopped: int = 0
    own: bool = True  # all its processes belong to the user


def _name(p: psutil.Process) -> str:
    return p.info.get("name") or str(p.pid)


def _program_names(procs: list[psutil.Process]) -> dict[int, str]:
    """The program each process belongs to: the name of its highest ancestor running the same
    executable. Firefox's content processes (« Isolated Web Co », « WebExtensions ») count as
    Firefox, the assistant's tool servers as the assistant."""
    by_pid = {p.pid: p for p in procs}
    names = {}
    for p in procs:
        top, exe = p, p.info.get("exe")
        while exe and (parent := by_pid.get(top.info.get("ppid") or 0)) is not None and parent is not top:
            if parent.info.get("exe") != exe:
                break
            top = parent
        names[p.pid] = _name(top)
    return names


def snapshot(sample_s: float = SAMPLE_S) -> dict[str, Program]:
    """Running programs by name, with their memory and processor use (kernel threads left out)."""
    procs = []
    psutil.cpu_percent(None)  # starts the measurement of the whole machine
    for p in psutil.process_iter(["name", "exe", "uids", "status", "ppid", "create_time"]):
        try:
            p.cpu_percent(None)  # first call: starts the measurement
            procs.append(p)
        except psutil.Error:
            continue
    if sample_s > 0:
        time.sleep(sample_s)
    cores = psutil.cpu_count() or 1
    uid = os.getuid()
    names = _program_names(procs)
    programs: dict[str, Program] = {}
    for p in procs:
        try:
            cpu = p.cpu_percent(None) / cores
            memory = p.memory_info().rss
        except psutil.Error:
            continue
        if not memory:  # a kernel thread
            continue
        name = names[p.pid]
        program = programs.setdefault(name, Program(name))
        program.procs.append(p)
        program.memory += memory
        program.cpu += cpu
        program.stopped += p.info.get("status") == psutil.STATUS_STOPPED
        uids = p.info.get("uids")
        program.own &= uids is not None and uids.real == uid
    return programs


def _percent(value: float) -> str:
    return (f"{value:.1f}".replace(".", ",") if value < 10 else f"{value:.0f}") + " %"


def _matches(query: str, name: str) -> bool:
    q, n = normalize(query.strip()), normalize(name)
    return bool(q) and (q == n or q in n)


def _command(p: psutil.Process) -> str:
    try:
        args = p.cmdline()
    except psutil.Error:
        return ""
    home = os.path.expanduser("~")
    text = " ".join(display_path(Path(a)) if a.startswith(home) else a for a in args)
    return text if len(text) <= MAX_COMMAND else text[:MAX_COMMAND] + "…"


def _state(program: Program) -> str:
    if program.stopped and program.stopped == len(program.procs):
        return ", suspendu"
    if program.stopped:
        return f", {program.stopped} processus suspendu(s)"
    return ""


def _program_line(program: Program) -> str:
    count = len(program.procs)
    owner = "" if program.own else ", système"
    return (
        f"{program.name} : {human_size(program.memory)} de mémoire, processeur {_percent(program.cpu)}"
        f" ({count} processus{owner}{_state(program)})"
    )


def _details(program: Program) -> list[str]:
    lines = []
    for p in sorted(program.procs, key=lambda p: p.pid)[:MAX_DETAILS]:
        try:
            memory = human_size(p.memory_info().rss)
        except psutil.Error:
            continue
        started = datetime.fromtimestamp(p.info.get("create_time") or 0)
        status = " (suspendu)" if p.info.get("status") == psutil.STATUS_STOPPED else ""
        lines.append(f"  pid {p.pid}{status}, {memory}, lancé le {started:%d/%m à %H:%M} : {_command(p)}")
    if len(program.procs) > MAX_DETAILS:
        lines.append(f"  … et {len(program.procs) - MAX_DETAILS} autre(s)")
    return lines


@server.tool(annotations=READ_ONLY)
def list_processes(
    sort_by: Annotated[
        Literal["memory", "cpu"], Field(description="memory : mémoire ; cpu : processeur")
    ] = "memory",
    name: Annotated[
        str | None, Field(description="Programme cherché (détaille ses processus avec leur pid)")
    ] = None,
    limit: Annotated[int, Field(description="Nombre de programmes", ge=1, le=30)] = 8,
) -> str:
    """Lister les programmes en cours (processus regroupés par nom) qui utilisent le plus de \
mémoire ou de processeur, ou ceux d'un nom donné avec le détail de leurs processus (pid, état, \
commande). Indique les programmes suspendus."""
    programs = snapshot()
    key = (lambda p: -p.memory) if sort_by == "memory" else (lambda p: -p.cpu)
    if name:
        found = sorted((p for p in programs.values() if _matches(name, p.name)), key=key)
        if not found:
            return f"Aucun programme en cours ne s'appelle « {name} »."
        lines = []
        for program in found[:limit]:
            lines.append(_program_line(program))
            lines += _details(program)
        return "\n".join(lines)
    ranked = sorted(programs.values(), key=key)[:limit]
    what = "mémoire" if sort_by == "memory" else "processeur"
    mem = psutil.virtual_memory()
    head = (
        f"Programmes utilisant le plus de {what} (mémoire utilisée en tout : "
        f"{human_size(mem.total - mem.available)} sur {human_size(mem.total)}, "
        f"processeur {_percent(psutil.cpu_percent(None))}) :"
    )
    return "\n".join([head, *(_program_line(p) for p in ranked)])


def _protected_pids() -> set[int]:
    """The assistant: this server and the processes it was started by."""
    pids = set()
    try:
        p: psutil.Process | None = psutil.Process()
        while p is not None:
            pids.add(p.pid)
            p = p.parent()
    except psutil.Error:
        pass
    return pids


def _targets(target: str) -> tuple[str, list[psutil.Process]]:
    """The program's name and its processes: a pid, or a program name."""
    target = target.strip()
    if target.isdigit():
        try:
            p = psutil.Process(int(target))
            p.info = {"name": p.name(), "uids": p.uids(), "ppid": p.ppid()}
            if not p.memory_info().rss:
                raise ToolError(f"le pid {target} est un processus du noyau : refusé")
        except psutil.Error:
            raise ToolError(f"aucun processus n'a le pid {target}") from None
        return p.info["name"], [p]
    programs = snapshot(sample_s=0)
    names = [n for n in programs if normalize(n) == normalize(target)] or [
        n for n in programs if _matches(target, n)
    ]
    if not names:
        raise ToolError(f"aucun programme en cours ne s'appelle « {target} »")
    if len(names) > 1:
        raise ToolError(f"plusieurs programmes correspondent à « {target} » : {', '.join(sorted(names))}")
    return names[0], programs[names[0]].procs


def _check(name: str, procs: list[psutil.Process]) -> None:
    if normalize(name) in ESSENTIAL:
        raise ToolError(
            f"« {name} » est essentiel à la session (l'arrêter ou le suspendre fermerait la session, "
            "figerait l'écran ou couperait le son) : refusé"
        )
    if normalize(name) in ASSISTANT or _protected_pids() & {p.pid for p in procs}:
        raise ToolError("c'est l'assistant lui-même : refusé (le quitter depuis son icône)")
    uid = os.getuid()
    if any(p.info.get("uids") is None or p.info["uids"].real != uid for p in procs):
        raise ToolError(f"« {name} » appartient au système ou à un autre utilisateur : refusé")


@server.tool(annotations=DESTRUCTIVE)
def signal_process(
    target: Annotated[str, Field(description="Nom du programme (ex. firefox) ou pid d'un processus")],
    action: Annotated[
        Literal["terminate", "kill", "suspend", "resume"],
        Field(
            description="terminate : demander l'arrêt (le programme peut enregistrer) ; kill : forcer "
            "l'arrêt (travail non enregistré perdu) ; suspend : figer ; resume : reprendre"
        ),
    ],
) -> str:
    """Arrêter, forcer l'arrêt, suspendre ou reprendre un programme (tous ses processus) ou un \
processus précis (pid, vu avec list_processes). Préférer terminate ; kill seulement si le \
programme ne répond plus. Seulement les programmes de l'utilisateur, jamais ceux de la session."""
    name, procs = _targets(target)
    _check(name, procs)
    sig, done = ACTIONS[action]
    if action == "terminate":  # the main processes: they stop their children themselves
        pids = {p.pid for p in procs}
        procs = [p for p in procs if p.info.get("ppid") not in pids] or procs
    sent = []
    for p in procs:
        try:
            p.send_signal(sig)
            sent.append(p)
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied:
            raise ToolError(f"accès refusé au processus {p.pid} de « {name} »") from None
    if not sent:
        return f"« {name} » n'est plus en cours."
    what = f"« {name} »" + (f" (pid {sent[0].pid})" if target.strip().isdigit() else "")
    if action not in ("terminate", "kill"):
        return f"{what} : {done} ({len(sent)} processus)."
    if action == "terminate":  # a suspended process only handles the request once resumed
        for p in sent:
            try:
                p.send_signal(signal.SIGCONT)
            except psutil.Error:
                continue
    wait_s = STOP_WAIT_S if action == "terminate" else 1.0
    _, alive = psutil.wait_procs(sent, timeout=wait_s)
    if not alive:
        return f"{what} : arrêté."
    hint = " ; forcer l'arrêt (kill) s'il ne répond plus" if action == "terminate" else ""
    return f"{what} : {done}, mais {len(alive)} processus encore en cours après {wait_s:.0f} s{hint}."


if __name__ == "__main__":
    server.run()
