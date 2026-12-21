"""Blender, driven by Blender Lab's tool server (PLAN 3.39, the user's wish of 14 Dec 2026: the
server they had added by pasting its block, made a catalog card).

Two parts: the extension « MCP » of Blender Lab (lab.blender.org repository), which listens on
``localhost:9876`` from Blender's start (its « Auto Start ») once Blender may go online
(Preferences › System › « Allow Online Access »); and the stdio server ``blender-mcp``, fetched
by uvx from Blender Lab's git (not PyPI's ``blender-mcp``: another project). Each of its tools
sends Python code to the extension, run in Blender's window.

The assistant adds what the user's rules ask of every driven application (catalog.py):

- the extension installed from the settings, by Blender's own command (``blender -c extension``),
  in the Blender that will be driven (the Flatpak and the distribution's package keep their
  settings apart), the right to go online written in its preferences;
- Blender started when a tool needs it (``prepare``), or with a .blend file to open
  (``open_blend_file``, which also opens one in a Blender already open, never over unsaved work);
- saving only when the user's request says so (``save_blend_file``, a ``save_tools``).

Tried on Blender 5.3 (Flatpak) with the extension 1.0.3 (21 Dec 2026): a file opened through the
relay (``bpy.ops.wm.open_mainfile``) keeps it listening; Blender sees the home folder but not the
host's /tmp. Linux only for starting Blender and installing the extension: elsewhere the model
tells the user what to do.
"""

from __future__ import annotations

import json
import logging
import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from orapheo.translations import tr

if TYPE_CHECKING:
    from orapheo.desktop.applications import App

log = logging.getLogger(__name__)

PORT = 9876  # the extension's default
GIT = "git+https://projects.blender.org/lab/blender_mcp.git@v1.0.3#subdirectory=mcp"  # the version tried
EXTENSION = "mcp"  # its id in lab.blender.org
REPO_ID = "lab_blender_org"
REPO_URL = "https://lab.blender.org/"
FLATPAK_ID = "org.blender.Blender"
SNAP_ID = "blender_blender"
MIN_VERSION = (5, 1)  # the extension's blender_version_min
START_WAIT_S = 45.0  # a cold start: a few seconds here, then the extension's 1 s delay
RELAY_WAIT_S = 10.0  # Blender open, its extension not listening yet (just started)
POLL_S = 0.25
CALL_TIMEOUT_S = 60.0
INSTALL_TIMEOUT_S = 180  # its repositories synced from the network

# tools worth opening Blender for (the others read a scene: none without Blender)
OPENS = ("execute_blender_code",)
# answered by the server alone, from the documentation it bundles
OFFLINE = ("search_api_docs", "search_manual_docs", "get_python_api_docs")

OPEN_TOOL = "open_blend_file"
SAVE_TOOL = "save_blend_file"

NOT_OPEN = (
    "Blender n'est pas ouvert : aucune scène à lire. Pour un fichier .blend : open_blend_file "
    "avec son chemin ; pour créer une scène : execute_blender_code (Blender s'ouvre alors)."
)
NO_EXTENSION = (
    "L'extension MCP de Blender n'est pas installée : dire à l'utilisateur de l'installer dans "
    "Réglages › Applications pilotées (« Installer l'extension »), sans réessayer."
)
NO_APP = "Blender est introuvable sur cet ordinateur : le dire à l'utilisateur, sans réessayer."
NO_RELAY = (
    "Blender est ouvert mais son extension MCP n'écoute pas : dire à l'utilisateur de cocher, "
    "dans Blender, Edit › Preferences › System › « Allow Online Access », puis dans "
    "Preferences › Add-ons › MCP « Start MCP Bridge Server » ; ne pas réessayer."
)

_lock = threading.Lock()  # two calls at once: Blender started once


# --- where Blender keeps its settings --------------------------------------------------------


