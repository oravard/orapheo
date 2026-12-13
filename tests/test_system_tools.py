"""System tool server: commands (systemctl, nmcli…) and network connections are simulated."""

import os
import shutil
from collections import namedtuple
from types import SimpleNamespace

import psutil
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from aivoicecontrol.mcp_servers import system
from aivoicecontrol.mcp_servers._common import human_size


@pytest.fixture
def commands(monkeypatch):
    """Answers of the external commands, by their first arguments; others are missing."""
    answers = {}

    def run(args, timeout=None):
        for prefix, output in answers.items():
            if tuple(args[: len(prefix)]) == prefix:
                return output(args) if callable(output) else output
        return None

    monkeypatch.setattr(system, "run", run)
    monkeypatch.setattr(system.shutil, "which", lambda cmd: f"/usr/bin/{cmd}")
    return answers


def test_formats():
    assert human_size(512) == "512 o"
    assert human_size(1536) == "1,5 Ko"
    assert human_size(3 * 2**40) == "3,0 To"
    assert system._duration(59) == "0 min"
    assert system._duration(2 * 3600 + 5 * 60) == "2 h 05 min"
    assert system._duration(3 * 86400 + 4 * 3600) == "3 j 4 h"


def test_system_status(commands):
    commands[("nvidia-smi",)] = "NVIDIA GeForce RTX 5060, 23, 3950, 8151, 46\n"
    text = system.system_status()
    assert text.startswith("Allumé depuis ")
    assert "Processeur : " in text and "Mémoire : " in text
    assert (
        "Carte graphique : NVIDIA GeForce RTX 5060, utilisée à 23 %, mémoire 3,9 Go sur 8,0 Go, 46 °C."
        in text
    )
    assert "Plus gros consommateurs de mémoire : " in text


# --- disk ------------------------------------------------------------------------------------


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "jdupont"
    (home / "Vidéos").mkdir(parents=True)
    (home / "Vidéos" / "film.mkv").write_bytes(b"x" * 300_000)
    (home / ".cache" / "pip").mkdir(parents=True)
    (home / ".cache" / "pip" / "wheel").write_bytes(b"x" * 100_000)
    (home / "notes.txt").write_bytes(b"x" * 10)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # Path.home() on Windows
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    return home


@pytest.mark.skipif(shutil.which("du") is None, reason="du not installed")
def test_folder_sizes_with_du(home):
    text = system.disk_usage("~")
    lines = text.splitlines()
    assert lines[0].startswith("~ : ") and "3 élément(s)" in lines[0]
    assert lines[1].startswith("~/Vidéos/  ") and lines[2].startswith("~/.cache/  ")  # hidden ones too
    assert lines[3].startswith("~/notes.txt  ")


def test_folder_sizes_without_du(home, monkeypatch):
    monkeypatch.setattr(system.shutil, "which", lambda cmd: None)
    found, partial = system.folder_sizes(home)
    assert not partial
    assert [(p.name, size) for p, size in found] == [
        ("Vidéos", 300_000),
        (".cache", 100_000),
        ("notes.txt", 10),
    ]


def test_folder_sizes_stop_after_the_budget(home, monkeypatch):
    monkeypatch.setattr(system.shutil, "which", lambda cmd: f"/usr/bin/{cmd}")
    monkeypatch.setattr(system, "_du", lambda path, timeout: None if path.name == "Vidéos" else 4096)
    text = system.disk_usage("~")
    assert "mesure arrêtée" in text and "non mesurés : ~/Vidéos" in text
    assert "~/Vidéos/  " not in text


def test_disk_usage_errors(home):
    with pytest.raises(ToolError, match="introuvable"):
        system.disk_usage("~/nulle-part")


@pytest.mark.skipif(os.name == "nt", reason="Unix mount points")
def test_filesystems(monkeypatch, home):
    Part = namedtuple("Part", "device mountpoint fstype")
    parts = [
        Part("/dev/nvme0n1p3", "/", "btrfs"),
        Part("/dev/nvme0n1p3", "/home", "btrfs"),  # same disk: listed once
        Part("/dev/nvme0n1p1", "/boot/efi", "vfat"),
        Part("tmpfs", "/tmp", "tmpfs"),
        Part("/dev/sda1", "/data", "ext4"),
    ]
    Usage = namedtuple("Usage", "total used free percent")
    usages = {"/": Usage(1000 * 2**30, 950 * 2**30, 50 * 2**30, 95.0), "/data": Usage(2**40, 0, 2**40, 0.0)}
    monkeypatch.setattr(system.psutil, "disk_partitions", lambda all=False: parts)
    monkeypatch.setattr(system.psutil, "disk_usage", lambda m: usages[m])
    monkeypatch.setattr(system.Path, "home", lambda: system.Path("/home/jdupont"))
    assert system.disk_usage() == (
        "Espace disque :\n"
        "/ (contient ~) : 50,0 Go libres sur 1000,0 Go (95 % utilisés, btrfs) — presque plein\n"
        "/data : 1,0 To libres sur 1,0 To (0 % utilisés, ext4)"
    )


