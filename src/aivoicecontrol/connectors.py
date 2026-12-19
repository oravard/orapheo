"""Applications the assistant drives through their own tools (their MCP server): connectors.

Some applications publish little or nothing to the accessibility tree, but come with a tool
server: WordCraft's ``wordcraft-cli mcp`` opens, edits, formats and saves documents far more
surely than keys and clicks in its window. Choosing such an application in the settings for its
role (WordCraft as word processor) is all the user does: its server is looked for where the
application is installed, and given to the agent with the folders it may use. Its tools are
then offered on demand (agent/connectors.py).

WordCraft's server, without a window, reads only inside a read folder and writes only inside a
write folder: the user's Documents, and a folder of its own in them.

In its window (an option, experimental): the Craft applications let agents drive their open
window once « Let AI agents use Craft apps » is on in ArtCraft Launcher. That switch is the
``AI-MCP`` feature flag (``CRAFT_FLAGS``) and a list of the applications agents reach
(``apps.json``, in ``CRAFT_MCP_DIR``), read by the window and by the server alike. The
launcher's own list stays empty for AppImages, and its files are never changed here (another
application's installation, updated every day): the assistant keeps a list of its own and
starts both the application and its server with these two variables. Every path the agent
gives then has to be inside the application's agent folder (its settings; by default
Documents/ArtCraft/Agents/<App>), saving in place too, while a document already open in the
window, wherever it is, can be read and changed: the assistant opens it (a new window, the one
driven), changes it, and the user saves it.
"""

from __future__ import annotations

import json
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
from aivoicecontrol.translations import N_, tr
from aivoicecontrol.userdirs import normalize, user_dirs

if TYPE_CHECKING:
    from aivoicecontrol.agent.tools import ServerSpec
    from aivoicecontrol.config import Config, DesktopConfig
    from aivoicecontrol.desktop.applications import App

log = logging.getLogger(__name__)

EXTRACT_TIMEOUT_S = 60
AGENTS_FLAG = "AI-MCP"  # the Craft applications' feature flag letting agents drive their window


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
    # In its window (``desktop.app_windows``): catalog line and advice, {agent} being its agent
    # folder; ``hands_free``: added for a request said hands-free (the user may be away from
    # the screen); tools hidden besides ``hidden_tools``.
    window_description: str = ""
    window_advice: str = ""
    hands_free: str = ""
    window_hidden_tools: tuple[str, ...] = ()
    # written by its window once agents can reach it, in the user's configuration folder
    connection: str = ""
    # shown in « Applications pilotées »: what it does, its tool server, where to get it
    what: str = ""
    origin: str = ""
    get_it: str = ""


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
    "dans ce dossier), jamais à côté de l'original. Ces outils travaillent sans fenêtre, invisibles "
    "pour l'utilisateur : pour lui montrer un document (« ouvre… »), open_path.",
    ("document", "docx", "odt", "traitement de texte"),
    "traitement de texte WordCraft, dans sa fenêtre : ouvrir un document (.docx, .odt, .rtf, .md, "
    ".txt…), le modifier et le mettre en forme sous les yeux de l'utilisateur ; copies seulement "
    "dans {agent} ; à préférer à read_document et save_corrected_copy pour ces documents",
    "WordCraft travaille dans sa fenêtre. Pour un document : l'ouvrir avec open_path (une nouvelle "
    "fenêtre WordCraft s'ouvre, c'est elle que ses outils pilotent), vérifier avec list_documents que "
    "c'est le bon, puis le lire et le modifier avec les outils de WordCraft (pas read_document ni "
    "save_corrected_copy) : corrections par execute edit.replaceAll (plusieurs à la fois avec batch). "
    "L'enregistrer seulement si la demande (ou une étape de la macro) dit de l'enregistrer : alors "
    "press_keys « ctrl+s » avec window, le titre de sa fenêtre (save_document et file.save "
    "n'écrivent que dans {agent}). Sinon jamais ctrl+s : le document reste modifié à l'écran, "
    "l'utilisateur l'enregistre lui-même (inutile de le lui rappeler). Une copie "
    "seulement si la demande en veut une : save_document avec un chemin complet dans {agent}. Si un "
    "outil de WordCraft répond qu'il n'est pas lancé, ouvrir le document avec open_path. Ne jamais "
    "copier le document dans {agent} pour l'ouvrir (on corrigerait une copie, pas son document) : "
    "s'il ne s'ouvre pas dans WordCraft, le dire à l'utilisateur.",
    "Demande dite en mains libres : l'utilisateur n'est peut-être pas devant l'écran ; une fois le "
    "document modifié, en enregistrer une copie dans {agent} (save_document, chemin complet) et dire "
    "où elle est.",
    ("open_document",),  # only inside its agent folder: documents are opened by open_path
    "wordcraft/agent-connection.json",
    N_(
        "traitement de texte : ouvrir, corriger, mettre en forme et créer des documents (.docx, .odt, "
        ".rtf, .md…)"
    ),
    N_("serveur d'outils livré avec WordCraft (wordcraft-cli, licence Apache-2.0)"),
    "ArtCraft Launcher (AppImage)",
)
CONNECTORS = (WORDCRAFT,)


