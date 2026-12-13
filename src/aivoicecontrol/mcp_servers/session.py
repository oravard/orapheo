"""Session tools: lock the screen, put the computer to sleep, shut it down, restart it, log out
(now or later), keep it awake for a while, what prevents it from sleeping, and the sound volume.

Through systemd-logind (``loginctl``, ``systemctl``). Every power action goes through a
transient systemd timer of the user (``aivc-power``): it waits a few seconds even when asked
« now », so that the assistant's answer is heard before the screen goes black, and a later
one can be cancelled. Logging out asks the desktop (COSMIC, GNOME, KDE), so that programs
close properly; ``loginctl terminate-session`` only as a last resort.

Windows: the same tools through Windows itself (platform/windows/power.py, audio.py): a small
waiting process of ours stands for systemd's timers.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from typing import Annotated, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from aivoicecontrol.mcp_servers._common import DESTRUCTIVE, OPENS, READ_ONLY

WINDOWS = os.name == "nt"

server = MCPServer("session", log_level="WARNING")  # expected tool errors are not logged

COMMAND_TIMEOUT_S = 5.0
POWER_UNIT = "aivc-power"
AWAKE_UNIT = "aivc-awake"
NOW_DELAY_S = 5  # « now »: the answer is heard first
MAX_DELAY_MIN = 24 * 60

POWER = {  # action: (systemctl verb, French phrase, logind's Can… method)
    "suspend": ("suspend", "mise en veille", "CanSuspend"),
    "hibernate": ("hibernate", "mise en veille prolongée (hibernation)", "CanHibernate"),
    "poweroff": ("poweroff", "extinction", "CanPowerOff"),
    "reboot": ("reboot", "redémarrage", "CanReboot"),
    "logout": ("", "déconnexion de la session", ""),
}

LOGIND = ["org.freedesktop.login1", "/org/freedesktop/login1", "org.freedesktop.login1.Manager"]


def run(args: list[str], timeout: float = COMMAND_TIMEOUT_S) -> subprocess.CompletedProcess[str] | None:
    """The finished command; None when it is missing or takes too long."""
    if shutil.which(args[0]) is None:
        return None
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _logind(method: str) -> str | None:
    """A logind answer with a single string (« yes », « no », « challenge »…)."""
    done = run(["busctl", "--system", "--json=short", "call", *LOGIND, method])
    if done is None or done.returncode != 0:
        return None
    try:
        return json.loads(done.stdout)["data"][0]
    except (ValueError, KeyError, IndexError):
        return None


def _logout_command() -> list[str]:
    """Log out through the desktop, so that programs close properly."""
    desktops = {d.lower() for d in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":")}
    if "cosmic" in desktops and shutil.which("busctl"):
        return ["busctl", "--user", "call", "com.system76.CosmicSession", "/com/system76/CosmicSession",
                "com.system76.CosmicSession", "Exit"]  # fmt: skip
    if "gnome" in desktops and shutil.which("gnome-session-quit"):
        return ["gnome-session-quit", "--logout", "--no-prompt"]
    if "kde" in desktops and shutil.which("qdbus"):
        return ["qdbus", "org.kde.Shutdown", "/Shutdown", "logout"]
    if session := os.environ.get("XDG_SESSION_ID"):
        return ["loginctl", "terminate-session", session]
    raise ToolError("déconnexion impossible : bureau non reconnu et session inconnue")


def _stop_unit(unit: str) -> bool:
    """Stop a transient unit of ours (and forget it if it failed). True if it was waiting or running."""
    shown = run(["systemctl", "--user", "show", "-P", "ActiveState", f"{unit}.timer", f"{unit}.service"])
    active = shown is not None and "active" in shown.stdout.split()
    run(["systemctl", "--user", "stop", f"{unit}.timer", f"{unit}.service"])
    run(["systemctl", "--user", "reset-failed", f"{unit}.timer", f"{unit}.service"])
    return active


def _scheduled(unit: str, kind: str = "timer") -> str | None:
    """The description of a unit of ours still waiting or running (« extinction à 23:30 »)."""
    shown = run(["systemctl", "--user", "show", "-P", "ActiveState", "-P", "Description", f"{unit}.{kind}"])
    if shown is None or shown.returncode != 0:
        return None
    lines = shown.stdout.splitlines()
    if len(lines) < 2 or lines[0] != "active":
        return None
    return lines[1].removeprefix("AIVoiceControl : ")


def _at(delay_s: float) -> str:
    when = datetime.now() + timedelta(seconds=delay_s)
    return f"à {when:%H:%M}" if delay_s >= 60 else f"dans {delay_s:.0f} s"


@server.tool(annotations=READ_ONLY)
def session_info() -> str:
    """État de la session : type, écran verrouillé ou non, ce qui empêche la mise en veille \
