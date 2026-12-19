"""The assistant's own extension for VSCodium / VS Code (extensions/vscode), installed in the editor.

The extension serves the editor's tools at ``http://127.0.0.1:8767/mcp`` while the editor runs
(the window last in front holds that address): the active editor and its selection, edits
proposed in the editor's diff view and applied to the buffer once the user accepts (decided
with the user on 17 December 2026; PLAN.md).

Installing (the user's go, « Applications pilotées »): the ``.vsix`` shipped with the assistant
(built from extensions/vscode by ``npm run package``, copied next to this file) is added by the
editor's own command line (``codium --install-extension``), which works while the editor runs,
in each editor present (VSCodium and VS Code both: the user may choose either; asked by the
user on 19 December 2026); a token is written in the assistant's configuration folder
(``vscode-token``, readable by the user only), where the extension reads it: without it, the
extension serves nothing.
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

from orapheo import appdirs
from orapheo.translations import tr

log = logging.getLogger(__name__)

VERSION = "0.2.0"
EXTENSION_ID = "orapheo.orapheo-vscode"
# its identifier until 19 December 2026 (AIVoiceControl): seen as an old version, removed once
# the new one is installed (both would want the same port)
OLD_EXTENSION_ID = "aivoicecontrol.aivoicecontrol-vscode"
VSIX = Path(__file__).with_name(f"orapheo-vscode-{VERSION}.vsix")
KNOWN_TOOLS = Path(__file__).with_name("vscode_tools.json")  # what it lists (scripts/check_vscode.py)
PORT = 8767
URL = f"http://127.0.0.1:{PORT}/mcp"
TOKEN_FILE = "vscode-token"
EDITORS = ("codium", "code")  # VSCodium first: the free build
EDITOR_NAMES = {"codium": "VSCodium", "code": "VS Code"}
FLATPAKS = {"codium": "com.vscodium.codium", "code": "com.visualstudio.code"}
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


@dataclass(frozen=True)
class Editor:
    name: str  # "VSCodium" or "VS Code", as the user knows it
    command: list[str]


def editors() -> list[Editor]:
    """The editors installed (VSCodium first), each once: its command line, else its flatpak."""
    found = []
    for name in EDITORS:
        command = None
        if program := shutil.which(name):
            command = [program]
        elif sys.platform == "win32":
            command = next(([str(c)] for c in _windows_candidates(name) if c.is_file()), None)
        flatpak = Path.home() / ".var" / "app" / FLATPAKS[name]
        if command is None and shutil.which("flatpak") and flatpak.is_dir():
            command = ["flatpak", "run", FLATPAKS[name]]
        if command is not None:
            found.append(Editor(EDITOR_NAMES[name], command))
    return found


def editor_command() -> list[str] | None:
    """The command line of the first editor installed (VSCodium first), or None."""
    return next((editor.command for editor in editors()), None)


def editor_of(app_name: str) -> str:
    """The editor an application of the system is (its name): "VSCodium" or "VS Code"."""
    return EDITOR_NAMES["codium"] if "codium" in app_name.lower() else EDITOR_NAMES["code"]


def _run(command: list[str], *args: str) -> subprocess.CompletedProcess[str]:
    from orapheo.mcp_servers._common import without_own_python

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
    program = Path(command[0]).name.lower()  # the program, not its folders (« vscodium » in a path)
    return Path.home() / (".vscode-oss" if "codium" in program else ".vscode") / "extensions"


def _listed_version(folder: Path, extension_id: str = EXTENSION_ID) -> str | bool | None:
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
        if identifier == extension_id and not obsolete.get(entry.get("relativeLocation", "")):
            return str(entry.get("version") or "?")
    return None


def installed_version(command: list[str] | None = None, extension_id: str = EXTENSION_ID) -> str | None:
    """The version of the extension installed in the editor, or None: read in its list of
    extensions (at once), else asked to the editor's command line. Without it, the version of
    the extension of the old name: an old version to replace."""
    command = command or editor_command()
    if command is None:
        return None
    found = _listed_version(extensions_folder(command), extension_id)
    if found is False:
        try:
            listed = _run(command, "--list-extensions", "--show-versions").stdout
        except (OSError, subprocess.TimeoutExpired):
            return None
        found = None
        for line in listed.splitlines():
            name, _, version = line.strip().partition("@")
            if name.lower() == extension_id:
                found = version or "?"
    if found is None and extension_id == EXTENSION_ID:
        return installed_version(command, OLD_EXTENSION_ID)
    return found  # type: ignore[return-value]


def _remove_old(editor: Editor) -> str | None:
    """The extension of the old name removed from the editor: what was done, or None."""
    if installed_version(editor.command, OLD_EXTENSION_ID) is None:
        return None
    try:
        result = _run(editor.command, "--uninstall-extension", OLD_EXTENSION_ID)
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("Old extension not removed from %s: %s", editor.name, exc)
        return None
    if result.returncode != 0:
        log.warning(
            "Old extension not removed from %s: %s", editor.name, (result.stderr or result.stdout)[-400:]
        )
        return None
    return f"ancienne extension retirée de {editor.name}"


@dataclass
class State:
    editors: list[tuple[Editor, str | None]]  # each editor installed, the extension's version there
    token: str


def state() -> State:
    return State([(editor, installed_version(editor.command)) for editor in editors()], token())


def running() -> bool:
    """The editor runs (any window): its extension listens, or soon will."""
    import psutil

    for process in psutil.process_iter(["name"]):
        if (process.info.get("name") or "").lower() in PROCESSES:
            return True
    return False


def install() -> str:
    """The extension installed in each editor present and its token written: what was done.
    RuntimeError when it could not be (in one editor at least: the others are installed)."""
    found = editors()
    if not found:
        raise RuntimeError("ni VSCodium (codium) ni VS Code (code) n'est installé")
    done, failed = [], []
    if not token():
        write_token()
        done.append("jeton d'accès écrit")
    for editor in found:
        if installed_version(editor.command) == VERSION:
            if removed := _remove_old(editor):
                done.append(removed)
            continue
        if not VSIX.is_file():
            raise RuntimeError(f"l'extension de l'assistant manque à cette installation ({VSIX.name})")
        try:
            result = _run(editor.command, "--install-extension", str(VSIX), "--force")
        except (OSError, subprocess.TimeoutExpired) as exc:
            failed.append(f"{editor.name} : installation impossible ({exc})")
            continue
        if result.returncode != 0 or installed_version(editor.command) != VERSION:
            said = (result.stderr or result.stdout).strip()
            failed.append(f"{editor.name} : installation refusée par l'éditeur ({said[-400:]})")
            continue
        done.append(f"extension {VERSION} installée dans {editor.name}")
        if removed := _remove_old(editor):
            done.append(removed)
    log.info(
        "Editor extension set up (%s): %s%s",
        ", ".join(editor.name for editor in found),
        ", ".join(done) or "nothing to do",
        f"; failed: {'; '.join(failed)}" if failed else "",
    )
    if failed:
        raise RuntimeError("; ".join(failed + done))
    return ", ".join(done) or "déjà en place"


def _names(editors_: list[Editor]) -> str:
    names = [editor.name for editor in editors_]
    if len(names) < 2:
        return "".join(names)
    return tr("{first} et {last}").format(first=", ".join(names[:-1]), last=names[-1])


def plugin_state(app_name: str | None = None) -> tuple[bool, str]:
    """(ready, what is said of the extension in the user's editors); with the name of an
    application of the system, in that editor only (the one chosen in « Bureau »)."""
    found = state()
    if app_name is not None:
        wanted = editor_of(app_name)
        found.editors = [(editor, version) for editor, version in found.editors if editor.name == wanted]
    if not found.editors:
        return False, tr("ni VSCodium ni VS Code n'est installé")
    missing = [editor for editor, version in found.editors if version is None]
    old = [(editor, version) for editor, version in found.editors if version not in (None, VERSION)]
    if missing or old:
        said = []
        if missing:
            said.append(
                tr("extension de l'assistant pas encore installée dans {editors}").format(
                    editors=_names(missing)
                )
            )
        for editor, version in old:
            said.append(
                tr("extension {version} installée dans {editor}, la {wanted} est à installer").format(
                    version=version, editor=editor.name, wanted=VERSION
                )
            )
        return False, " ; ".join(said)
    if not found.token:
        return False, tr("extension installée, sans jeton d'accès : à réinstaller")
    return True, tr("extension de l'assistant {version} installée dans {editors}").format(
        version=VERSION, editors=_names([editor for editor, _ in found.editors])
    )
