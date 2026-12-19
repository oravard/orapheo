"""MailCraft's own tool server, bridged to its window (PLAN 3.34, asked by the user: the first
other Craft application tried after WordCraft).

MailCraft (UCS Labs, MIT or Apache-2.0) ships ``mailcraft-cli`` beside its window, whose
``mcp --connect 127.0.0.1:<port>`` serves its tools by driving the open window. The window
listens only when started with a control port (``MAILCRAFT_CONTROL_PORT``, or ``--control``);
it then writes a random key into its settings folder (``control-key.local-<port>``, mode 0600),
which the bridge reads. With ``MAILCRAFT_CONTROL_AGENTS_ONLY=1`` every request is an agent's:
sending, deleting for good, accounts, options are asked about in the window (« Don't » by
default, no answer in 50 s is a no), whatever is asked over the channel.

The assistant starts MailCraft with these variables when one of its tools is needed (``prepare``)
and when it opens it for the user (``launch_env``); they are also put in the session
(session_env.py), so that a window the user opens from the menu is reachable (Linux: from the
next session; Windows: at once). A window opened without them cannot be reached, and a second
one is not started beside it (its single instance): the model asks the user to close it.

Its window asking anyway, the assistant does not ask too for what it asks (``asks_user``: the
user's choice, 19 Dec 2026, after a sending confirmed twice): a send, and every command MailCraft
keeps for its owner (deleting for good, accounts, options) or refuses to agents, as its
``commands --json`` classes them; what MailCraft lets an agent do alone (filing, marking, the
trash, writing a reply) keeps the assistant's confirmation.

Tried on MailCraft 0.18.0 (19 Dec 2026, sample mailbox, settings apart): listening 0.5 s after
the start, every tool answered in 0.04 s; the bridge outlives the window (« not reachable » at
once while it is closed) and reaches it again once reopened; ``send_message`` was asked about in
the window and given up after 50 s. Without a window listening, the bridge stops at once: it
is started only once the window listens (agent/remote.py ``Link``, joined at the first call).
"""

from __future__ import annotations

import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aivoicecontrol.connectors import Program, server_command
from aivoicecontrol.userdirs import normalize

if TYPE_CHECKING:
    from aivoicecontrol.config import Config
    from aivoicecontrol.desktop.applications import App

log = logging.getLogger(__name__)

APP_ID = "io.github.billsecond.mailcraft"
KEY = "mailcraft"  # its catalog card's (catalog.py), its server's name
PORT = 7991  # the control port of MailCraft's own documentation; on this computer only
ENV = {"MAILCRAFT_CONTROL_PORT": str(PORT), "MAILCRAFT_CONTROL_AGENTS_ONLY": "1"}
PROGRAM = Program(KEY, "mailcraft-cli")
KNOWN_TOOLS = Path(__file__).with_name("mailcraft_tools.json")
START_WAIT_S = 30.0  # 0.5 s here; the AppImage mounted and a large mailbox read the first time
POLL_S = 0.25
CATALOG_ENV = "AIVC_CATALOG"  # the catalog servers added, for the tool servers (launch_env)

OPEN_WITHOUT = (
    "MailCraft est ouvert, mais sans le canal qui laisse l'assistant le piloter (ouvert avant que "
    "ses outils soient ajoutés, ou depuis le menu avant une nouvelle session) : demander à "
    "l'utilisateur de fermer MailCraft puis de redemander ; l'assistant le rouvrira lui-même. Ne "
    "pas réessayer, ni passer par d'autres outils."
)
NO_APP = "MailCraft est introuvable sur cet ordinateur : le dire à l'utilisateur, sans réessayer."
NO_ANSWER = (
    "MailCraft a été lancé mais ne répond pas sur son canal : dire à l'utilisateur de le fermer puis "
    "de redemander ; ne pas réessayer."
)

_lock = threading.Lock()  # two calls at once: MailCraft started once


def is_mailcraft(app: App) -> bool:
    return app.id == f"{APP_ID}.desktop" or "mailcraft" in normalize(app.name).split()


def settings_dir(home: Path | None = None) -> Path:
    """Where MailCraft keeps its settings, its mailbox and the channel's key."""
    home = home or Path.home()
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming") / "MailCraft"
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "MailCraft"
    return Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "mailcraft"


def relay_command() -> tuple[str, list[str]]:
    """The bridge's command: ``mailcraft-cli`` beside MailCraft (taken out of its AppImage, at
    the same path whatever the version), joining the window's channel; files named by the agent
    only in the user's home folder (written as new files only, never over one)."""
    from aivoicecontrol.desktop.applications import installed_apps

    args = ["mcp", "--connect", f"127.0.0.1:{PORT}", "--files", str(Path.home())]
    app = next((a for a in installed_apps() if is_mailcraft(a)), None)
    try:
        command = server_command(PROGRAM, app, stable=True)
    except OSError as exc:
        log.warning("MailCraft's tool server not found: %s", exc)
        command = None
    if command is None:
        return PROGRAM.program, args
    return command[0], [*command[1:], *args]


