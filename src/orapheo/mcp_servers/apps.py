"""Application tools: launch an installed application, open a development project in an editor.

Applications are found through their freedesktop launchers (``.desktop`` files, Flatpak
included), on Windows in the Start menu. Projects are the folders found in the project
directories: ``ORAPHEO_PROJECT_DIRS`` (separated by ``:``, ``;`` on Windows), else the usual ones
(~/workspace, ~/projets, ~/dev…).
"""

from __future__ import annotations

import configparser
import difflib
import mimetypes
import os
import re
import shlex
import shutil
import subprocess
import time
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from orapheo.desktop.applications import App, current_desktops, default_app_id, installed_apps
from orapheo.desktop.recommended import ROLES, ROLES_BY_KEY, Role, chosen_app
from orapheo.mcp_servers._common import OPENS, desktop_settings, launch_env
from orapheo.userdirs import display_path, normalize

if TYPE_CHECKING:
    from orapheo.desktop.wayland import Window

WINDOWS = os.name == "nt"  # launchers are Start menu entries, not .desktop files
server = MCPServer("apps", log_level="WARNING")  # expected tool errors are not logged

DEFAULT_PROJECT_DIRS = [
    "workspace",
    "projets",
    "Projets",
    "projects",
    "Projects",
    "dev",
    "src",
    "code",
    "git",
    "source/repos",  # Visual Studio's, on Windows
]
EDITORS = {"vscode": "code", "vscodium": "codium"}  # tool value -> command
MIN_SCORE = 0.75


def _detached(cmd: list[str], app: App | None = None, env: dict[str, str] | None = None) -> None:
    """Start ``cmd`` apart from the server; ``app``: the application it starts (its own
    environment, launch_env); ``env``: variables added to it."""
    if os.name == "nt":
        from orapheo.platform.windows.apps import detached_flags

        apart = {"creationflags": detached_flags()}
    else:
        apart = {"start_new_session": True}
    subprocess.Popen(
        cmd,
        env={**launch_env(app), **(env or {})},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **apart,
    )


# --- matching ---------------------------------------------------------------------------------


STOPWORDS = {"un", "une", "le", "la", "les", "l", "de", "du", "des", "mon", "ma", "mes", "projet", "appli",
             "application", "logiciel", "the", "app"}  # fmt: skip


def _compact(text: str) -> str:
    """Letters and digits only: "AI voice control" and "AIVoiceControl" compare equal."""
    return re.sub(r"[^a-z0-9]", "", normalize(text))


def _tokens(text: str) -> list[str]:
    """Words, with glued names split: "AIVoiceControl" -> ai, voice, control; "invest_v2" -> invest, v2."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", text)
    return re.findall(r"[a-z0-9]+", normalize(spaced))


def score(query: str, *names: str) -> float:
    """How well ``query`` designates something called ``names`` (1 = exactly)."""
    q = _compact(query)
    q_words = [w for w in _tokens(query) if w not in STOPWORDS] or _tokens(query)
    best = 0.0
    for name in names:
        n = _compact(name)
        if not q or not n:
            continue
        if q == n or _compact(" ".join(q_words)) == n:
            return 1.0
        best = max(best, difflib.SequenceMatcher(None, q, n).ratio())
        n_words = _tokens(name)
        if q_words and all(w in n_words for w in q_words):  # every word of the query is in the name
            best = max(best, 0.92 + 0.08 * len(q_words) / max(len(n_words), 1))
        elif q in n:
            best = max(best, 0.5 + 0.4 * len(q) / len(n))
        written = name.split()  # « powershell » for « Windows PowerShell » (glued words)
        for i in range(len(written)):
            for j in range(i + 1, len(written) + 1):
                if _compact(" ".join(written[i:j])) == q:
                    best = max(best, 0.92 + 0.08 * (j - i) / len(written))
    return min(best, 1.0)


# --- applications ---------------------------------------------------------------------------


TERMINAL_WORDS = {"terminal", "console", "invite de commandes", "shell"}


def _generic_key(query: str) -> str:
    words = [w for w in re.findall(r"[a-z0-9-]+", normalize(query)) if w not in STOPWORDS]
    return " ".join(words)


def generic_role(query: str) -> Role | None:
    key = _generic_key(query)
    return next((r for r in ROLES if key in {_generic_key(w) for w in r.words}), None)


def generic_app(query: str, apps: list[App], choices: dict[str, str] | None = None) -> App | None:
    """The application a generic request means: the one chosen for this kind (browser, word
    processor…), by default the recommended one when installed, else the system default; or
    this desktop's terminal."""
    if role := generic_role(query):
        installed = {a.id for a in apps}
        app_id = chosen_app(role, choices or {}, installed, lambda: default_app_id(role.mime))
        return next((a for a in apps if a.id == app_id), None)
    if _generic_key(query) in TERMINAL_WORDS:
        return _desktop_own([a for a in apps if "TerminalEmulator" in a.categories])
    return None