@pytest.mark.skipif(os.name != "nt", reason="Windows drives")
def test_filesystems_on_windows(monkeypatch):
    Part = namedtuple("Part", "device mountpoint fstype")
    parts = [Part("C:\\", "C:\\", "NTFS"), Part("D:\\", "D:\\", "NTFS")]
    Usage = namedtuple("Usage", "total used free percent")
    usage = Usage(1000 * 2**30, 950 * 2**30, 50 * 2**30, 95.0)
    monkeypatch.setattr(system.psutil, "disk_partitions", lambda all=False: parts)
    monkeypatch.setattr(system.psutil, "disk_usage", lambda m: usage)
    monkeypatch.setattr(system.Path, "home", lambda: system.Path("c:/Users/jdupont"))  # any case
    assert system.disk_usage().splitlines()[1:] == [
        "C: (contient ~) : 50,0 Go libres sur 1000,0 Go (95 % utilisés, NTFS) — presque plein",
        "D: : 50,0 Go libres sur 1000,0 Go (95 % utilisés, NTFS) — presque plein",
    ]


# --- services --------------------------------------------------------------------------------

SSHD = """Id=sshd.service
Description=OpenSSH server daemon
LoadState=loaded
ActiveState=active
SubState=running
UnitFileState=enabled
ActiveEnterTimestamp=Sun 2026-11-15 12:49:50 CET
"""
NOT_FOUND = "LoadState=not-found\nActiveState=inactive\n"
FAILED = (
    "drkonqi-coredump-processor@1-2.service loaded failed failed Pass systemd-coredump entries\n"
    "drkonqi-coredump-processor@3-4.service loaded failed failed Pass systemd-coredump entries\n"
    "cups.service loaded failed failed CUPS Scheduler\n"
)


def systemctl(units, failed="", similar=""):
    """System scope only: user units are never found."""

    def answer(args):
        user = "--user" in args
        args = [a for a in args if a not in ("--user", "--no-pager")]
        if args[1] == "show":
            return NOT_FOUND if user else units.get(args[2], NOT_FOUND)
        if "--failed" in args:
            return failed
        return similar

    return answer


@pytest.mark.skipif(os.name == "nt", reason="systemd (Windows: test_windows_session.py)")
def test_failed_services_are_grouped(commands):
    commands[("systemctl",)] = systemctl({}, failed=FAILED)
    text = system.service_status()
    assert "- drkonqi-coredump-processor@… (2 instances) : Pass systemd-coredump entries" in text
    assert "- cups.service : CUPS Scheduler" in text


@pytest.mark.skipif(os.name == "nt", reason="systemd (Windows: test_windows_session.py)")
def test_service_found_by_approximate_name(commands):
    commands[("systemctl",)] = systemctl(
        {"sshd.service": SSHD}, similar="sshd.service enabled disabled\nsshd-keygen@.service static -\n"
    )
    assert system.service_status("ssh") == (
        "sshd.service (OpenSSH server daemon, système) : actif (running) depuis Sun 2026-11-15 12:49:50 CET,"
        " démarre automatiquement."
    )


@pytest.mark.skipif(os.name == "nt", reason="systemd (Windows: test_windows_session.py)")
def test_stopped_service_shows_its_last_messages(commands):
    stopped = SSHD.replace("ActiveState=active", "ActiveState=failed").replace("running", "failed")
    commands[("systemctl",)] = systemctl({"sshd.service": stopped})
    commands[("journalctl",)] = "déc. 03 10:00:00 pc sshd[1]: fatal: port 22 already in use\n"
    text = system.service_status("sshd")
    assert "en échec (failed)" in text
    assert text.endswith("Derniers messages :\ndéc. 03 10:00:00 pc sshd[1]: fatal: port 22 already in use")


