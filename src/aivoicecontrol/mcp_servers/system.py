"""System tools: state of the computer, disk space, services and network.

Read-only: nothing is changed. Portable figures come from psutil; Linux details from systemd
(systemctl, journalctl), NetworkManager (nmcli), iproute2 (ip) and du, when present. Paths
are shown with ``~`` for the home folder. Every tool answers within a few seconds: a voice
command must not wait longer.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Annotated

import psutil
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from aivoicecontrol.mcp_servers._common import READ_ONLY, human_size
from aivoicecontrol.userdirs import display_path, normalize, resolve_user_path

server = MCPServer("system", log_level="WARNING")  # expected tool errors are not logged

COMMAND_TIMEOUT_S = 5.0
SIZE_BUDGET_S = 8.0  # measuring a folder: partial results after this
SIZE_WORKERS = 8  # du processes in parallel (one per entry of the folder)
TOP = 5
# Pseudo and read-only filesystems: not where the user's space goes
SKIP_FILESYSTEMS = {
    "tmpfs", "devtmpfs", "squashfs", "overlay", "efivarfs", "ramfs", "autofs", "proc", "sysfs",
    "fuse.portal", "fuse.gvfsd-fuse", "nsfs", "tracefs", "iso9660",
}  # fmt: skip


def run(args: list[str], timeout: float = COMMAND_TIMEOUT_S) -> str | None:
    """Standard output of a command; None when it is missing, fails or takes too long."""
    if shutil.which(args[0]) is None:
        return None
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout if proc.returncode == 0 else None


def _percent(value: float) -> str:
    return f"{value:.0f} %"


def _duration(seconds: float) -> str:
    minutes = int(seconds // 60)
    days, minutes = divmod(minutes, 24 * 60)
    hours, minutes = divmod(minutes, 60)
    if days:
        return f"{days} j {hours} h"
    if hours:
        return f"{hours} h {minutes:02d} min"
    return f"{minutes} min"


# --- state of the computer --------------------------------------------------------------------


def _processes(sample_s: float = 0.5) -> tuple[float, dict[str, float], dict[str, int]]:
    """Total CPU %, then CPU % (share of the whole machine) and memory by program name."""
    procs = []
    for p in psutil.process_iter(["name"]):
        try:
            p.cpu_percent(None)  # first call: starts the measurement
            procs.append(p)
        except psutil.Error:
            continue
    total = psutil.cpu_percent(interval=sample_s)
    cores = psutil.cpu_count() or 1
    cpu: dict[str, float] = defaultdict(float)
    memory: dict[str, int] = defaultdict(int)
    for p in procs:
        try:
            name = p.info["name"] or str(p.pid)
            cpu[name] += p.cpu_percent(None) / cores
            memory[name] += p.memory_info().rss
        except psutil.Error:
            continue
    return total, cpu, memory


def _gpu() -> list[str]:
    out = run(
        [
            "nvidia-smi",
            "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
            "--format=csv,noheader,nounits",
        ]
    )
    lines = []
    for row in (out or "").strip().splitlines():
        parts = [p.strip() for p in row.split(",")]
        if len(parts) == 5:
            name, use, used, total, temp = parts
            lines.append(
                f"Carte graphique : {name}, utilisée à {use} %, mémoire {human_size(float(used) * 2**20)}"
                f" sur {human_size(float(total) * 2**20)}, {temp} °C."
            )
    return lines


def _battery() -> str | None:
    try:
        battery = psutil.sensors_battery()
    except Exception:
        return None
    if battery is None:
        return None
    if battery.power_plugged:
        state = "sur secteur"
    elif battery.secsleft not in (psutil.POWER_TIME_UNKNOWN, psutil.POWER_TIME_UNLIMITED):
        state = f"environ {_duration(battery.secsleft)} restantes"
    else:
        state = "sur batterie"
    return f"Batterie : {_percent(battery.percent)}, {state}."


def _top(values: dict[str, float], fmt, minimum: float) -> str:
    best = sorted(((v, k) for k, v in values.items() if v >= minimum), reverse=True)[:TOP]
    return ", ".join(f"{name} {fmt(value)}" for value, name in best) or "aucun notable"


@server.tool(annotations=READ_ONLY)
def system_status() -> str:
    """État de l'ordinateur : depuis quand il est allumé, charge du processeur, mémoire, batterie, \
carte graphique, et les programmes qui consomment le plus de processeur et de mémoire."""
    boot = psutil.boot_time()
    started = datetime.fromtimestamp(boot)
    lines = [f"Allumé depuis {_duration(time.time() - boot)} (démarré le {started:%d/%m à %H:%M})."]
    total, cpu, memory = _processes()
    load = ""
    if hasattr(os, "getloadavg"):
        load = ", charge moyenne " + " / ".join(f"{x:.1f}".replace(".", ",") for x in os.getloadavg())
    lines.append(f"Processeur : {_percent(total)} ({psutil.cpu_count()} cœurs logiques{load}).")
    mem = psutil.virtual_memory()
    line = (
        f"Mémoire : {human_size(mem.total - mem.available)} utilisés sur {human_size(mem.total)}"
        f" ({_percent(mem.percent)})"
    )
    swap = psutil.swap_memory()
    if swap.total:
        line += f", mémoire d'échange {human_size(swap.used)} sur {human_size(swap.total)}"
    lines.append(line + ".")
    if battery := _battery():
        lines.append(battery)
    lines += _gpu()
    lines.append("Plus gros consommateurs de processeur : " + _top(cpu, lambda v: _percent(v), 0.5) + ".")
    lines.append("Plus gros consommateurs de mémoire : " + _top(memory, human_size, 50 * 2**20) + ".")
    return "\n".join(lines)