(programmes qui la bloquent), action programmée (extinction, veille…), maintien éveillé en cours, \
et ce que l'ordinateur permet (veille, hibernation)."""
    if WINDOWS:
        return _windows_session_info()
    lines = []
    session = os.environ.get("XDG_SESSION_ID")
    shown = run(
        ["loginctl", "show-session", session or "auto", "-p", "Type", "-p", "LockedHint", "-p", "IdleHint"]
    )
    if shown is not None and shown.returncode == 0:
        props = dict(line.split("=", 1) for line in shown.stdout.splitlines() if "=" in line)
        desktop = os.environ.get("XDG_CURRENT_DESKTOP", "inconnu")
        locked = "verrouillé" if props.get("LockedHint") == "yes" else "non verrouillé"
        idle = ", inactive" if props.get("IdleHint") == "yes" else ""
        lines.append(f"Session {props.get('Type', '?')} ({desktop}), écran {locked}{idle}.")
    done = run(["busctl", "--system", "--json=short", "call", *LOGIND, "ListInhibitors"])
    if done is not None and done.returncode == 0:
        try:
            inhibitors = json.loads(done.stdout)["data"][0]
        except (ValueError, KeyError, IndexError):
            inhibitors = []
        # « block »: prevents it; « delay »: only lets a program get ready (normal)
        blocking = [i for i in inhibitors if i[3] == "block" and ("sleep" in i[0] or "idle" in i[0])]
        if blocking:
            lines.append(
                "Empêchent la mise en veille : " + "; ".join(f"{i[1]} ({i[2]})" for i in blocking) + "."
            )
        else:
            lines.append("Rien n'empêche la mise en veille.")
    if power := _scheduled(POWER_UNIT):
        lines.append(f"Programmé : {power}.")
    if awake := _scheduled(AWAKE_UNIT, "service"):
        lines.append(f"Maintenu éveillé : {awake}.")
    can = {action: _logind(POWER[action][2]) for action in ("suspend", "hibernate")}
    possible = [POWER[a][1].split(" (")[0] for a, answer in can.items() if answer in ("yes", "challenge")]
    if possible:
        lines.append("Possible : " + ", ".join(possible) + ".")
    return "\n".join(lines) or "État de la session indisponible."


def _windows_session_info() -> str:
    from aivoicecontrol.platform.windows import power

    lines = ["Session Windows."]
    if scheduled := power.scheduled("power"):
        lines.append(f"Programmé : {scheduled}.")
    if awake := power.scheduled("awake"):
        lines.append(f"Maintenu éveillé : {awake}.")
    can = power.capabilities()
    possible = [POWER[a][1].split(" (")[0] for a in ("suspend", "hibernate") if can.get(a)]
    if possible:
        lines.append("Possible : " + ", ".join(possible) + ".")
    return "\n".join(lines)


@server.tool(annotations=OPENS)
def lock_screen() -> str:
    """Verrouiller l'écran (la session continue, le mot de passe sera demandé)."""
    if WINDOWS:
        import ctypes

        if not ctypes.WinDLL("user32").LockWorkStation():
            raise ToolError("verrouillage impossible")
        return "Écran verrouillé."
    session = os.environ.get("XDG_SESSION_ID")
    done = run(["loginctl", "lock-session", session] if session else ["loginctl", "lock-sessions"])
    if done is None or done.returncode != 0:
        raise ToolError(
            f"verrouillage impossible : {(done.stderr.strip() if done else '') or 'loginctl absent'}"
        )
    return "Écran verrouillé."