def config_base(app: App | None, home: Path | None = None) -> Path:
    """The folder of Blender's settings per version, for this installation of it."""
    home = home or Path.home()
    app_id = app.id if app is not None else ""
    if sys.platform == "win32":
        appdata = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
        return appdata / "Blender Foundation" / "Blender"
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "Blender"
    if app_id.startswith(FLATPAK_ID):
        return home / ".var" / "app" / FLATPAK_ID / "config" / "blender"
    if app_id.startswith(SNAP_ID):
        return home / "snap" / "blender" / "current" / ".config" / "blender"
    return Path(os.environ.get("XDG_CONFIG_HOME", home / ".config")) / "blender"


def _version(name: str) -> tuple[int, int] | None:
    found = re.fullmatch(r"(\d+)\.(\d+)", name)
    return (int(found[1]), int(found[2])) if found else None


def newest_settings(app: App | None, home: Path | None = None) -> Path | None:
    """The settings folder of the newest Blender of this installation (made at its first
    start), or None."""
    base = config_base(app, home)
    if not base.is_dir():
        return None
    found = [f for f in base.iterdir() if f.is_dir() and _version(f.name)]
    return max(found, key=lambda f: _version(f.name) or (0, 0), default=None)


def extension_of(settings: Path) -> tuple[Path, str] | None:
    """The extension installed in these settings (any repository): its folder, its version."""
    import tomllib

    for manifest in sorted((settings / "extensions").glob(f"*/{EXTENSION}/blender_manifest.toml")):
        try:
            data = tomllib.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if data.get("id") == EXTENSION and "Blender Lab" in str(data.get("maintainer", "")):
            return manifest.parent, str(data.get("version", ""))
    return None


def _blenders(apps: list[App] | None) -> list[App]:
    from orapheo.catalog import BLENDER, is_app

    if apps is None:
        from orapheo.desktop.applications import installed_apps

        apps = installed_apps()
    return [a for a in apps if is_app(BLENDER, a)]


def target(apps: list[App] | None = None, home: Path | None = None) -> App | None:
    """The Blender to drive: the one whose settings hold the extension, else the newest started
    once, else the first found."""
    blenders = _blenders(apps)
    for app in blenders:
        settings = newest_settings(app, home)
        if settings is not None and extension_of(settings):
            return app

    def newest(app: App) -> tuple[int, int]:
        settings = newest_settings(app, home)
        return _version(settings.name) or (0, 0) if settings is not None else (0, 0)

    return max(blenders, key=newest, default=None)


def plugin_state(home: Path | None = None, apps: list[App] | None = None) -> tuple[bool, str]:
    """(ready, what is said of the extension in Blender)."""
    app = target(apps, home)
    settings = newest_settings(app, home) if app is not None else None
    if settings is None:
        return False, tr("Blender n'a encore jamais été lancé : lancez-le une fois")
    version = settings.name
    if (found := extension_of(settings)) is not None:
        return True, tr("extension MCP {ext} installée dans Blender {version}").format(
            ext=found[1], version=version
        )
    if (_version(version) or (0, 0)) < MIN_VERSION:
        return False, tr("Blender {version} : son extension MCP demande Blender 5.1 ou plus récent").format(
            version=version
        )
    return False, tr("extension MCP pas encore installée dans Blender {version}").format(version=version)


def can_install(home: Path | None = None) -> bool:
    """The extension can be installed now: Linux (Blender's command, run from its launcher), a
    Blender recent enough, started once."""
    if not sys.platform.startswith("linux"):
        return False
    app = target(home=home)
    settings = newest_settings(app, home) if app is not None else None
    return settings is not None and (_version(settings.name) or (0, 0)) >= MIN_VERSION


def _blender_cli(app: App, args: list[str]) -> str:
    """Blender run in the background with ``args`` (its launcher's command: the Flatpak's
    own): what it said. RuntimeError when it failed."""
    from orapheo.mcp_servers.apps import exec_command, launch_env

    command = exec_command(app, ["--background", *args])
    try:
        done = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=INSTALL_TIMEOUT_S,
            stdin=subprocess.DEVNULL,
            env=launch_env(app),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(tr("Blender n'a pas pu être lancé : {error}").format(error=exc)) from exc
    said = f"{done.stdout}\n{done.stderr}".strip()
    if done.returncode != 0:
        lines = [line for line in said.splitlines() if "rror" in line or "not found" in line]
        raise RuntimeError("\n".join(lines[-3:]) or said[-400:])
    return said