def _usual_ids(apps: list[App], choices: dict[str, str]) -> set[str]:
    """The applications chosen for a usage (word processor, browser…): among names that match
    equally, the one the user works with."""
    installed = {a.id for a in apps}
    return {chosen_app(r, choices, installed, lambda r=r: default_app_id(r.mime)) for r in ROLES} - {None}


def _desktop_own(candidates: list[App]) -> App | None:
    """The only candidate belonging to the current desktop (its id names it), if exactly one does."""
    desktops = current_desktops()
    own = [a for a in candidates if any(d in normalize(a.id) for d in desktops)]
    return own[0] if len(own) == 1 else None


def find_app(query: str, apps: list[App]) -> list[tuple[float, App]]:
    """Best matches first. The name counts more than the generic name and keywords."""
    ranked = []
    for app in apps:
        stem = app.id.removesuffix(".desktop").split(".")[-1]
        s = max(score(query, app.name, stem), 0.9 * score(query, app.generic, *app.keywords))
        ranked.append((s, app))
    ranked.sort(key=lambda sa: (-sa[0], sa[1].name))
    return [(s, a) for s, a in ranked if s >= MIN_SCORE]


def choose_app(name: str, apps: list[App], choices: dict[str, str]) -> tuple[App | None, list[str], float]:
    """The application ``name`` designates, the names of others matching as well (then the
    choice is the user's), and how well it matched (1 for a usage: « navigateur »)."""
    app = generic_app(name, apps, choices)
    if app is not None:
        return app, [], 1.0
    matches = find_app(name, apps)
    if not matches:
        return None, [], 0.0
    best_score, app = matches[0]
    tied = [a for s, a in matches[:6] if s >= best_score - 0.02]
    # its variants step aside: « Windows PowerShell ISE », « Windows PowerShell (x86) »
    tied = [a for a in tied if a is app or not normalize(a.name).startswith(normalize(app.name) + " ")]
    if len(tied) > 1 and (own := _desktop_own(tied)):  # e.g. COSMIC's settings among several
        app, tied = own, [own]
    if len(tied) > 1 and len(usual := [a for a in tied if a.id in _usual_ids(apps, choices)]) == 1:
        app, tied = usual[0], usual  # « Writer »: LibreOffice Writer, not Fedora Media Writer
    return app, [a.name for a in tied if a.id != app.id], best_score


@server.tool(annotations=OPENS)
def launch_app(name: Annotated[str, Field(description="Nom de l'application, ex. Firefox, terminal")]) -> str:
    """Lancer une application installée. Une demande générique (navigateur, traitement de texte, \
tableur, présentation, messagerie, éditeur de texte, gestionnaire de fichiers, terminal) lance \
l'application choisie pour cet usage. Le résultat indique la fenêtre ouverte."""
    if (role := generic_role(name)) is not None and role.key == "mail" and (url := gmail_url()):
        if not open_chosen(url):
            from orapheo.mcp_servers._common import open_with_desktop

            open_with_desktop(url)
        return "Ouvert : Gmail dans le navigateur (la messagerie choisie dans les réglages)."
    apps = installed_apps()
    app, close, _ = choose_app(name, apps, desktop_settings().apps)
    if app is None:
        raise ToolError(f"aucune application ne correspond à « {name} »")
    if close:
        raise ToolError(_several(name, app, close))
    before, since = _window_ids(), time.time()
    start_app(app)
    return f"Lancé : {app.name}.{_observe_launch(app, before)}{wait_for_agents(app, since)}"