# --- disk space -------------------------------------------------------------------------------


def _filesystems() -> str:
    home = Path.home()
    by_device: dict[str, list] = {}
    for part in psutil.disk_partitions(all=False):
        if part.fstype in SKIP_FILESYSTEMS or part.mountpoint.startswith(("/snap", "/boot/efi")):
            continue
        by_device.setdefault(part.device, []).append(part)
    lines = []
    for parts in by_device.values():
        mounts = sorted((p.mountpoint for p in parts), key=len)
        try:
            usage = psutil.disk_usage(mounts[0])
        except OSError:
            continue
        where = mounts[0].rstrip("\\") or mounts[0]  # Windows: « C: », not « C:\ »
        if any(home != Path(m) and home.is_relative_to(m) for m in mounts):
            where += " (contient ~)"
        warning = " — presque plein" if usage.percent >= 90 else ""
        lines.append(
            f"{where} : {human_size(usage.free)} libres sur {human_size(usage.total)}"
            f" ({_percent(usage.percent)} utilisés, {parts[0].fstype}){warning}"
        )
    return "Espace disque :\n" + "\n".join(lines) if lines else "Aucun disque trouvé."


def _du(path: Path, timeout: float) -> int | None:
    """Disk usage of a file or folder, staying on its filesystem; None if too long."""
    try:
        proc = subprocess.run(
            ["du", "-sx", "--block-size=1", "--", str(path)],
            capture_output=True,
            text=True,
            timeout=max(timeout, 0.01),
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = re.match(r"(\d+)", proc.stdout)  # unreadable sub-folders: du fails but still counts
    return int(match.group(1)) if match else None


def _walk_size(path: Path, deadline: float) -> int | None:
    """Without du (Windows): sizes added up in Python."""
    try:
        st = path.lstat()
    except OSError:
        return 0
    if not path.is_dir() or path.is_symlink():
        return st.st_size
    total, stack, device = 0, [path], st.st_dev
    while stack:
        if time.monotonic() > deadline:
            return None
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    try:
                        if not entry.is_dir(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                        # junctions (Windows: « Application Data »…) skipped; Windows' scandir
                        # leaves st_dev at 0: asked again for folders
                        elif not entry.is_junction() and os.lstat(entry.path).st_dev == device:
                            stack.append(Path(entry.path))
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def folder_sizes(folder: Path, budget_s: float = SIZE_BUDGET_S) -> tuple[list[tuple[Path, int | None]], bool]:
    """Size of each entry of ``folder`` (None: not measured in time), largest first."""
    try:
        entries = list(folder.iterdir())
    except OSError as exc:
        raise ToolError(f"dossier illisible : {display_path(folder)} ({exc.strerror})") from exc
    deadline = time.monotonic() + budget_s
    if shutil.which("du"):
        with ThreadPoolExecutor(SIZE_WORKERS) as pool:
            sizes = list(pool.map(lambda p: _du(p, deadline - time.monotonic()), entries))
    else:
        sizes = [_walk_size(p, deadline) for p in entries]
    found = sorted(zip(entries, sizes, strict=True), key=lambda e: -(e[1] or 0))
    return found, any(size is None for size in sizes)


@server.tool(annotations=READ_ONLY)
def disk_usage(
    folder: Annotated[
        str | None,
        Field(
            description="Dossier dont on veut savoir ce qui prend de la place, ex. ~ ou ~/Téléchargements ; "
            "sans dossier : l'espace libre de chaque disque"
        ),
    ] = None,
) -> str:
    """Espace disque : sans dossier, l'espace libre et utilisé de chaque disque ; avec un dossier, \
ce qui y prend le plus de place (dossiers cachés compris)."""
    if not folder:
        return _filesystems()
    root = resolve_user_path(folder)
    if not root.is_dir():
        raise ToolError(f"dossier introuvable : {display_path(root)}")
    found, partial = folder_sizes(root)
    measured = sum(size or 0 for _, size in found)
    lines = [
        f"{display_path(path)}{'/' if path.is_dir() else ''}  {human_size(size)}"
        for path, size in found[:10]
        if size is not None
    ]
    head = f"{display_path(root)} : {human_size(measured)} au total, {len(found)} élément(s)"
    if partial:
        missing = [display_path(p) for p, size in found if size is None]
        head += (
            f" (mesure arrêtée au bout de {SIZE_BUDGET_S:.0f} s ; non mesurés : {', '.join(missing[:5])}"
            + (" …" if len(missing) > 5 else "")
            + ")"
        )
    return head + (" ; les plus gros :\n" + "\n".join(lines) if lines else ".")


# --- services ---------------------------------------------------------------------------------

ACTIVE_STATES = {
    "active": "actif",
    "inactive": "arrêté",
    "failed": "en échec",
    "activating": "en cours de démarrage",
    "deactivating": "en cours d'arrêt",
    "reloading": "en cours de rechargement",
}
FILE_STATES = {
    "enabled": "démarre automatiquement",
    "disabled": "ne démarre pas automatiquement",
    "static": "démarré à la demande",
    "masked": "masqué (ne peut pas démarrer)",
    "indirect": "démarré par un autre service",
    "generated": "créé automatiquement",
}
SCOPES = (("système", []), ("utilisateur", ["--user"]))


def _systemctl(*args: str) -> str | None:
    return run(["systemctl", *args, "--no-pager"])


def _failed(scope_args: list[str]) -> list[str]:
    out = _systemctl(*scope_args, "--failed", "--plain", "--no-legend") or ""
    groups: Counter[str] = Counter()
    descriptions: dict[str, str] = {}
    for line in out.splitlines():
        fields = line.split(None, 4)
        if not fields:
            continue
        unit = fields[0]
        key = unit.split("@", 1)[0] + "@…" if "@" in unit else unit  # template instances grouped
        groups[key] += 1
        descriptions.setdefault(key, fields[4] if len(fields) > 4 else "")
    lines = []
    for key, count in groups.most_common():
        times = f" ({count} instances)" if count > 1 else ""
        lines.append(f"- {key}{times} : {descriptions[key]}".rstrip(" :"))
    return lines


def _describe(unit: str, scope: str, scope_args: list[str]) -> str | None:
    props = "Id,Description,LoadState,ActiveState,SubState,UnitFileState,ActiveEnterTimestamp"
    out = _systemctl(*scope_args, "show", unit, "-p", props)
    if out is None:
        return None
    info = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    if info.get("LoadState") in (None, "", "not-found"):
        return None
    state = ACTIVE_STATES.get(info.get("ActiveState", ""), info.get("ActiveState", "?"))
    text = f"{info.get('Id', unit)} ({info.get('Description', '')}, {scope})"
    text += f" : {state} ({info.get('SubState', '')})"
    if info.get("ActiveState") == "active" and info.get("ActiveEnterTimestamp"):
        text += f" depuis {info['ActiveEnterTimestamp']}"
    if file_state := info.get("UnitFileState"):
        text += f", {FILE_STATES.get(file_state, file_state)}"
    text += "."
    if info.get("ActiveState") in ("failed", "inactive"):
        unit_flag = "--user-unit" if scope_args else "--unit"
        logs = run(["journalctl", unit_flag, info.get("Id", unit), "-n", "5", "--no-pager", "-o", "short"])
        if logs and logs.strip() and "-- No entries --" not in logs:
            text += "\nDerniers messages :\n" + "\n".join(
                line[:200] for line in logs.strip().splitlines()[-5:]
            )
    return text


def _similar(pattern: str) -> list[str]:
    found: dict[str, None] = {}
    for _scope, scope_args in SCOPES:
        for args in (
            ("list-unit-files", "--plain", "--no-legend", "--type=service,timer,socket", pattern),
            ("list-units", "--all", "--plain", "--no-legend", "--type=service,timer,socket", pattern),
        ):
            for line in (_systemctl(*scope_args, *args) or "").splitlines():
                fields = line.split()
                if fields and "not-found" not in fields[1:3]:  # leftover reference to a removed unit
                    found[fields[0]] = None
    return list(found)


WINDOWS_STATES = {
    "running": "en cours",
    "stopped": "arrêté",
    "start_pending": "en cours de démarrage",
    "stop_pending": "en cours d'arrêt",
    "paused": "en pause",
    "pause_pending": "en cours de mise en pause",
    "continue_pending": "en cours de reprise",
}
WINDOWS_STARTS = {
    "automatic": "démarre automatiquement",
    "manual": "démarré à la demande",
    "disabled": "désactivé",
}
MAX_SERVICES = 15


def _windows_service(service) -> str:
    try:
        info = service.as_dict()
    except psutil.Error:
        return f"{service.display_name()} ({service.name()}) : état illisible."
    state = WINDOWS_STATES.get(info.get("status") or "", info.get("status") or "?")
    start = WINDOWS_STARTS.get(info.get("start_type") or "", info.get("start_type") or "?")
    text = f"{info['display_name']} ({info['name']}) : {state}, {start}."
    if description := (info.get("description") or "").strip():
        text += f" {description[:200]}{'…' if len(description) > 200 else ''}"
    return text


def _windows_services(name: str | None) -> str:
    """Windows has no « failed » services: without a name, the automatic ones that are stopped."""
    services = list(psutil.win_service_iter())  # type: ignore[attr-defined]
    if not name or not name.strip():
        stopped = []
        for service in services:
            with contextlib.suppress(psutil.Error):
                if service.start_type() == "automatic" and service.status() == "stopped":
                    stopped.append(f"- {service.display_name()} ({service.name()})")
        if not stopped:
            return "Tous les services à démarrage automatique sont en cours."
        more = f"\n… et {len(stopped) - MAX_SERVICES} autre(s)" if len(stopped) > MAX_SERVICES else ""
        return (
            "Services à démarrage automatique arrêtés (souvent normal : certains ne tournent "
            "qu'au besoin) :\n"
            + "\n".join(stopped[:MAX_SERVICES])
            + more
        )
    wanted = normalize(name.strip())
    names = [(s, normalize(s.name()), normalize(s.display_name())) for s in services]
    exact = [s for s, short, shown in names if wanted in (short, shown)]
    found = exact or [s for s, short, shown in names if wanted in short or wanted in shown]
    if not found:
        return f"Aucun service ne correspond à « {name} »."
    if len(found) > 5:
        names = ", ".join(f"{s.display_name()} ({s.name()})" for s in found[:20])
        return f"Plusieurs services correspondent à « {name} » : {names}. Préciser lequel."
    return "\n".join(_windows_service(s) for s in found)


@server.tool(annotations=READ_ONLY)
def service_status(
    name: Annotated[
        str | None,
        Field(
            description="Nom du service, ex. bluetooth, docker, sshd, cups ; sans nom : les services en échec"
        ),
    ] = None,
) -> str:
    """État d'un service du système (systemd) : actif ou arrêté, démarrage automatique, derniers messages \
en cas d'arrêt ou d'échec. Sans nom : la liste des services en échec."""
    if os.name == "nt":
        return _windows_services(name)
    if shutil.which("systemctl") is None:
        raise ToolError("systemd n'est pas disponible sur cet ordinateur")
    if not name or not name.strip():
        parts = []
        for scope, scope_args in SCOPES:
            failed = _failed(scope_args)
            parts.append(
                f"Services {scope} en échec :\n" + "\n".join(failed)
                if failed
                else f"Aucun service {scope} en échec."
            )
        return "\n".join(parts)
    wanted = re.sub(r"\s+", "-", name.strip().lower())
    unit = wanted if "." in wanted else f"{wanted}.service"
    found = [text for scope, args in SCOPES if (text := _describe(unit, scope, args))]
    if found:
        return "\n".join(found)
    stem = wanted.split(".")[0]
    similar = _similar(f"*{stem}*")
    if not similar:
        return f"Aucun service ne correspond à « {name} »."
    # « ssh » → sshd.service ; « docker » → docker-desktop.service when it is the only service
    services = [u for u in similar if u.endswith(".service") and "@" not in u]
    best = [u for u in services if u.split(".")[0] in (stem, stem + "d")]
    if len(best) != 1 and len(services) == 1:
        best = services
    if len(best) == 1:
        found = [text for scope, args in SCOPES if (text := _describe(best[0], scope, args))]
        if found:
            return "\n".join(found)
    shown = ", ".join(similar[:15]) + (" …" if len(similar) > 15 else "")
    return f"Aucun service nommé exactement {unit}. Services proches : {shown}"


# --- network ----------------------------------------------------------------------------------

CONNECTIVITY = {
    "full": "oui",
    "limited": "limité (réseau local seulement)",
    "portal": "portail captif (une page de connexion est à valider)",
    "none": "non",
}
CONNECTION_TYPES = {
    "802-3-ethernet": "câble",
    "802-11-wireless": "Wi-Fi",
    "vpn": "VPN",
    "wireguard": "VPN WireGuard",
    "gsm": "réseau mobile",
    "bridge": "pont",
    "tun": "tunnel",
}


def _nmcli_fields(line: str) -> list[str]:
    """Fields of ``nmcli -t`` output (``:`` separated, ``\\:`` escaped)."""
    return [f.replace("\\:", ":") for f in re.split(r"(?<!\\):", line)]


def _connections() -> list[str]:
    out = run(["nmcli", "-t", "-f", "NAME,TYPE,DEVICE", "connection", "show", "--active"])
    wifi = {}
    for line in (
        run(["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL", "device", "wifi", "list", "--rescan", "no"]) or ""
    ).splitlines():
        fields = _nmcli_fields(line)
        if len(fields) == 3 and fields[0] == "*":
            wifi[fields[1]] = fields[2]
    lines = []
    for line in (out or "").splitlines():
        fields = _nmcli_fields(line)
        if len(fields) != 3 or fields[1] == "loopback":
            continue
        name, kind, device = fields
        text = f"{CONNECTION_TYPES.get(kind, kind)} « {name} » ({device})"
        if name in wifi:
            text += f", signal {wifi[name]} %"
        lines.append(text)
    return lines


def _addresses() -> list[str]:
    stats = psutil.net_if_stats()
    lines = []
    for interface, addresses in psutil.net_if_addrs().items():
        stat = stats.get(interface)
        if interface == "lo" or stat is None or not stat.isup:
            continue
        ipv4 = [a.address for a in addresses if a.family.name == "AF_INET"]
        if ipv4:
            speed = f", {stat.speed} Mb/s" if stat.speed else ""
            lines.append(f"{interface} : {', '.join(ipv4)}{speed}")
    return lines


def _gateway() -> str | None:
    out = run(["ip", "-j", "route", "show", "default"])
    try:
        routes = json.loads(out) if out else []
    except ValueError:
        return None
    gateways = [f"{r['gateway']} ({r.get('dev', '?')})" for r in routes if r.get("gateway")]
    return ", ".join(gateways) or None


def _dns() -> str | None:
    out = run(["resolvectl", "dns"]) or ""
    servers = dict.fromkeys(re.findall(r"(?<=[\s:])([0-9a-fA-F:.]{3,}[0-9a-fA-F])(?=\s|$)", out))
    servers.pop("", None)
    return ", ".join(servers) or None


# Usual owners of ports opened by system services (whose process is not visible to the user)
WELL_KNOWN_PORTS = {
    22: "SSH",
    53: "DNS",
    67: "DHCP",
    68: "DHCP",
    123: "NTP (heure)",
    137: "partage Windows (NetBIOS)",
    138: "partage Windows (NetBIOS)",
    139: "partage Windows (Samba)",
    323: "chrony (heure)",
    445: "partage Windows (Samba)",
    546: "DHCPv6",
    631: "impression (CUPS)",
    1716: "KDE Connect",
    3306: "MySQL / MariaDB",
    3702: "découverte réseau Windows (WS-Discovery)",
    5353: "mDNS (découverte réseau)",
    5355: "LLMNR (résolution de noms locale)",
    5432: "PostgreSQL",
    6379: "Redis",
    8080: "serveur web",
    11434: "Ollama",
    27017: "MongoDB",
}
EXPOSED, LOCAL_ONLY = "accessible depuis le réseau", "cet ordinateur seulement"


def _ports() -> list[str]:
    try:
        connections = psutil.net_connections("inet")
    except (psutil.AccessDenied, OSError):
        return ["(connexions illisibles sans droits supplémentaires)"]
    names: dict[int, str] = {}

    def program(pid: int | None, port: int | None = None) -> str:
        if not pid:
            if port in WELL_KNOWN_PORTS:
                return f"service système, {WELL_KNOWN_PORTS[port]}"
            return "service système"
        if pid not in names:
            try:
                names[pid] = psutil.Process(pid).name()
            except psutil.Error:
                names[pid] = f"processus {pid}"
        return names[pid]

    # (program, scope) -> {"tcp 22", …}: one line per program
    listening: dict[tuple[str, str], set[tuple[int, str]]] = defaultdict(set)
    established: Counter[str] = Counter()
    for c in connections:
        proto = "tcp" if c.type.name == "SOCK_STREAM" else "udp"
        if (proto == "tcp" and c.status == psutil.CONN_LISTEN) or (proto == "udp" and not c.raddr):
            local = c.laddr.ip == "::1" or c.laddr.ip.startswith("127.")
            listening[(program(c.pid, c.laddr.port), LOCAL_ONLY if local else EXPOSED)].add(
                (c.laddr.port, proto)
            )
        elif c.status == psutil.CONN_ESTABLISHED and c.raddr:
            established[program(c.pid)] += 1
    lines = ["Programmes à l'écoute :"]
    for (who, scope), ports in sorted(listening.items(), key=lambda kv: (kv[0][1] != EXPOSED, min(kv[1]))):
        shown = sorted(ports)
        text = ", ".join(f"{proto} {port}" for port, proto in shown[:6])
        if len(shown) > 6:
            text += f" … ({len(shown)} ports)"
        lines.append(f"- {who} : {text}, {scope}")
    if len(lines) == 1:
        lines.append("- aucun")
    if established:
        top = ", ".join(f"{who} {n}" for who, n in established.most_common(8))
        lines.append(f"Connexions ouvertes par programme : {top}")
    return lines


@server.tool(annotations=READ_ONLY)
def network_status(
    ports: Annotated[
        bool,
        Field(
            description="true : aussi les programmes à l'écoute sur le réseau "
            "et ceux qui ont des connexions ouvertes"
        ),
    ] = False,
) -> str:
    """État du réseau : accès à Internet, connexions actives (câble, Wi-Fi et signal, VPN), adresses, \
passerelle, serveurs DNS. Avec ports=true : les programmes qui écoutent sur le réseau."""
    lines = []
    connectivity = (run(["nmcli", "-t", "networking", "connectivity"]) or "").strip()
    if connectivity:
        lines.append(f"Accès à Internet : {CONNECTIVITY.get(connectivity, connectivity)}.")
    if connections := _connections():
        lines.append("Connexions actives : " + " ; ".join(connections) + ".")
    if addresses := _addresses():
        lines.append("Adresses : " + " ; ".join(addresses) + ".")
    if gateway := _gateway():
        lines.append(f"Passerelle : {gateway}.")
    if dns := _dns():
        lines.append(f"DNS : {dns}.")
    if ports:
        lines += _ports()
    return "\n".join(lines) or "État du réseau indisponible."


if __name__ == "__main__":
    server.run()
