"""Applications the assistant drives through their own tools (their MCP server): connectors.

Some applications publish little or nothing to the accessibility tree, but come with a tool
server: WordCraft's ``wordcraft-cli mcp`` opens, edits, formats and saves documents far more
surely than keys and clicks in its window. Choosing such an application in the settings for its
role (WordCraft as word processor) is all the user does: its server is looked for where the
application is installed, and given to the agent with the folders it may use. Its tools are
then offered on demand (agent/connectors.py).

WordCraft's server, without a window, reads only inside a read folder and writes only inside a
write folder: the user's Documents, and a folder of its own in them.
"""

from __future__ import annotations

import logging
import os
import re
import shlex
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from aivoicecontrol.appdirs import cache_dir
from aivoicecontrol.userdirs import normalize, user_dirs

if TYPE_CHECKING:
    from aivoicecontrol.agent.tools import ServerSpec
    from aivoicecontrol.config import Config
    from aivoicecontrol.desktop.applications import App

log = logging.getLogger(__name__)

EXTRACT_TIMEOUT_S = 60


@dataclass(frozen=True)
class Connector:
    key: str  # the server's name, as the model sees it
    name: str  # the application's
    role: str  # desktop/recommended.py role it is chosen for
    app_ids: tuple[str, ...]  # its launchers (Linux; on Windows it is recognised by its name)
    program: str  # the tool server's program, beside the application's
    description: str  # its line in the model's catalog; {read} and {write}: its folders
    folder: str  # its write folder, in the user's Documents
    hidden_tools: tuple[str, ...] = ()  # of no use without a window
    # told to the model with its tools (agent/connectors.py); {read} and {write}: its folders,
    # full paths (the model otherwise saves beside the original, refused: one more turn)
    advice: str = ""
    # words of a request about its work: its tools then offered at once, with the advice (the
    # model otherwise starts with the general tools always offered, then changes its mind)
    topics: tuple[str, ...] = ()


WORDCRAFT = Connector(
    "wordcraft",
    "WordCraft",
    "word_processor",
    ("ai.storyteller.wordcraft.desktop",),
    "wordcraft-cli",
    "traitement de texte WordCraft : ouvrir les documents de {read} (.docx, .odt, .rtf, .md, .txt…), "
    "les modifier, les mettre en forme, en créer ; il enregistre seulement dans {write} ; "
    "à préférer à read_document et save_corrected_copy pour ces documents",
    "WordCraft-assistant",
    ("screenshot", "click", "key", "ui_inspect"),
    "Pour ouvrir, lire, corriger, modifier, mettre en forme ou enregistrer un document, utilise les "
    "outils de WordCraft du début à la fin (pas read_document ni save_corrected_copy) : corrections "
    "par execute edit.replaceAll (plusieurs à la fois avec batch), chemins complets. Il n'enregistre "
    "que dans {write} : une copie ou un nouveau document y va (save_document avec un chemin complet "
    "dans ce dossier), jamais à côté de l'original.",
    ("document", "docx", "odt", "traitement de texte"),
)
CONNECTORS = (WORDCRAFT,)


def is_connector_app(connector: Connector, app: App) -> bool:
    return app.id in connector.app_ids or normalize(app.name) == normalize(connector.name)


def chosen_app(connector: Connector, config: Config, apps: list[App]) -> App | None:
    """The application chosen for the connector's role, when it is this connector's."""
    app_id = config.desktop.apps.get(connector.role, "")
    app = next((a for a in apps if a.id == app_id), None)
    return app if app is not None and is_connector_app(connector, app) else None


def installed_app(connector: Connector, apps: list[App]) -> App | None:
    return next((a for a in apps if is_connector_app(connector, a)), None)


# --- the tool server's program --------------------------------------------------------------


def _launcher_program(app: App) -> list[str]:
    """The command of the application's launcher (Linux): « /…/wordcraft.AppImage », or
    « flatpak run … »."""
    import configparser

    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read(app.path, encoding="utf-8")
        return [a for a in shlex.split(parser["Desktop Entry"]["Exec"]) if not re.fullmatch(r"%[a-zA-Z]", a)]
    except (configparser.Error, KeyError, ValueError, OSError):
        return []