@server.tool(annotations=DESTRUCTIVE)
def power_action(
    action: Annotated[
        Literal["suspend", "hibernate", "poweroff", "reboot", "logout"],
        Field(
            description="suspend : mise en veille ; hibernate : veille prolongée ; poweroff : "
            "extinction ; reboot : redémarrage ; logout : déconnexion de la session"
        ),
    ],
    delay_minutes: Annotated[
        float, Field(description="Dans combien de minutes (0 : maintenant)", ge=0, le=MAX_DELAY_MIN)
    ] = 0,
) -> str:
    """Mettre l'ordinateur en veille, l'éteindre, le redémarrer ou fermer la session, maintenant \
ou plus tard (« éteins dans une heure »). Remplace une action déjà programmée ; \
cancel_power_action l'annule. Les programmes ouverts sont fermés à l'extinction, au \
redémarrage et à la déconnexion (travail non enregistré perdu)."""
    verb, phrase, can = POWER[action]
    if WINDOWS:
        return _windows_power(action, phrase, delay_minutes)
    if not shutil.which("systemd-run"):
        raise ToolError("systemd-run absent : action impossible sur ce système")
    if can and (answer := _logind(can)) not in (None, "yes", "challenge"):
        raise ToolError(f"{phrase} impossible sur cet ordinateur (logind : {answer})")
    command = _logout_command() if action == "logout" else ["systemctl", verb]
    delay_s = max(delay_minutes * 60, NOW_DELAY_S)
    replaced = _scheduled(POWER_UNIT)
    _stop_unit(POWER_UNIT)
    if action in ("suspend", "hibernate"):
        _stop_unit(AWAKE_UNIT)  # our own inhibitor would block the sleep asked for
    description = f"{phrase} {_at(delay_s)}"
    done = run(
        ["systemd-run", "--user", "--collect", f"--unit={POWER_UNIT}", f"--on-active={int(delay_s)}s",
         "--timer-property=AccuracySec=1s", f"--description=AIVoiceControl : {description}", *command]
    )  # fmt: skip
    if done is None or done.returncode != 0:
        raise ToolError(f"{phrase} non programmée : {(done.stderr.strip() if done else '') or 'échec'}")
    head = f"{phrase[0].upper()}{phrase[1:]} {_at(delay_s)}."
    return head + (f" (remplace : {replaced})" if replaced else "")


def _windows_power(action: str, phrase: str, delay_minutes: float) -> str:
    from aivoicecontrol.platform.windows import power

    if action in ("suspend", "hibernate") and not power.capabilities().get(action):
        raise ToolError(f"{phrase} impossible sur cet ordinateur")
    delay_s = max(delay_minutes * 60, NOW_DELAY_S)
    replaced = power.scheduled("power")
    if action in ("suspend", "hibernate"):
        power.stop("awake")  # our own request would block the sleep asked for
    description = f"{phrase} {_at(delay_s)}"
    try:
        power.start("power", action, delay_s, description)
    except OSError as exc:
        raise ToolError(f"{phrase} non programmée : {exc}") from exc
    head = f"{phrase[0].upper()}{phrase[1:]} {_at(delay_s)}."
    return head + (f" (remplace : {replaced})" if replaced else "")


@server.tool(annotations=OPENS)
def cancel_power_action() -> str:
    """Annuler la mise en veille, l'extinction, le redémarrage ou la déconnexion programmés."""
    if WINDOWS:
        from aivoicecontrol.platform.windows import power

        scheduled = power.scheduled("power")
        if scheduled is None:
            return "Aucune action programmée."
        power.stop("power")
        return f"Annulé : {scheduled}."
    scheduled = _scheduled(POWER_UNIT)
    if scheduled is None:
        return "Aucune action programmée."
    _stop_unit(POWER_UNIT)
    return f"Annulé : {scheduled}."


@server.tool(annotations=OPENS)
def keep_awake(
    minutes: Annotated[
        float,
        Field(
            description="Pendant combien de minutes (0 : arrêter de le maintenir éveillé)",
            ge=0,
            le=MAX_DELAY_MIN,
        ),
    ],
) -> str:
    """Empêcher la mise en veille automatique de l'ordinateur pendant un moment (téléchargement, \
film, présentation), ou arrêter de l'empêcher. L'écran peut encore s'éteindre selon le bureau."""
    if WINDOWS:
        return _windows_keep_awake(minutes)
    was = _stop_unit(AWAKE_UNIT)
    if minutes <= 0:
        return "La mise en veille automatique est de nouveau permise." if was else "Rien ne la retenait."
    if not shutil.which("systemd-run") or not shutil.which("systemd-inhibit"):
        raise ToolError("systemd-run ou systemd-inhibit absent : impossible sur ce système")
    seconds = int(minutes * 60)
    until = f"jusqu'{_at(seconds)}" if seconds >= 60 else f"pendant {seconds} s"
    done = run(
        ["systemd-run", "--user", "--collect", f"--unit={AWAKE_UNIT}",
         f"--description=AIVoiceControl : {until}", "systemd-inhibit", "--what=idle:sleep",
         "--who=AIVoiceControl", "--why=Demandé à l'assistant vocal", "--mode=block", "sleep", str(seconds)]
    )  # fmt: skip
    if done is None or done.returncode != 0:
        raise ToolError(f"impossible : {(done.stderr.strip() if done else '') or 'échec'}")
    return f"Pas de mise en veille automatique {until}."