def start_app(app: App) -> None:
    """Start an application, as from the desktop's menu."""
    if os.name == "nt":
        from orapheo.platform.windows.apps import launch_command

        _detached(launch_command(app), app)
    elif shutil.which("gio"):
        _detached(["gio", "launch", str(app.path)], app)
    elif shutil.which("gtk-launch"):
        _detached(["gtk-launch", app.id], app)
    else:
        raise ToolError("ni gio ni gtk-launch disponible pour lancer l'application")


def gmail_url() -> str | None:
    """Gmail's address in the browser when the settings choose it for the mail (its account
    named: DesktopConfig.gmail); None otherwise."""
    account = desktop_settings().gmail.strip().lower()
    if not account:
        return None
    from orapheo.gmailweb import GMAIL

    return GMAIL.format(account=account)


def _several(name: str, app: App, close: list[str]) -> str:
    names = ", ".join([app.name, *close])
    return (
        f"plusieurs applications correspondent à « {name} » : {names}. Choisir d'après la demande "
        "et les échanges récents (un fichier .doc dont on vient de parler → Writer, en proposant "
        "de l'ouvrir) ; sinon demander laquelle à l'utilisateur."
    )


# --- a file opened with the application the request names (PLAN 3.30) ------------------------

FILE_CODES = ("%f", "%F", "%u", "%U")
MAX_CANDIDATES = 8
EXACT = 0.95  # how well a name matches to be taken as meant even when the application takes no file
GIMP_BUSY = (
    "GIMP ne recevrait pas ce fichier maintenant (son greffon d'outils retient ce qu'on lui envoie "
    "de l'extérieur) : l'ouvrir avec l'outil open_image de GIMP, chemin complet."
)


def takes_files(app: App) -> bool:
    """Its launcher hands it a file (%f, %u…); True when that cannot be known (Windows, a
    launcher not read)."""
    if WINDOWS:
        return True
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read(app.path, encoding="utf-8")
        args = shlex.split(parser["Desktop Entry"]["Exec"])
    except (configparser.Error, KeyError, ValueError, OSError):
        return True
    return any(code in args for code in FILE_CODES)


def file_type(target: str) -> str:
    """The MIME type the desktop gives ``target`` (its content looked at too), "" when unknown."""
    if not WINDOWS and shutil.which("xdg-mime"):
        try:
            out = subprocess.run(
                ["xdg-mime", "query", "filetype", target], capture_output=True, text=True, timeout=5
            )
            if out.returncode == 0 and (mime := out.stdout.strip()):
                return mime
        except (OSError, subprocess.SubprocessError):
            pass
    return mimetypes.guess_type(target)[0] or ""


def is_text(target: str) -> bool:
    """A file any text editor can show: its start is UTF-8 without a NUL byte (a .sbl, a .py)."""
    try:
        with open(target, "rb") as f:
            head = f.read(4096)
    except OSError:
        return False
    if b"\0" in head:
        return False
    try:
        head.decode("utf-8")
    except UnicodeDecodeError as exc:
        return exc.start >= len(head) - 3  # a character cut by the 4 096 bytes
    return True


def open_candidates(target: str, apps: list[App]) -> list[str]:
    """Names of the applications that can open ``target``: those declaring its type, then, for
    a text file, the text editor chosen (no editor declares a .sbl, all of them show it)."""
    found: list[App] = []
    mime = file_type(target) if os.path.isfile(target) else "inode/directory"
    if mime:
        found = sorted((a for a in apps if mime in a.mimes), key=lambda a: a.name)
    if os.path.isfile(target) and is_text(target):
        editor = app_for(ROLES_BY_KEY["text_editor"])
        if editor is not None and editor not in found:
            found.append(editor)
    return [a.name for a in found[:MAX_CANDIDATES]]