def _extracted(connector: Connector, appimage: Path) -> Path | None:
    """The server's program taken out of the application's AppImage (it ships inside), kept in
    the cache and taken out again when the AppImage changes (an update: the same version as
    the application, whose window and files it works with)."""
    stat = appimage.stat()
    folder = cache_dir() / "connectors" / connector.key
    target = folder / f"{stat.st_size}-{int(stat.st_mtime)}" / connector.program
    if target.is_file():
        return target
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder) as work:
        try:  # the AppImage runtime extracts one file: no FUSE nor unsquashfs needed
            subprocess.run(
                [str(appimage), "--appimage-extract", f"usr/bin/{connector.program}"],
                cwd=work,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=EXTRACT_TIMEOUT_S,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("%s not taken out of %s: %s", connector.program, appimage, exc)
            return None
        found = Path(work, "squashfs-root", "usr", "bin", connector.program)
        if not found.is_file():
            log.warning("%s not found in %s", connector.program, appimage)
            return None
        for old in folder.iterdir():  # the previous version's
            if old.is_dir() and old.name != target.parent.name and not old.name.startswith("tmp"):
                shutil.rmtree(old, ignore_errors=True)
        target.parent.mkdir(exist_ok=True)
        shutil.move(found, target)
    target.chmod(0o755)
    log.info("%s taken out of %s", connector.program, appimage)
    return target


def server_command(connector: Connector, app: App | None) -> list[str] | None:
    """How to start the connector's server: in the PATH (a package), beside the application's
    program, in a Flatpak, or taken out of its AppImage. None when not found."""
    if found := shutil.which(connector.program):
        return [found]
    if app is None:
        return None
    if os.name == "nt":
        from aivoicecontrol.platform.windows.apps import program_of

        program = program_of(app)
        beside = program.with_name(f"{connector.program}.exe") if program else None
        return [str(beside)] if beside is not None and beside.is_file() else None
    command = _launcher_program(app)
    if not command:
        return None
    if Path(command[0]).name == "flatpak" and "run" in command:
        flatpak_id = next((a for a in command[command.index("run") + 1 :] if not a.startswith("-")), "")
        return ["flatpak", "run", f"--command={connector.program}", flatpak_id] if flatpak_id else None
    program = Path(command[0])
    if program.suffix.lower() == ".appimage" and program.is_file():
        extracted = _extracted(connector, program)
        return [str(extracted)] if extracted else None
    resolved = Path(shutil.which(command[0]) or command[0])
    beside = resolved.with_name(connector.program)
    return [str(beside)] if beside.is_file() else None


# --- given to the agent ---------------------------------------------------------------------


def folders(connector: Connector, home: Path | None = None) -> tuple[Path, Path]:
    """Read folder (the user's Documents) and write folder (one of its own in them)."""
    home = home or Path.home()
    documents = home / user_dirs(home).get("DOCUMENTS", "Documents")
    return documents, documents / connector.folder


def _shown(path: Path) -> str:
    try:
        return "~/" + path.relative_to(Path.home()).as_posix()
    except ValueError:
        return str(path)


def connector_spec(connector: Connector, command: list[str], home: Path | None = None) -> ServerSpec:
    from aivoicecontrol.agent.tools import ServerSpec

    read, write = folders(connector, home)
    write.mkdir(parents=True, exist_ok=True)
    args = ["mcp", "--headless", "--automation-read-root", str(read), "--automation-write-root", str(write)]
    return ServerSpec(
        connector.key,
        command[0],
        [*command[1:], *args],
        on_demand=True,
        description=connector.description.format(read=_shown(read), write=_shown(write)),
        keywords=[connector.name, *connector.topics],
        hidden_tools=list(connector.hidden_tools),
        advice=connector.advice.format(read=read, write=write),
    )


def connector_specs(config: Config, apps: list[App] | None = None) -> list[ServerSpec]:
    """The servers of the connectors whose application is chosen in the settings (a server of
    the same name in ``[[mcp.servers]]`` takes precedence: the user's own)."""
    configured = {str(entry.get("name", "")) for entry in config.mcp.servers}
    wanted = [c for c in CONNECTORS if config.desktop.apps.get(c.role) and c.key not in configured]
    if not wanted:
        return []
    if apps is None:
        from aivoicecontrol.desktop.applications import installed_apps

        apps = installed_apps()
    specs = []
    for connector in wanted:
        if (app := chosen_app(connector, config, apps)) is None:
            continue
        if (command := server_command(connector, app)) is None:
            log.warning(
                "%s chosen, but its tool server (%s) was not found", connector.name, connector.program
            )
            continue
        specs.append(connector_spec(connector, command))
    return specs


def status(connector: Connector, config: Config, apps: list[App]) -> tuple[bool, str] | None:
    """What ``aivc setup`` says of a connector: (working, text); None when its application is
    not installed."""
    return status_for(connector, config.desktop.apps.get(connector.role, ""), apps)


def status_for(connector: Connector, chosen_id: str, apps: list[App]) -> tuple[bool, str] | None:
    """The same, ``chosen_id`` being the application chosen for its role (the settings window,
    before saving)."""
    from aivoicecontrol.desktop.recommended import ROLES_BY_KEY

    installed = installed_app(connector, apps)
    if installed is None:
        return None
    chosen = next((a for a in apps if a.id == chosen_id), None)
    if chosen is None or not is_connector_app(connector, chosen):
        role = ROLES_BY_KEY[connector.role].label.lower()
        return False, (
            f"{connector.name} est installé : choisissez-le comme {role} pour que l'assistant "
            "utilise ses propres outils (plus sûrs que ses fenêtres)"
        )
    if server_command(connector, chosen) is None:
        return (
            False,
            f"{connector.name} choisi, mais son serveur d'outils ({connector.program}) est introuvable",
        )
    _, write = folders(connector)
    return True, f"{connector.name} piloté par ses outils ; il enregistre dans {_shown(write)}"