@dataclass(frozen=True)
class Program:
    """A tool server's program coming with its application, found as a connector's is
    (``server_command``): MailCraft's ``mailcraft-cli``, of a catalog server (mailcraft.py)."""

    key: str  # its folder in the cache
    program: str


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


def _extracted(connector: Connector | Program, appimage: Path, *, stable: bool = False) -> Path | None:
    """The server's program taken out of the application's AppImage (it ships inside), kept in
    the cache and taken out again when the AppImage changes (an update: the same version as
    the application, whose window and files it works with). ``stable``: always at the same path
    (the user's approval of a catalog server holds for its command: not asked again at each
    update of an application updating itself, its tools still checked), the AppImage it came
    from noted beside it."""
    stat = appimage.stat()
    folder = cache_dir() / "connectors" / connector.key
    stamp = f"{stat.st_size}-{int(stat.st_mtime)}"
    target = folder / connector.program if stable else folder / stamp / connector.program
    origin = folder / f"{connector.program}.from"
    if target.is_file() and (not stable or _read(origin) == f"{appimage}\n{stamp}"):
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
        found.chmod(0o755)
        if stable:  # replaced at once (a server still running keeps the former file)
            os.replace(found, target)
            origin.write_text(f"{appimage}\n{stamp}", encoding="utf-8")
        else:
            for old in folder.iterdir():  # the previous version's
                if old.is_dir() and old.name != target.parent.name and not old.name.startswith("tmp"):
                    shutil.rmtree(old, ignore_errors=True)
            target.parent.mkdir(exist_ok=True)
            shutil.move(found, target)
    target.chmod(0o755)
    log.info("%s taken out of %s", connector.program, appimage)
    return target


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def server_command(
    connector: Connector | Program, app: App | None, *, stable: bool = False
) -> list[str] | None:
    """How to start the connector's server: in the PATH (a package), beside the application's
    program, in a Flatpak, or taken out of its AppImage (``stable``: at the same path whatever
    its version, ``_extracted``). None when not found."""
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
        extracted = _extracted(connector, program, stable=stable)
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


def agent_folder(connector: Connector, home: Path | None = None) -> Path:
    """Where the application lets an agent open and save in its window (its default: the
    user may have chosen another in its settings)."""
    home = home or Path.home()
    documents = home / user_dirs(home).get("DOCUMENTS", "Documents")
    return documents / "ArtCraft" / "Agents" / connector.name


def in_window(connector: Connector, desktop: DesktopConfig) -> bool:
    return connector.key in desktop.app_windows and bool(connector.window_advice)


def agents_dir() -> Path:
    """The assistant's own list of the applications agents reach (``CRAFT_MCP_DIR``)."""
    return cache_dir() / "connectors" / "agents"