def open_with(name: str, target: str) -> App:
    """Open ``target`` with the application ``name`` designates (« Gedit », « éditeur de
    texte »), whatever is chosen for its type; the application, or ToolError saying why not."""
    apps = installed_apps()
    app, close, matched = choose_app(name, apps, desktop_settings().apps)
    if app is not None and matched < EXACT and not takes_files(app):
        app = None  # « gedit » not installed, « Regedit » close by its name: not the one meant
    if app is None:
        candidates = open_candidates(target, apps)
        hint = (
            f" Applications qui peuvent l'ouvrir : {', '.join(candidates)} ; proposer à l'utilisateur "
            "celle qui convient, sans l'ouvrir avec une autre de soi-même."
            if candidates
            else ""
        )
        raise ToolError(f"aucune application ne correspond à « {name} ».{hint}")
    if close:
        raise ToolError(_several(name, app, close))
    if not takes_files(app):
        raise ToolError(
            f"{app.name} ne s'ouvre pas sur un fichier : le dire à l'utilisateur, sans la lancer."
        )
    if _is_gimp(app):
        from orapheo import gimp

        if gimp.listening():
            raise ToolError(GIMP_BUSY)
    if not WINDOWS and shutil.which("gio"):
        _detached(["gio", "launch", str(app.path), target], app)  # files reach Flatpak apps too
    else:
        launch_args(app, [target])
    return app


def _is_gimp(app: App) -> bool:
    from orapheo.catalog import GIMP, is_app

    return is_app(GIMP, app)


def launch_with(app: App, uri: str) -> None:
    """Start an application on a URI (``mailto:…``), from its launcher's command.

    Not through ``gio launch``: it turns the URI into a file, ``mailto:a@b.fr`` becoming
    ``mailto:///a@b.fr`` (the mail application then shows « ///a@b.fr » as recipient).
    """
    launch_args(app, [uri])


def launch_args(app: App, given: list[str], env: dict[str, str] | None = None) -> None:
    """Start an application from its launcher's command, ``given`` in place of its file or URI
    (``%u``): « thunderbird -compose … ». On Windows: its program, else (a URI alone) the
    application Windows opens it with. ``env``: variables it is started with besides its own
    (MailCraft's channel, mailcraft.py)."""
    if WINDOWS:
        return _launch_args_windows(app, given, env)
    _detached(exec_command(app, given), app, env)


def exec_command(app: App, given: list[str]) -> list[str]:
    """The command of an application's launcher (Linux), ``given`` in place of its file or URI:
    run by ``launch_args``, or waited for (Blender's extension installed by its own command)."""
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read(app.path, encoding="utf-8")
        command = parser["Desktop Entry"]["Exec"]
        args = shlex.split(command)
    except (configparser.Error, KeyError, ValueError, OSError) as exc:
        raise ToolError(f"lanceur de {app.name} illisible : {exc}") from exc
    result, placed = [], False
    for arg in args:
        if arg in ("%u", "%U", "%f", "%F"):
            if not placed:
                result += given
                placed = True
        elif arg in ("@@u", "@@", "@@U"):  # Flatpak file forwarding: not for a URI
            continue
        elif re.fullmatch(r"%[a-zA-Z]", arg):
            continue  # %i, %c, %k…
        else:
            result.append(arg.replace("%%", "%"))
    if not placed:
        result += given
    return result


def _launch_args_windows(app: App, given: list[str], env: dict[str, str] | None = None) -> None:
    from orapheo.platform.windows.apps import launch_command, program_of

    program = program_of(app)
    if program is not None:
        _detached([str(program), *given], app, env)
    elif not given:  # its Start menu entry (its variables then from the session, session_env.py)
        _detached(launch_command(app), app, env)
    elif len(given) == 1 and re.match(r"^[a-z][a-z0-9+.-]*:", given[0]):
        os.startfile(given[0])  # type: ignore[attr-defined]  # « mailto:… »: Windows' own choice
    else:
        raise ToolError(f"programme de {app.name} introuvable : lancement avec des arguments impossible")


def app_for(role: Role, *, system: bool = True) -> App | None:
    """The application opening this role's content: the one chosen in the settings, by default
    the recommended one when installed, else (``system``) the system default."""
    apps = installed_apps()
    default = (lambda: default_app_id(role.mime)) if system else (lambda: None)
    app_id = chosen_app(role, desktop_settings().apps, {a.id for a in apps}, default)
    return next((a for a in apps if a.id == app_id), None)