# --- what MailCraft asks the user itself --------------------------------------------------------

ASKED_CLASSES = ("owner", "never")  # asked in its window (agents-only, no --allow), or refused
COMMANDS_TIMEOUT_S = 10.0


def asks_user(tool: str, arguments: dict[str, Any]) -> bool:
    """MailCraft asks the user in its window before doing this call (or refuses it to agents):
    the assistant then does not ask. A send always; ``execute`` / ``batch`` when every command
    is one of those."""
    if tool == "send_message":
        return True
    asked = app_asked_commands()
    if tool == "execute":
        return str(arguments.get("command", "")) in asked
    if tool == "batch":
        commands = arguments.get("commands")
        return (
            isinstance(commands, list)
            and bool(commands)
            and all(isinstance(c, dict) and str(c.get("command", "")) in asked for c in commands)
        )
    return False


def app_asked_commands() -> frozenset[str]:
    """The commands MailCraft keeps for its owner or refuses to agents, as its ``commands --json``
    says (its version's), else as tried (``mailcraft_tools.json``)."""
    command = relay_command()[0]
    try:
        stamp = os.stat(command).st_mtime_ns
    except OSError:
        stamp = 0
    return _asked(command, stamp)


@lru_cache(maxsize=4)
def _asked(command: str, stamp: int) -> frozenset[str]:
    if stamp:
        try:
            done = subprocess.run(
                [command, "commands", "--json"],
                capture_output=True,
                text=True,
                timeout=COMMANDS_TIMEOUT_S,
                stdin=subprocess.DEVNULL,
            )
            listed = json.loads(done.stdout)
            found = frozenset(
                str(c["id"]) for c in listed if isinstance(c, dict) and c.get("agent") in ASKED_CLASSES
            )
            if found:
                return found
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
            log.warning("MailCraft's commands not listed: %s", exc)
    try:
        tried = json.loads(KNOWN_TOOLS.read_text(encoding="utf-8")).get("app_asked_commands", [])
    except (OSError, ValueError, AttributeError):
        tried = []
    return frozenset(str(c) for c in tried)


def listening(port: int = PORT) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def _is_window(cmdline: list[str], name: str) -> bool:
    first = os.path.basename((cmdline or [name or ""])[0]).lower()
    return first.startswith("mailcraft") and not first.startswith("mailcraft-cli")


def running() -> bool:
    """A MailCraft window runs in this session (its AppImage, or its program)."""
    import psutil

    for process in psutil.process_iter(["name", "cmdline"]):
        try:
            if _is_window(process.info["cmdline"] or [], process.info["name"] or ""):
                return True
        except (psutil.Error, TypeError, IndexError):
            continue
    return False


def channel_wanted() -> bool:
    """Its card is added (told to the tool servers by ``AIVC_CATALOG``)."""
    return KEY in os.environ.get(CATALOG_ENV, "").split(",")


def launch_env(app: App | None) -> dict[str, str]:
    """Variables MailCraft is started with by the tool servers (« ouvre la messagerie »)."""
    return dict(ENV) if app is not None and is_mailcraft(app) and channel_wanted() else {}


def session_vars(config: Config) -> dict[str, str]:
    """The session's variables for the windows the user opens: its card added (not a server of
    the user's own of the same name)."""
    own = {str(entry.get("name", "")) for entry in config.mcp.servers}
    return dict(ENV) if KEY in config.mcp.catalog and KEY not in own else {}


def prepare(tool: str) -> str:
    """Before a call of one of its tools: "" when the window listens (or was just started with
    its channel), else what to tell the model instead of calling it."""
    if listening():
        return ""
    with _lock:
        if listening():  # started for the call before
            return ""
        return _start(tool)


def _start(tool: str) -> str:
    from aivoicecontrol.catalog import MAILCRAFT, installed
    from aivoicecontrol.desktop.applications import installed_apps
    from aivoicecontrol.mcp_servers.apps import launch_args

    if running():
        return OPEN_WITHOUT
    app = installed(MAILCRAFT, installed_apps())
    if app is None:
        return NO_APP
    began = time.monotonic()
    try:
        launch_args(app, [], env=ENV)
    except Exception as exc:
        log.warning("MailCraft not started: %s", exc)
        return f"MailCraft n'a pas pu être lancé ({exc}) : le dire à l'utilisateur."
    while time.monotonic() - began < START_WAIT_S:
        time.sleep(POLL_S)
        if listening():
            log.info("MailCraft started with its channel for %s in %.1f s", tool, time.monotonic() - began)
            return ""
    log.warning("MailCraft not listening %.0f s after its start", START_WAIT_S)
    return NO_ANSWER