def window_env(connector: Connector, command: list[str]) -> dict[str, str]:
    """The variables the application and its server are started with to work in its window;
    the list naming it written first."""
    folder = agents_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "apps.json"
    try:
        apps = json.loads(path.read_text(encoding="utf-8")).get("apps", [])
    except (OSError, ValueError, AttributeError):
        apps = []
    entry = {"id": connector.key, "command": command[0]}
    others = [a for a in apps if isinstance(a, dict) and a.get("id") != connector.key]
    wanted = {"version": 1, "apps": sorted([*others, entry], key=lambda a: str(a.get("id")))}
    if apps != wanted["apps"]:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(wanted, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    flags = [f for f in re.split(r"[,\s]+", os.environ.get("CRAFT_FLAGS", "")) if f]
    if AGENTS_FLAG not in flags:
        flags.append(AGENTS_FLAG)
    return {"CRAFT_FLAGS": ",".join(flags), "CRAFT_MCP_DIR": str(folder)}


def window_connector(app: App, desktop: DesktopConfig) -> Connector | None:
    """The connector driving ``app`` in its window: chosen for its role, window mode on."""
    return next(
        (
            c
            for c in CONNECTORS
            if in_window(c, desktop) and desktop.apps.get(c.role) == app.id and is_connector_app(c, app)
        ),
        None,
    )


def launch_env(app: App, desktop: DesktopConfig) -> dict[str, str]:
    """Variables to start ``app`` with: those of its window's agents when a connector drives it
    in its window; else none."""
    if (connector := window_connector(app, desktop)) and (command := server_command(connector, app)):
        return window_env(connector, command)
    return {}


def _user_config() -> Path:
    if os.name == "nt":
        return Path(os.environ.get("APPDATA") or Path.home())
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


NO_WINDOW = (
    "Aucune fenêtre de {name} joignable par ses outils (une fenêtre ouverte autrement que par "
    "l'assistant peut ne pas l'être). Pour travailler sur un document : open_path, qui l'ouvre dans "
    "une nouvelle fenêtre pilotée. Si une fenêtre de {name} montre déjà ce document, le dire dans la "
    "réponse : il est ouvert une seconde fois, l'autre fenêtre est à fermer sans l'enregistrer."
)
UNCHECKED = ("agent_folders",)  # answered without a window


def window_alive(connector: Connector) -> bool | None:
    """A window its tools can reach is open: the last one to announce itself still runs (its
    server otherwise waits 45 s for one, at each call). None when that cannot be known."""
    if not connector.connection:
        return None
    path = _user_config() / connector.connection
    if not path.parent.is_dir():
        return None
    try:
        pid = int(json.loads(path.read_text(encoding="utf-8"))["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        return False
    import psutil

    return psutil.pid_exists(pid)


def window_problem(connector: Connector) -> str:
    """What the model is told at once when no window can be reached; "" otherwise."""
    return NO_WINDOW.format(name=connector.name) if window_alive(connector) is False else ""


def window_ready(connector: Connector, since: float) -> bool | None:
    """Its window, started at ``since`` (time.time()), can be reached by agents: it rewrote its
    connection file. None when that cannot be known (no such file where it is looked for)."""
    if not connector.connection:
        return None
    path = _user_config() / connector.connection
    if not path.parent.is_dir():
        return None
    try:
        return path.stat().st_mtime >= since - 1.0
    except OSError:
        return False


def shown_path(path: Path) -> str:
    try:
        return "~/" + path.relative_to(Path.home()).as_posix()
    except ValueError:
        return str(path)


def connector_spec(
    connector: Connector, command: list[str], home: Path | None = None, *, window: bool = False
) -> ServerSpec:
    from aivoicecontrol.agent.tools import ServerSpec

    if window:
        agent = agent_folder(connector, home)
        return ServerSpec(
            connector.key,
            command[0],
            [*command[1:], "mcp"],
            window_env(connector, command),
            on_demand=True,
            description=connector.window_description.format(agent=shown_path(agent)),
            keywords=[connector.name, *connector.topics],
            hidden_tools=[*connector.hidden_tools, *connector.window_hidden_tools],
            advice=connector.window_advice.format(agent=agent),
            hands_free=connector.hands_free.format(agent=agent),
            check=lambda: window_problem(connector),
            unchecked_tools=list(UNCHECKED),
        )
    read, write = folders(connector, home)
    write.mkdir(parents=True, exist_ok=True)
    args = ["mcp", "--headless", "--automation-read-root", str(read), "--automation-write-root", str(write)]
    return ServerSpec(
        connector.key,
        command[0],
        [*command[1:], *args],
        on_demand=True,
        description=connector.description.format(read=shown_path(read), write=shown_path(write)),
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
        _session(None, config)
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
        specs.append(connector_spec(connector, command, window=in_window(connector, config.desktop)))
    _session(next((s.env for s in specs if s.env and "CRAFT_MCP_DIR" in s.env), None), config)
    return specs


def _session(env: dict[str, str] | None, config: Config) -> None:
    """The windows the user opens reachable too: the variables in the session (session_env.py),
    or taken away when no application is driven in its window; MailCraft's channel with its
    catalog card added (mailcraft.py)."""
    from aivoicecontrol import mailcraft, session_env

    try:
        merged = {**(env or {}), **mailcraft.session_vars(config)}
        session_env.apply(merged or None)
    except Exception:
        log.exception("Session variables not set")


def status(connector: Connector, config: Config, apps: list[App]) -> tuple[bool, str] | None:
    """What ``aivc setup`` says of a connector: (working, text); None when its application is
    not installed."""
    window = in_window(connector, config.desktop)
    return status_for(connector, config.desktop.apps.get(connector.role, ""), apps, window=window)


def status_for(
    connector: Connector, chosen_id: str, apps: list[App], *, window: bool = False
) -> tuple[bool, str] | None:
    """The same, ``chosen_id`` being the application chosen for its role (the settings window,
    before saving), ``window`` whether it is driven in its window."""
    from aivoicecontrol.desktop.recommended import ROLES_BY_KEY

    installed = installed_app(connector, apps)
    if installed is None:
        return None
    chosen = next((a for a in apps if a.id == chosen_id), None)
    if chosen is None or not is_connector_app(connector, chosen):
        role = tr(ROLES_BY_KEY[connector.role].label).lower()
        return False, tr(
            "{name} est installé : choisissez-le comme {role} pour que l'assistant "
            "utilise ses propres outils (plus sûrs que ses fenêtres)"
        ).format(name=connector.name, role=role)
    if server_command(connector, chosen) is None:
        return (
            False,
            tr("{name} choisi, mais son serveur d'outils ({program}) est introuvable").format(
                name=connector.name, program=connector.program
            ),
        )
    if window:
        return True, tr(
            "{name} piloté par ses outils dans sa fenêtre, aussi celles que vous ouvrez "
            "(sous Linux, après une nouvelle session) ; vous enregistrez vous-même, ses copies vont "
            "dans {folder}"
        ).format(name=connector.name, folder=shown_path(agent_folder(connector)))
    _, write = folders(connector)
    return True, tr("{name} piloté par ses outils ; il enregistre dans {folder}").format(
        name=connector.name, folder=shown_path(write)
    )