def role_for(target: str) -> Role | None:
    """The kind of application opening ``target``: a folder → file manager, a web address →
    browser, a document → its kind (word processor…); None for any other content."""
    if re.match(r"https?://", target):
        mime = "x-scheme-handler/https"
    elif os.path.isdir(target):
        mime = "inode/directory"
    else:
        suffix = Path(target).suffix.lower()
        if role := next((r for r in ROLES if suffix and suffix in r.extensions), None):
            return role  # « .docx »: the word processor's, whatever MIME type the system gives it
        mime = mimetypes.guess_type(target)[0] or ""
    return next((r for r in ROLES if r.mime == mime), None)


def open_chosen(target: str) -> bool:
    """Open ``target`` with the application chosen in the settings for its kind: Nautilus for a
    folder even when COSMIC Files is the system default. False when the choice is the system
    default, or nothing is chosen for this content: the caller then uses ``xdg-open``."""
    if (role := role_for(target)) is None or (app := app_for(role, system=False)) is None:
        return False
    if "://" not in target and shutil.which("gio"):
        _detached(["gio", "launch", str(app.path), target], app)  # files reach Flatpak apps too
    else:
        launch_with(app, target)
    return True


AGENTS_WAIT_S = 15.0


def chosen_for(target: str) -> App | None:
    """The application chosen in the settings to open ``target``, if any."""
    role = role_for(target)
    return app_for(role, system=False) if role is not None else None


def wait_for_agents(app: App | None, since: float) -> str:
    """An application driven through its tools in its window, just started: back once its
    window can be reached by them (it takes a few seconds; the model otherwise concluded it
    was not running); what to tell the model, "" for any other application."""
    from orapheo import connectors

    if app is None or (connector := connectors.window_connector(app, desktop_settings())) is None:
        return ""
    deadline = time.monotonic() + AGENTS_WAIT_S
    while (ready := connectors.window_ready(connector, since)) is False and time.monotonic() < deadline:
        time.sleep(0.25)
    if ready is False:
        return (
            f" Les outils de {connector.name} ne joignent pas encore sa fenêtre : réessayer dans un moment."
        )
    return f" Sa fenêtre est pilotée par les outils de {connector.name}."


def open_in_window(target: str) -> bool:
    """Windows: a document for the application chosen for it when it is driven in its window
    (connectors.py), started with what lets its agents in; else False (Windows opens it)."""
    if (role := role_for(target)) is None or (app := app_for(role, system=False)) is None:
        return False
    from orapheo.connectors import launch_env as connector_env

    if not connector_env(app, desktop_settings()):
        return False
    launch_args(app, [target])
    return True


WINDOW_WAIT_S = 8.0
RECOVERY_TITLES = ("récupération de document", "recuperation de document", "document recovery")
RECOVERY = (
    " ATTENTION : LibreOffice propose de récupérer des documents non enregistrés (il a été fermé sans "
    "enregistrer). Ne jamais choisir seul (récupérer ou abandonner) : demander d'abord à l'utilisateur."
)


def recovery_notice(title: str) -> str:
    """LibreOffice starting with its « document recovery » window: the user's unsaved work,
    never thrown away without asking (a model once clicked « Tout abandonner » by itself)."""
    return RECOVERY if any(t in title.lower() for t in RECOVERY_TITLES) else ""


def _place(window: Window) -> str:
    if window.active:
        return " au premier plan"
    return "" if window.by_app else " en arrière-plan"  # its application may just not tell


def observe_opening(before: set[str] | None, name: str = "", wait_s: float = WINDOW_WAIT_S) -> str:
    """The window that opened for a file (or the one showing it, raised), told to the model."""
    from orapheo.desktop.wayland import WindowsUnavailable, list_windows

    if before is None:
        return ""
    key = normalize(name)
    start = time.monotonic()
    while time.monotonic() - start < wait_s:
        time.sleep(0.25)
        try:
            windows = list_windows()
        except (WindowsUnavailable, OSError):
            return ""
        new = [w for w in windows if w.id not in before]
        shown = [w for w in new if key and key in normalize(w.title)]
        window = next(iter(shown), None) or next((w for w in new if w.active), None)
        if window is None and new and time.monotonic() - start > 2:
            window = new[0]  # another title (a dialog, a window still being named)
        if window is not None:
            return f" Fenêtre « {window.title} » ouverte{_place(window)}.{recovery_notice(window.title)}"
        raised = [w for w in windows if w.active and key and key in normalize(w.title)]
        if raised and time.monotonic() - start > 1:  # already open: brought to the front
            return f" Déjà ouvert, au premier plan : « {raised[0].title} »."
    return ""