# Blender's own preference, which the extension needs to listen (and keeps for every extension)
ONLINE_CODE = (
    "import bpy; p = bpy.context.preferences; p.system.use_online_access = True; "
    "p.is_dirty = True; bpy.ops.wm.save_userpref()"
)


def install() -> str:
    """Install the extension in the Blender to drive, from lab.blender.org (its repository added
    when missing), enabled, Blender allowed online. RuntimeError when it failed."""
    app = target()
    if app is None:
        raise RuntimeError(tr("Blender est introuvable"))
    if running():  # it would write its own preferences back when closed
        raise RuntimeError(tr("refermez Blender d'abord, puis recommencez"))
    repos = _blender_cli(app, ["-c", "extension", "repo-list"])
    if REPO_URL.rstrip("/") not in repos:  # added twice, it would be « lab.blender.org.001 »
        _blender_cli(
            app,
            [
                "--online-mode",
                "-c",
                "extension",
                "repo-add",
                "--name",
                "lab.blender.org",
                "--url",
                REPO_URL,
                REPO_ID,
            ],
        )
    try:
        said = _blender_cli(
            app, ["--online-mode", "-c", "extension", "install", EXTENSION, "--sync", "--enable"]
        )
    except RuntimeError as exc:
        if "No installable packages" not in str(exc):  # already there
            raise
        said = str(exc)
    _blender_cli(app, ["--python-expr", ONLINE_CODE])
    log.info("Blender's MCP extension installed in %s", app.id)
    return said


# --- Blender running, its extension listening ------------------------------------------------


def listening() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=0.5):
            return True
    except OSError:
        return False


def running() -> bool:
    """A Blender window open in this session (a process named blender, not in the background:
    the Flatpak's shows on the host too)."""
    if not sys.platform.startswith("linux"):
        return False
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            if (proc / "comm").read_text().strip() != "blender":
                continue
            args = (proc / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if not {b"-b", b"--background"} & set(args):
            return True
    return False


def _wait(seconds: float) -> bool:
    began = time.monotonic()
    while time.monotonic() - began < seconds:
        if listening():
            return True
        time.sleep(POLL_S)
    return listening()


def _launch(given: list[str]) -> str:
    """Blender started (with ``given``: a file), "" once its extension listens, else what to tell
    the model."""
    from orapheo.catalog import BLENDER
    from orapheo.catalog import plugin_state as card_state
    from orapheo.mcp_servers.apps import launch_args

    if not card_state(BLENDER)[0]:
        return NO_EXTENSION
    app = target()
    if app is None:
        return NO_APP
    began = time.monotonic()
    try:
        launch_args(app, given)
    except Exception as exc:
        log.warning("Blender not started: %s", exc)
        return f"Blender n'a pas pu être lancé ({exc}) : le dire à l'utilisateur."
    if _wait(START_WAIT_S):
        log.info("Blender's extension listening %.1f s after its start", time.monotonic() - began)
        return ""
    log.warning("Blender's extension not listening %.0f s after its start", START_WAIT_S)
    return NO_RELAY


def prepare(tool: str) -> str:
    """Before a call of blender-mcp's ``tool``: "" when it can be made (the extension listens,
    or Blender was just started), else what to tell the model instead of calling it."""
    if tool in OFFLINE or listening() or not sys.platform.startswith("linux"):
        return ""  # elsewhere the tool answers « Cannot connect to Blender »: its advice says what to do
    with _lock:
        if running():
            return "" if _wait(RELAY_WAIT_S) else NO_RELAY
        if tool not in OPENS:
            return NOT_OPEN
        return _launch([])


def _reach(given: list[str]) -> tuple[str, bool]:
    """Blender's extension reached for ``given`` (a file): (what to tell the model, or "";
    whether Blender was started with it)."""
    with _lock:
        if listening():
            return "", False
        if not sys.platform.startswith("linux"):
            return (
                "Blender n'est pas ouvert, ou son extension MCP n'écoute pas : le dire à l'utilisateur.",
                False,
            )
        if running():
            return ("" if _wait(RELAY_WAIT_S) else NO_RELAY), False
        return _launch(given), True


# --- the relay, for the assistant's own tools -------------------------------------------------


def send(code: str, timeout: float = CALL_TIMEOUT_S) -> dict[str, Any]:
    """``code`` run in Blender by its extension (as blender-mcp sends it): its answer
    (``status``, ``result`` or ``message``). ConnectionError when Blender is not reached."""
    request = json.dumps({"type": "execute", "code": code, "strict_json": True}) + "\0"
    buf = bytearray()
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=timeout) as sock:
            sock.sendall(request.encode("utf-8"))
            while b"\0" not in buf:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                buf.extend(chunk)
    except OSError as exc:
        raise ConnectionError(f"Blender injoignable : {exc}") from exc
    try:
        return json.loads(bytes(buf).partition(b"\0")[0].decode("utf-8"))
    except ValueError as exc:
        raise ConnectionError(f"réponse de Blender illisible : {exc}") from exc