@pytest.mark.skipif(os.name == "nt", reason="systemd (Windows: test_windows_session.py)")
def test_unknown_service(commands):
    similar = (
        "docker-desktop.service not-found inactive dead docker-desktop.service\nfoo-dock.socket enabled -\n"
    )
    commands[("systemctl",)] = systemctl({}, similar=similar)
    text = system.service_status("dock")
    assert text == "Aucun service nommé exactement dock.service. Services proches : foo-dock.socket"
    commands[("systemctl",)] = systemctl({})
    assert system.service_status("docker") == "Aucun service ne correspond à « docker »."


@pytest.mark.skipif(os.name == "nt", reason="systemd (Windows: test_windows_session.py)")
def test_without_systemd(monkeypatch):
    monkeypatch.setattr(system.shutil, "which", lambda cmd: None)
    with pytest.raises(ToolError, match="systemd"):
        system.service_status("sshd")


# --- network ---------------------------------------------------------------------------------


def test_network_status(commands, monkeypatch):
    commands[("nmcli", "-t", "networking")] = "full\n"
    commands[("nmcli", "-t", "-f", "NAME,TYPE,DEVICE")] = (
        "Livebox\\:5G:802-11-wireless:wlp2s0\nlo:loopback:lo\nwg0:wireguard:wg0\n"
    )
    commands[("nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL")] = " :Voisin:40\n*:Livebox\\:5G:72\n"
    commands[("ip",)] = '[{"dst":"default","gateway":"192.168.1.1","dev":"wlp2s0"}]'
    commands[("resolvectl",)] = "Global:\nLink 2 (wlp2s0): 192.168.1.1 fd00::1\n"
    Addr = namedtuple("Addr", "family address")
    monkeypatch.setattr(
        system.psutil,
        "net_if_addrs",
        lambda: {
            "lo": [Addr(SimpleNamespace(name="AF_INET"), "127.0.0.1")],
            "wlp2s0": [
                Addr(SimpleNamespace(name="AF_INET"), "192.168.1.20"),
                Addr(SimpleNamespace(name="AF_INET6"), "fe80::1"),
            ],
        },
    )
    Stat = namedtuple("Stat", "isup speed")
    monkeypatch.setattr(system.psutil, "net_if_stats", lambda: {"lo": Stat(True, 0), "wlp2s0": Stat(True, 0)})
    assert system.network_status() == (
        "Accès à Internet : oui.\n"
        "Connexions actives : Wi-Fi « Livebox:5G » (wlp2s0), signal 72 % ; VPN WireGuard « wg0 » (wg0).\n"
        "Adresses : wlp2s0 : 192.168.1.20.\n"
        "Passerelle : 192.168.1.1 (wlp2s0).\n"
        "DNS : 192.168.1.1, fd00::1."
    )


def test_listening_programs(commands, monkeypatch):
    Conn = namedtuple("Conn", "type laddr raddr status pid")
    Addr = namedtuple("Addr", "ip port")
    tcp, udp = SimpleNamespace(name="SOCK_STREAM"), SimpleNamespace(name="SOCK_DGRAM")
    connections = [
        Conn(tcp, Addr("0.0.0.0", 22), (), psutil.CONN_LISTEN, None),
        Conn(tcp, Addr("127.0.0.1", 8828), (), psutil.CONN_LISTEN, 10),
        Conn(tcp, Addr("127.0.0.1", 8829), (), psutil.CONN_LISTEN, 10),
        Conn(udp, Addr("::", 1716), (), psutil.CONN_NONE, 11),
        Conn(tcp, Addr("192.168.1.20", 50000), Addr("1.2.3.4", 443), psutil.CONN_ESTABLISHED, 12),
        Conn(tcp, Addr("192.168.1.20", 50001), Addr("1.2.3.4", 443), psutil.CONN_ESTABLISHED, 12),
    ]
    names = {10: "codium", 11: "kdeconnectd", 12: "firefox"}
    monkeypatch.setattr(system.psutil, "net_connections", lambda kind: connections)
    monkeypatch.setattr(system.psutil, "Process", lambda pid: SimpleNamespace(name=lambda: names[pid]))
    assert system._ports() == [
        "Programmes à l'écoute :",
        "- service système, SSH : tcp 22, accessible depuis le réseau",
        "- kdeconnectd : udp 1716, accessible depuis le réseau",
        "- codium : tcp 8828, tcp 8829, cet ordinateur seulement",
        "Connexions ouvertes par programme : firefox 2",
    ]
