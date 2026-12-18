"""The assistant's own extension for VSCodium / VS Code (extensions/vscode), installed in the editor.

The extension serves the editor's tools at ``http://127.0.0.1:8767/mcp`` while the editor runs
(the window last in front holds that address): the active editor and its selection, edits
proposed in the editor's diff view and applied to the buffer once the user accepts (decided
with the user on 17 December 2026; PLAN.md).

Installing (the user's go, « Applications pilotées »): the ``.vsix`` shipped with the assistant
(built from extensions/vscode by ``npm run package``, copied next to this file) is added by the
editor's own command line (``codium --install-extension``), which works while the editor runs;
a token is written in the assistant's configuration folder (``vscode-token``, readable by the
user only), where the extension reads it: without it, the extension serves nothing.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from aivoicecontrol import appdirs
from aivoicecontrol.translations import tr

log = logging.getLogger(__name__)

VERSION = "0.1.3"
EXTENSION_ID = "aivoicecontrol.aivoicecontrol-vscode"
VSIX = Path(__file__).with_name(f"aivoicecontrol-vscode-{VERSION}.vsix")
KNOWN_TOOLS = Path(__file__).with_name("vscode_tools.json")  # what it lists (scripts/check_vscode.py)
PORT = 8767
URL = f"http://127.0.0.1:{PORT}/mcp"
TOKEN_FILE = "vscode-token"
EDITORS = ("codium", "code")  # VSCodium first: the free build
PROCESSES = {"codium", "codium.exe", "vscodium", "code", "code.exe", "code-oss"}
COMMAND_TIMEOUT_S = 120


def token_path() -> Path:
    return appdirs.config_dir() / TOKEN_FILE


def token() -> str:
    try:
        return token_path().read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def write_token() -> str:
    """A token written for the extension (kept when there is one): readable by the user only."""
    if found := token():
        return found
    value = secrets.token_urlsafe(32)
    path = token_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(value + "\n")
    os.replace(tmp, path)
    return value


def _windows_candidates(name: str) -> list[Path]:
    local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "Programs"
    folders = {"codium": ["VSCodium"], "code": ["Microsoft VS Code"]}[name]
    found = []
    for base in (local, Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))):
        found += [base / folder / "bin" / f"{name}.cmd" for folder in folders]
    return found


def editor_command() -> list[str] | None:
    """The command line of the editor installed (VSCodium first), or None."""
    for name in EDITORS:
        if found := shutil.which(name):
            return [found]
        if sys.platform == "win32":
            for candidate in _windows_candidates(name):
                if candidate.is_file():
                    return [str(candidate)]
    if shutil.which("flatpak"):
        for app in ("com.vscodium.codium", "com.visualstudio.code"):
            if (Path.home() / ".var" / "app" / app).is_dir():
                return ["flatpak", "run", app]
    return None


def _run(command: list[str], *args: str) -> subprocess.CompletedProcess[str]:
    from aivoicecontrol.mcp_servers._common import without_own_python

    return subprocess.run(
        [*command, *args],
        capture_output=True,
        text=True,
        timeout=COMMAND_TIMEOUT_S,
        stdin=subprocess.DEVNULL,
        env=without_own_python(dict(os.environ)),
    )


def extensions_folder(command: list[str]) -> Path:
    """Where the editor keeps its extensions (VSCodium: ``~/.vscode-oss``, VS Code: ``~/.vscode``)."""
    joined = " ".join(command).lower()
    if "com.vscodium.codium" in joined:
        return Path.home() / ".var" / "app" / "com.vscodium.codium" / "data" / "codium" / "extensions"
    if "com.visualstudio.code" in joined:
        return Path.home() / ".var" / "app" / "com.visualstudio.code" / "data" / "vscode" / "extensions"
    return Path.home() / (".vscode-oss" if "codium" in joined else ".vscode") / "extensions"


def _listed_version(folder: Path) -> str | bool | None:
    """The version in the editor's list of extensions (``extensions.json``, without those it
    set aside, ``.obsolete``); False when that list cannot be read."""
    try:
        listed = json.loads((folder / "extensions.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    try:
        obsolete = json.loads((folder / ".obsolete").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        obsolete = {}
    for entry in listed if isinstance(listed, list) else []:
        identifier = str((entry.get("identifier") or {}).get("id", "")).lower()
        if identifier == EXTENSION_ID and not obsolete.get(entry.get("relativeLocation", "")):
            return str(entry.get("version") or "?")
    return None


def installed_version(command: list[str] | None = None) -> str | None:
    """The version of the extension installed in the editor, or None: read in its list of
    extensions (at once), else asked to the editor's command line."""
    command = command or editor_command()
    if command is None:
        return None
    found = _listed_version(extensions_folder(command))
    if found is not False:
        return found  # type: ignore[return-value]
    try:
        listed = _run(command, "--list-extensions", "--show-versions").stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    for line in listed.splitlines():
        name, _, version = line.strip().partition("@")
        if name.lower() == EXTENSION_ID:
            return version or "?"
    return None


@dataclass
class State:
    editor: list[str] | None
    version: str | None  # of the extension installed
    token: str


def state() -> State:
    command = editor_command()
    return State(command, installed_version(command) if command else None, token())


def running() -> bool:
    """The editor runs (any window): its extension listens, or soon will."""
    import psutil

    for process in psutil.process_iter(["name"]):
        if (process.info.get("name") or "").lower() in PROCESSES:
            return True
    return False


def install() -> str:
    """The extension installed in the editor and its token written: what was done. RuntimeError
    when it could not be."""
    command = editor_command()
    if command is None:
        raise RuntimeError("ni VSCodium (codium) ni VS Code (code) n'est installé")
    done = []
    if not token():
        write_token()
        done.append("jeton d'accès écrit")
    if installed_version(command) != VERSION:
        if not VSIX.is_file():
            raise RuntimeError(f"l'extension de l'assistant manque à cette installation ({VSIX.name})")
        try:
            result = _run(command, "--install-extension", str(VSIX), "--force")
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"installation de l'extension impossible : {exc}") from exc
        if result.returncode != 0 or installed_version(command) != VERSION:
            said = (result.stderr or result.stdout).strip()
            raise RuntimeError(f"installation de l'extension refusée par l'éditeur : {said[-400:]}")
        done.append(f"extension {VERSION} installée")
    log.info("Editor extension set up (%s): %s", " ".join(command), ", ".join(done) or "nothing to do")
    return ", ".join(done) or "déjà en place"


def plugin_state() -> tuple[bool, str]:
    """(ready, what is said of the extension in the user's editor)."""
    found = state()
    if found.editor is None:
        return False, tr("ni VSCodium ni VS Code n'est installé")
    if found.version is None:
        return False, tr("extension de l'assistant pas encore installée dans l'éditeur")
    if not found.token:
        return False, tr("extension installée, sans jeton d'accès : à réinstaller")
    if found.version != VERSION:
        return False, tr("extension {version} installée, la {wanted} est à installer").format(
            version=found.version, wanted=VERSION
        )
    return True, tr("extension de l'assistant {version} installée dans l'éditeur").format(
        version=found.version
    )