def _result(code: str) -> dict[str, Any]:
    answer = send(code)
    if answer.get("status") != "ok":
        raise LookupError(f"Blender a répondu par une erreur : {str(answer.get('message', ''))[-600:]}")
    result = answer.get("result")
    return result if isinstance(result, dict) else {}


STATE_CODE = "import bpy\nresult = {'path': bpy.data.filepath, 'dirty': bpy.data.is_dirty}"
UNDO_NAME = "Orapheo"  # the step's name in Edit › Undo History
UNDO_CODE = f"import bpy\nbpy.ops.ed.undo_push(message={UNDO_NAME!r})\nresult = {{}}"
UNDONE = ("execute_blender_code",)  # changes made by code: neither an undo step nor the file marked changed


def after_call(tool: str) -> None:
    """After code run in Blender (``ServerSpec.after_call``): an undo step made. Without it,
    what the code changed through bpy.data was not undone by Ctrl+Z, nor marked unsaved (Blender
    5.3, 21 Dec 2026: a file opened next lost it without a word)."""
    if tool not in UNDONE:
        return
    try:
        send(UNDO_CODE, timeout=10)
    except ConnectionError as exc:
        log.debug("No undo step made in Blender: %s", exc)


def _shown(path: str) -> str:
    from orapheo.agent.tools import home_as_tilde

    return home_as_tilde(path) if path else "sans nom"


def _blend_path(value: Any) -> Path:
    text = str(value or "").strip()
    if not text:
        raise LookupError("path manquant : le chemin exact du fichier .blend")
    return Path(os.path.expanduser(text))


async def open_blend_file(arguments: dict[str, Any]) -> str:
    import asyncio

    path = _blend_path(arguments.get("path"))
    if path.suffix.lower() != ".blend":
        raise LookupError(
            f"{path.name} n'est pas un fichier .blend : l'importer dans la scène ouverte avec "
            "execute_blender_code (bpy.ops.import_scene.gltf, bpy.ops.wm.obj_import, "
            "bpy.ops.import_scene.fbx, bpy.ops.wm.stl_import)"
        )
    if not path.is_file():
        raise LookupError(
            f"Fichier introuvable : {_shown(str(path))} (chemin jamais deviné : le chercher d'abord)"
        )
    shown = _shown(str(path))
    problem, launched = await asyncio.to_thread(_reach, [str(path)])
    if problem:
        raise LookupError(problem)
    if launched:
        return f"Blender ouvert avec {shown}."
    state = await asyncio.to_thread(_result, STATE_CODE)
    current = str(state.get("path", ""))
    if current and os.path.realpath(current) == os.path.realpath(path):
        return f"{shown} est déjà ouvert dans Blender."
    if state.get("dirty") and not arguments.get("discard_changes"):
        raise LookupError(
            f"Le fichier ouvert dans Blender ({_shown(current)}) a des modifications non "
            "enregistrées : ne rien ouvrir. Demander à l'utilisateur s'il faut d'abord "
            f"l'enregistrer ({SAVE_TOOL}) ou abandonner ses modifications (redemander alors "
            "avec discard_changes)."
        )
    code = (
        "import bpy\n"
        f"bpy.ops.wm.open_mainfile(filepath={str(path)!r})\n"
        "result = {'path': bpy.data.filepath, 'objects': len(bpy.data.objects)}"
    )
    opened = await asyncio.to_thread(_result, code)
    where = _shown(str(opened.get("path", path)))
    return f"Ouvert dans Blender : {where} ({opened.get('objects', '?')} objets)."