def _window_ids() -> set[str] | None:
    """Windows open now; None when the compositor does not tell (another desktop)."""
    from orapheo.desktop.wayland import WindowsUnavailable, list_windows

    try:
        return {w.id for w in list_windows()}
    except (WindowsUnavailable, OSError):
        return None


def _observe_launch(app: App, before: set[str] | None, wait_s: float = WINDOW_WAIT_S) -> str:
    """What happened on screen: the window that opened (the model knows the launch worked)."""
    from orapheo.desktop.wayland import WindowsUnavailable, list_windows

    if before is None:
        return ""
    stem = normalize(app.id.removesuffix(".desktop")) + " " + normalize(app.name)  # Windows: « Firefox »
    windows: list[Window] = []
    start = time.monotonic()
    while time.monotonic() - start < wait_s:
        time.sleep(0.25)
        try:
            windows = list_windows()
        except (WindowsUnavailable, OSError):
            return ""
        new = [w for w in windows if w.id not in before]
        if new:
            window = next((w for w in new if w.active), new[0])
            return f" Fenêtre « {window.title} » ouverte{_place(window)}.{recovery_notice(window.title)}"
        mine = [w for w in windows if w.active and w.app_id and normalize(w.app_id) in stem]
        if mine and time.monotonic() - start > 2:  # single-instance program: its window raised
            return f" Fenêtre déjà ouverte, au premier plan : « {mine[0].title} »."
    if any(w.by_app for w in windows):  # its application may just not tell
        return ""
    return f" Aucune fenêtre apparue en {wait_s:.0f} s : le programme démarre peut-être encore."


# --- projects ---------------------------------------------------------------------------------


def project_dirs(home: Path | None = None) -> list[Path]:
    home = home or Path.home()
    configured = os.environ.get("ORAPHEO_PROJECT_DIRS")
    names = configured.split(os.pathsep) if configured else DEFAULT_PROJECT_DIRS
    dirs = []
    for name in names:
        path = (home / Path(name).expanduser()) if name else None
        if path and path.is_dir() and path.resolve() not in [d.resolve() for d in dirs]:
            dirs.append(path)
    return dirs


def list_projects(roots: list[Path]) -> list[Path]:
    projects = []
    for root in roots:
        try:
            projects += sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith((".", "__")))
        except OSError:
            continue
    return projects


def default_editor() -> str:
    configured = os.environ.get("ORAPHEO_EDITOR")
    if configured:
        return configured
    return next((key for key, cmd in EDITORS.items() if shutil.which(cmd)), "vscode")


@server.tool(annotations=OPENS)
def open_project(
    project: Annotated[str, Field(description="Nom du projet (dossier de code), même approximatif")],
    editor: Annotated[
        Literal["vscode", "vscodium"] | None, Field(description="Éditeur ; si absent, celui par défaut")
    ] = None,
) -> str:
    """Ouvrir un projet de développement dans un éditeur de code. Le nom peut être approximatif \
(transcription vocale) : le projet le plus proche est choisi, sinon la liste des projets est renvoyée."""
    projects = list_projects(project_dirs())
    if not projects:
        raise ToolError("aucun dossier de projets trouvé (définir ORAPHEO_PROJECT_DIRS)")
    ranked = sorted(((score(project, p.name), p) for p in projects), key=lambda sp: -sp[0])
    best_score, path = ranked[0]
    if best_score < MIN_SCORE:
        names = ", ".join(p.name for p in projects[:40])
        raise ToolError(f"aucun projet ne correspond à « {project} ». Projets disponibles : {names}")
    key = editor or default_editor()
    command = EDITORS.get(key, key)
    found = shutil.which(command)  # Windows: « …\\bin\\code.cmd »
    if not found:
        raise ToolError(f"éditeur introuvable : {command}")
    _detached([found, str(path)])
    return f"Projet {path.name} ({display_path(path)}) ouvert dans {key}."


if __name__ == "__main__":
    server.run()