def _windows_keep_awake(minutes: float) -> str:
    from aivoicecontrol.platform.windows import power

    was = power.stop("awake")
    if minutes <= 0:
        return "La mise en veille automatique est de nouveau permise." if was else "Rien ne la retenait."
    seconds = int(minutes * 60)
    until = f"jusqu'{_at(seconds)}" if seconds >= 60 else f"pendant {seconds} s"
    try:
        power.start("awake", "awake", seconds, until)
    except OSError as exc:
        raise ToolError(f"impossible : {exc}") from exc
    return f"Pas de mise en veille automatique {until}."


# --- sound volume -----------------------------------------------------------------------------

SINK = "@DEFAULT_AUDIO_SINK@"  # wpctl (PipeWire)
PULSE_SINK = "@DEFAULT_SINK@"  # pactl (PulseAudio, or PipeWire's)
STEP = 10  # %
MAX_VOLUME = 150  # %; above 100 the sound is amplified (may distort)


def _volume_state() -> tuple[int, bool, str] | None:
    """Volume in %, muted, name of the output; None without wpctl nor pactl."""
    if WINDOWS:
        from aivoicecontrol.platform.windows import audio

        try:
            return audio.get_volume()
        except OSError as exc:
            raise ToolError(f"volume inaccessible : {exc}") from exc
    if (done := run(["wpctl", "get-volume", SINK])) is not None and done.returncode == 0:
        match = re.search(r"Volume:\s*([\d.]+)", done.stdout)
        if match:
            name = ""
            if (info := run(["wpctl", "inspect", SINK])) is not None:
                found = re.search(r'node\.description = "([^"]*)"', info.stdout)
                name = found.group(1) if found else ""
            return round(float(match.group(1)) * 100), "MUTED" in done.stdout, name
    if (done := run(["pactl", "get-sink-volume", PULSE_SINK])) is not None and done.returncode == 0:
        match = re.search(r"(\d+)%", done.stdout)
        mute = run(["pactl", "get-sink-mute", PULSE_SINK])
        if match:
            return int(match.group(1)), mute is not None and "yes" in mute.stdout, ""
    return None


def _set_volume(percent: int | None = None, mute: bool | None = None) -> None:
    if WINDOWS:
        from aivoicecontrol.platform.windows import audio

        try:
            audio.set_volume(percent, mute)
        except OSError as exc:
            raise ToolError(f"volume non modifié : {exc}") from exc
        return
    wp = shutil.which("wpctl") is not None
    commands = []
    if percent is not None:
        commands.append(["wpctl", "set-volume", SINK, f"{percent / 100:.2f}"] if wp
                        else ["pactl", "set-sink-volume", PULSE_SINK, f"{percent}%"])  # fmt: skip
    if mute is not None:
        commands.append(["wpctl", "set-mute", SINK, str(int(mute))] if wp
                        else ["pactl", "set-sink-mute", PULSE_SINK, str(int(mute))])  # fmt: skip
    for command in commands:
        done = run(command)
        if done is None or done.returncode != 0:
            raise ToolError(f"volume non modifié : {(done.stderr.strip() if done else '') or 'échec'}")


@server.tool(annotations=OPENS)
def volume(
    action: Annotated[
        Literal["get", "set", "up", "down", "mute", "unmute"],
        Field(
            description="get : connaître le volume ; set : le régler ; up / down : monter / baisser ; "
            "mute / unmute : couper / remettre le son"
        ),
    ] = "get",
    percent: Annotated[
        int | None,
        Field(
            description="set : volume voulu en % ; up / down : de combien (10 par défaut)",
            ge=0,
            le=MAX_VOLUME,
        ),
    ] = None,
) -> str:
    """Volume du son de l'ordinateur (sortie par défaut) : le connaître, le régler, le monter, le \
baisser, couper le son ou le remettre. La sourdine coupe aussi la voix de l'assistant."""
    state = _volume_state()
    if state is None:
        raise ToolError("ni wpctl (PipeWire) ni pactl : volume inaccessible")
    level, muted, _ = state
    if action == "set":
        if percent is None:
            raise ToolError("set : préciser le volume voulu en %")
        _set_volume(percent, mute=False if muted else None)
    elif action in ("up", "down"):
        step = percent or STEP
        target = min(level + step, max(100, level)) if action == "up" else max(level - step, 0)
        _set_volume(target, mute=False if muted and action == "up" else None)
    elif action in ("mute", "unmute"):
        _set_volume(mute=action == "mute")
    level, muted, name = _volume_state() or state
    where = f" ({name})" if name else ""
    if muted:
        return f"Son coupé{where}, volume {level} % ; la voix de l'assistant est coupée aussi."
    return f"Volume : {level} %{where}."


if __name__ == "__main__":
    server.run()