async def save_blend_file(arguments: dict[str, Any]) -> str:
    import asyncio

    if not await asyncio.to_thread(listening):
        raise LookupError("Blender n'est pas ouvert (ou son extension n'écoute pas) : rien à enregistrer.")
    state = await asyncio.to_thread(_result, STATE_CODE)
    current = str(state.get("path", ""))
    given = arguments.get("path")
    if given:
        path = _blend_path(given)
        if path.suffix.lower() != ".blend":
            path = path.with_name(path.name + ".blend")
        same = bool(current) and os.path.realpath(current) == os.path.realpath(path)
        if path.exists() and not same:
            raise LookupError(
                f"{_shown(str(path))} existe déjà : ne jamais l'écraser ; choisir un autre nom avec "
                "l'utilisateur."
            )
        if not path.parent.is_dir():
            raise LookupError(f"Dossier introuvable : {_shown(str(path.parent))} (create_folder d'abord)")
        code = (
            f"import bpy\nbpy.ops.wm.save_as_mainfile(filepath={str(path)!r})\n"
            "result = {'path': bpy.data.filepath}"
        )
    elif current:
        code = "import bpy\nbpy.ops.wm.save_mainfile()\nresult = {'path': bpy.data.filepath}"
    else:
        raise LookupError(
            "Le fichier ouvert dans Blender n'a pas encore de nom : redemander avec path, un "
            "nouveau fichier .blend choisi avec l'utilisateur (« ~/Documents/scene.blend »)."
        )
    saved = await asyncio.to_thread(_result, code)
    return f"Enregistré : {_shown(str(saved.get('path', '')))}."


OPEN_SCHEMA = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "description": "Chemin exact du fichier .blend (« ~/… » accepté)."},
        "discard_changes": {
            "type": "boolean",
            "description": (
                "Seulement quand l'utilisateur a dit d'abandonner les modifications du fichier ouvert."
            ),
        },
    },
    "required": ["path"],
}
SAVE_SCHEMA = {
    "type": "object",
    "properties": {
        "path": {
            "type": "string",
            "description": (
                "Seulement pour enregistrer sous un nouveau nom (fichier sans nom, ou « enregistre sous »)."
            ),
        },
    },
}


def local_tools() -> list[Any]:
    """The assistant's own tools for Blender (``ServerSpec.local_tools``)."""
    from orapheo.agent.tools import LocalTool

    return [
        LocalTool(
            OPEN_TOOL,
            "Ouvre un fichier .blend dans Blender (Blender lancé avec lui s'il est fermé ; "
            "chargé dans la fenêtre ouverte sinon, jamais par-dessus des modifications non "
            "enregistrées).",
            OPEN_SCHEMA,
            open_blend_file,
            risky=False,
        ),
        LocalTool(
            SAVE_TOOL,
            "Enregistre le fichier ouvert dans Blender (Blender garde l'ancienne version en "
            ".blend1), seulement quand la demande de l'utilisateur dit d'enregistrer.",
            SAVE_SCHEMA,
            save_blend_file,
            risky=False,
        ),
    ]
