"""Application tools: launch an installed application, open a development project in an editor.

Applications are found through their freedesktop launchers (``.desktop`` files, Flatpak
included). Projects are the folders found in the project directories: ``AIVC_PROJECT_DIRS``
(separated by ``:``), else the usual ones (~/workspace, ~/projets, ~/dev…).
"""

from __future__ import annotations

import configparser
import difflib
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from aivoicecontrol.mcp_servers._common import OPENS
from aivoicecontrol.userdirs import display_path, normalize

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
]
EDITORS = {"vscode": "code", "vscodium": "codium"}  # tool value -> command
MIN_SCORE = 0.75


def _detached(cmd: list[str]) -> None:
    subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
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
    return min(best, 1.0)


# --- applications ---------------------------------------------------------------------------


@dataclass
class App:
    id: str
    path: Path
    name: str
    generic: str = ""
    keywords: list[str] = field(default_factory=list)
    categories: list[str] = field(default_factory=list)


def _application_dirs() -> list[Path]:
    data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    data_dirs = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    return [data_home / "applications", *(Path(d) / "applications" for d in data_dirs.split(":") if d)]


def _localized(entry: configparser.SectionProxy, key: str) -> str:
    return entry.get(f"{key}[fr_FR]") or entry.get(f"{key}[fr]") or entry.get(key) or ""


def current_desktops() -> set[str]:
    return {d.lower() for d in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":") if d}


def _shown_here(entry: configparser.SectionProxy, desktops: set[str]) -> bool:
    only = {d.lower() for d in entry.get("OnlyShowIn", "").split(";") if d}
    never = {d.lower() for d in entry.get("NotShowIn", "").split(";") if d}
    return (not only or bool(only & desktops)) and not (never & desktops)


def installed_apps(dirs: list[Path] | None = None) -> list[App]:
    """Applications visible on this desktop; a launcher in an earlier directory hides one with the same id."""
    desktops = current_desktops()
    apps: dict[str, App] = {}
    for base in dirs or _application_dirs():
        for path in sorted(base.rglob("*.desktop")) if base.is_dir() else []:
            app_id = str(path.relative_to(base)).replace("/", "-")
            if app_id in apps:
                continue
            parser = configparser.ConfigParser(interpolation=None, strict=False)
            try:
                parser.read(path, encoding="utf-8")
                entry = parser["Desktop Entry"]
            except (configparser.Error, KeyError, UnicodeDecodeError, OSError):
                continue
            hidden = any(entry.get(k, "").lower() == "true" for k in ("NoDisplay", "Hidden"))
            hidden = hidden or not _shown_here(entry, desktops)
            if hidden or entry.get("Type") != "Application" or not entry.get("Name"):
                apps.setdefault(app_id, App(app_id, path, ""))  # still hides lower ones
                continue
            keywords = [k for k in _localized(entry, "Keywords").split(";") if k]
            categories = [c for c in entry.get("Categories", "").split(";") if c]
            name, generic = _localized(entry, "Name"), _localized(entry, "GenericName")
            apps[app_id] = App(app_id, path, name, generic, keywords, categories)
    return [a for a in apps.values() if a.name]


# Generic requests: the system's default application for this kind of content.
GENERIC_DEFAULTS = {
    "x-scheme-handler/https": {"navigateur", "navigateur web", "navigateur internet", "internet", "browser",
                               "web browser", "le web"},
    "inode/directory": {"gestionnaire de fichiers", "explorateur de fichiers", "explorateur", "fichiers",
                        "file manager", "files"},
    "x-scheme-handler/mailto": {"messagerie", "mail", "mails", "courriel", "email", "e-mail", "client mail"},
    "text/plain": {"editeur de texte", "editeur de textes", "text editor", "bloc-notes", "bloc notes"},
}  # fmt: skip
TERMINAL_WORDS = {"terminal", "console", "invite de commandes", "shell"}


def _generic_key(query: str) -> str:
    words = [w for w in re.findall(r"[a-z0-9-]+", normalize(query)) if w not in STOPWORDS]
    return " ".join(words)


def default_app_id(mime: str) -> str | None:
    try:
        out = subprocess.run(
            ["xdg-mime", "query", "default", mime], capture_output=True, text=True, timeout=5
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None


def generic_app(query: str, apps: list[App]) -> App | None:
    """The application a generic request means: default browser, file manager… or this desktop's terminal."""
    key = _generic_key(query)
    for mime, words in GENERIC_DEFAULTS.items():
        if key in {_generic_key(w) for w in words}:
            app_id = default_app_id(mime)
            return next((a for a in apps if a.id == app_id), None)
    if key in TERMINAL_WORDS:
        return _desktop_own([a for a in apps if "TerminalEmulator" in a.categories])
    return None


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


@server.tool(annotations=OPENS)
def launch_app(name: Annotated[str, Field(description="Nom de l'application, ex. Firefox, terminal")]) -> str:
    """Lancer une application installée. Une demande générique (navigateur, terminal, gestionnaire de \
fichiers, messagerie, éditeur de texte) lance l'application par défaut."""
    apps = installed_apps()
    app = generic_app(name, apps)
    close: list[str] = []
    if app is None:
        matches = find_app(name, apps)
        if not matches:
            raise ToolError(f"aucune application ne correspond à « {name} »")
        best_score, app = matches[0]
        tied = [a for s, a in matches[:6] if s >= best_score - 0.02]
        if len(tied) > 1 and (own := _desktop_own(tied)):  # e.g. COSMIC's settings among several
            app, tied = own, [own]
        close = [a.name for a in tied if a.id != app.id]
    if close:
        names = ", ".join([app.name, *close])
        raise ToolError(
            f"plusieurs applications correspondent à « {name} » : {names}. Choisir d'après la demande "
            "et les échanges récents (un fichier .doc dont on vient de parler → Writer, en proposant "
            "de l'ouvrir) ; sinon demander laquelle à l'utilisateur."
        )
    if shutil.which("gio"):
        _detached(["gio", "launch", str(app.path)])
    elif shutil.which("gtk-launch"):
        _detached(["gtk-launch", app.id])
    else:
        raise ToolError("ni gio ni gtk-launch disponible pour lancer l'application")
    return f"Lancé : {app.name}"


# --- projects ---------------------------------------------------------------------------------


def project_dirs(home: Path | None = None) -> list[Path]:
    home = home or Path.home()
    configured = os.environ.get("AIVC_PROJECT_DIRS")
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
    configured = os.environ.get("AIVC_EDITOR")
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
        raise ToolError("aucun dossier de projets trouvé (définir AIVC_PROJECT_DIRS)")
    ranked = sorted(((score(project, p.name), p) for p in projects), key=lambda sp: -sp[0])
    best_score, path = ranked[0]
    if best_score < MIN_SCORE:
        names = ", ".join(p.name for p in projects[:40])
        raise ToolError(f"aucun projet ne correspond à « {project} ». Projets disponibles : {names}")
    key = editor or default_editor()
    command = EDITORS.get(key, key)
    if not shutil.which(command):
        raise ToolError(f"éditeur introuvable : {command}")
    _detached([command, str(path)])
    return f"Projet {path.name} ({display_path(path)}) ouvert dans {key}."


if __name__ == "__main__":
    server.run()
