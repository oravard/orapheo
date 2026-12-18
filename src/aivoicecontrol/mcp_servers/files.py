"""File tools: search, open, create a folder, copy, move or rename, move to the trash, write a
text file.

Hidden folders (``.cache``, ``.local``…) and bulky build folders are not searched. Paths are
shown with ``~`` for the home folder. Whatever the model asks, modifications stay inside the
home folder, never touch hidden files or folders, never overwrite, and deletion goes to the
trash.
"""

from __future__ import annotations

import contextlib
import difflib
import fnmatch
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from aivoicecontrol.desktop import keys as keyboard
from aivoicecontrol.desktop import wayland
from aivoicecontrol.desktop.recommended import ROLES_BY_KEY
from aivoicecontrol.mcp_servers import apps
from aivoicecontrol.mcp_servers._common import (
    CREATES,
    DESTRUCTIVE,
    OPENS,
    READ_ONLY,
    human_size,
    open_with_desktop,
)
from aivoicecontrol.userdirs import display_path, is_hidden, normalize, resolve_user_path, user_dirs

server = MCPServer("files", log_level="WARNING")  # expected tool errors are not logged

KINDS = {
    "document": {".pdf", ".odt", ".ods", ".odp", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
                 ".txt", ".md", ".rtf", ".csv", ".epub", ".tex"},
    "image": {".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".bmp", ".tif", ".tiff", ".heic", ".xcf",
              ".raw", ".cr2", ".nef"},
    "video": {".mp4", ".mkv", ".avi", ".mov", ".webm", ".wmv", ".flv", ".m4v", ".mpg", ".mpeg"},
    "audio": {".mp3", ".flac", ".ogg", ".opus", ".wav", ".m4a", ".aac", ".wma"},
    "archive": {".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".zst", ".iso"},
    "code": {".py", ".js", ".ts", ".java", ".c", ".h", ".cpp", ".rs", ".go", ".sh", ".rb", ".php",
             ".html", ".css", ".json", ".toml", ".yaml", ".yml", ".sql", ".ipynb"},
}  # fmt: skip
SKIP_DIRS = {"node_modules", "__pycache__", "site-packages", "venv", "target", "build", "dist"}
# Files whose content can be searched (as text)
TEXT_SUFFIXES = KINDS["code"] | {".txt", ".md", ".csv", ".tex", ".rtf", ".xml", ".log", ".ini", ".cfg"}
MAX_TEXT_BYTES = 2_000_000
SEARCH_BUDGET_S = 5.0  # a voice command must not wait longer
NEAR_RATIO = 0.75  # a name the transcription may have deformed: « court » for « cours »
MAX_NEAR = 5
NEAR_MARGIN = 0.1  # near names kept: almost as close as the closest
MAX_COPY_BYTES = 2_000_000_000  # beyond, the file manager shows the progress (tool delay: 60 s)


@dataclass
class Found:
    path: Path
    size: int
    mtime: float
    folder: bool = False


def _parse_date(text: str | None, field: str) -> float | None:
    if not text:
        return None
    try:
        return datetime.combine(date.fromisoformat(text.strip()[:10]), datetime.min.time()).timestamp()
    except ValueError as exc:
        raise ToolError(f"{field} : date AAAA-MM-JJ attendue, reçu {text!r}") from exc


def _sound(text: str) -> str:
    """French words without their silent ending: « court », « cours », « courts » → « cour »."""
    words = [re.sub(r"[stxzdp]?e?s?$", "", w) for w in text.split()]
    return " ".join(w if len(w) >= 3 else o for w, o in zip(words, text.split(), strict=True))


def _ratio(a: str, b: str) -> float:
    return max(
        difflib.SequenceMatcher(None, a, b).ratio(),
        difflib.SequenceMatcher(None, _sound(a), _sound(b)).ratio(),
    )


def nearness(wanted: str, name: str) -> float:
    """How close ``name`` is to a name heard by the transcription (1 = same): the whole name
    without its extension, or a little less, one of its words when a single word was heard."""
    wanted, name = normalize(wanted.strip()), normalize(name)
    stem = os.path.splitext(name)[0] or name
    best = max(_ratio(wanted, stem), _ratio(wanted, name))
    if len(wanted.split()) == 1:
        best = max([best] + [0.95 * _ratio(wanted, w) for w in re.findall(r"[a-z0-9]+", stem)])
    return best


def _name_matcher(pattern: str | None, near: bool = False):
    if not pattern:
        return lambda name: True
    wanted = normalize(pattern.strip())
    if near:
        return lambda name: nearness(wanted, name) >= NEAR_RATIO
    if any(c in wanted for c in "*?["):
        return lambda name: fnmatch.fnmatchcase(normalize(name), wanted)
    return lambda name: wanted in normalize(name)


def _contains(path: Path, text: str) -> bool:
    if path.suffix.lower() not in TEXT_SUFFIXES:
        return False
    try:
        if path.stat().st_size > MAX_TEXT_BYTES:
            return False
        content = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    return normalize(text) in normalize(content)


def search(
    folder: Path,
    *,
    name: str | None = None,
    kind: str = "any",
    after: float | None = None,
    before: float | None = None,
    min_size: int = 0,
    contains_text: str | None = None,
    budget_s: float = SEARCH_BUDGET_S,
    near: bool = False,
) -> tuple[list[Found], bool]:
    """Matching files under ``folder``, and whether the search was cut short by the time budget.

    Folders match by name too (``kind`` "folder", or "any" with a name and no file criterion);
    skipped folders (``node_modules``, ``target``…) can be found, just not searched inside.
    ``near``: names close to ``name`` instead of containing it."""
    match_name = _name_matcher(name, near)
    suffixes = KINDS.get(kind)
    folders = kind == "folder" or (
        kind == "any" and bool(name) and not (after or before or min_size or contains_text)
    )
    deadline = time.monotonic() + budget_s
    found: list[Found] = []
    stack = [folder]
    while stack:
        if time.monotonic() > deadline:
            return found, True
        try:
            entries = os.scandir(stack.pop())
        except OSError:
            continue
        with entries:
            for entry in entries:
                if is_hidden(entry):
                    continue
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if entry.is_junction():  # Windows: a link to another folder (« Mes documents »)
                            continue
                        if entry.name not in SKIP_DIRS:
                            stack.append(Path(entry.path))
                        if folders and match_name(entry.name):
                            st = entry.stat(follow_symlinks=False)
                            found.append(Found(Path(entry.path), 0, st.st_mtime, folder=True))
                        continue
                    if kind == "folder":
                        continue
                    if not entry.is_file(follow_symlinks=False) or not match_name(entry.name):
                        continue
                    if suffixes is not None and os.path.splitext(entry.name)[1].lower() not in suffixes:
                        continue
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if (
                    st.st_size < min_size
                    or (after and st.st_mtime < after)
                    or (before and st.st_mtime >= before)
                ):
                    continue
                path = Path(entry.path)
                if contains_text and not _contains(path, contains_text):
                    continue
                found.append(Found(path, st.st_size, st.st_mtime))
    return found, False


def search_roots(folder: str | None) -> tuple[list[Path], str]:
    """Where a search goes, and how it is said. Without a folder: the usual folders (Documents,
    Téléchargements…), never the whole home folder: the names found go to the model (online),
    and the rest of the home folder holds the user's private files (pupils' work, projects…).
    The whole home folder only when asked by name (``~``), after the user asked for it."""
    if folder is not None and folder.strip():
        root = resolve_user_path(folder)
        if not root.is_dir():
            raise ToolError(f"dossier introuvable : {display_path(root)}")
        return [root], display_path(root)
    home = Path.home()
    usual = [home / name for name in user_dirs(home).values()]
    usual = [p for p in usual if p.is_dir() and not any(p.is_relative_to(q) for q in usual if q != p)]
    if not usual:
        return [home], display_path(home)
    return usual, f"les dossiers usuels ({', '.join(display_path(p) for p in usual)})"


def search_all(roots: list[Path], budget_s: float = SEARCH_BUDGET_S, **criteria) -> tuple[list[Found], bool]:
    """``search`` in each folder, sharing the time budget."""
    deadline = time.monotonic() + budget_s
    found: list[Found] = []
    truncated = False
    for root in roots:
        more, cut = search(root, budget_s=deadline - time.monotonic(), **criteria)
        found += more
        truncated |= cut
    return found, truncated


@server.tool(annotations=READ_ONLY)
def search_files(
    name: Annotated[str | None, Field(description="Nom ou partie du nom ; motif accepté, ex. *.pdf")] = None,
    kind: Annotated[
        Literal["document", "image", "video", "audio", "archive", "code", "folder", "any"],
        Field(description="Type de fichier, ou folder pour les dossiers seulement"),
    ] = "any",
    folder: Annotated[
        str | None,
        Field(
            description="Dossier où chercher, ex. ~/Documents : celui nommé dans la demande. Sans "
            'dossier : les dossiers usuels. "~" (tout le dossier personnel) : l\'utilisateur doit '
            "l'accepter, sauf s'il l'a demandé"
        ),
    ] = None,
    modified_after: Annotated[
        str | None, Field(description="Modifiés à partir de cette date (AAAA-MM-JJ)")
    ] = None,
    modified_before: Annotated[
        str | None, Field(description="Modifiés avant cette date (AAAA-MM-JJ)")
    ] = None,
    min_size_mb: Annotated[float, Field(description="Taille minimale en mégaoctets")] = 0,
    contains_text: Annotated[
        str | None, Field(description="Texte contenu (fichiers texte et code seulement)")
    ] = None,
    max_results: Annotated[int, Field(description="Nombre maximal de résultats", ge=1, le=100)] = 20,
) -> str:
    """Rechercher des fichiers ou des dossiers selon leur nom, leur type, leur date de modification, \
leur taille ou leur contenu. Renvoie les chemins, dossiers d'abord puis les plus récents. Les dossiers \
cachés ne sont pas parcourus."""
    roots, where = search_roots(folder)
    found, truncated = search_all(
        roots,
        name=name,
        kind=kind,
        after=_parse_date(modified_after, "modified_after"),
        before=_parse_date(modified_before, "modified_before"),
        min_size=int(min_size_mb * 1024 * 1024),
        contains_text=contains_text,
    )
    if not found and name and not any(c in name for c in "*?["):
        # a path whose « slash » was lost in transcription: « WorkspaceSurveoTarget »
        for root in roots:
            guess = resolve_user_path(str(root / name.strip()))
            if guess.exists() and guess.parent != root:
                st = guess.stat()
                found = [Found(guess, st.st_size, st.st_mtime, folder=guess.is_dir())]
                break
    near_head = ""
    if not found and name and not any(c in name for c in "*?["):
        # a name deformed by the transcription: « court » for « cours »
        found, truncated = search_all(roots, name=name, kind=kind, near=True)
        scored = sorted(
            ((nearness(name, f.path.name), f) for f in found), key=lambda sf: (-sf[0], len(sf[1].path.parts))
        )
        found = [f for r, f in scored if r >= scored[0][0] - NEAR_MARGIN][:MAX_NEAR] if scored else []
        near_head = f"Aucun nom contenant « {name} » dans {where}. Noms proches (transcription déformée ?)"
    if not found:
        whole = (
            ' Le reste du dossier personnel n\'a pas été parcouru : y chercher (folder="~") seulement si '
            "l'utilisateur le demande ; le lui proposer."
            if folder is None or not folder.strip()
            else ""
        )
        cut = " (recherche interrompue : trop longue)" if truncated else ""
        return f"Aucun fichier ni dossier trouvé dans {where}.{cut}{whole}"
    if not near_head:  # near names stay closest first
        found.sort(key=lambda f: (not f.folder, -f.mtime))
    shown = found[:max_results]
    lines = []
    for f in shown:
        # the time too: « le dernier PDF » between two of the same day was taken as the last
        # line of the list (seen with 4 models out of 5)
        modified = f"modifié le {datetime.fromtimestamp(f.mtime):%Y-%m-%d à %H:%M}"
        if f.folder:
            lines.append(f"{display_path(f.path)}/  (dossier, {modified})")
        else:
            lines.append(f"{display_path(f.path)}  ({human_size(f.size)}, {modified})")
    order = "dossiers d'abord, puis du plus récent au plus ancien"
    head = near_head or f"{len(found)} résultat(s) trouvé(s) dans {where}, {order}"
    if len(found) > len(shown):
        head += f" ; les {len(shown)} premiers"
    if truncated:
        head += " (recherche interrompue : trop longue, résultats partiels)"
    return head + " :\n" + "\n".join(lines)


@server.tool(annotations=OPENS)
def open_path(
    path: Annotated[str, Field(description="Chemin du fichier ou du dossier, ex. ~/Documents/a.pdf")],
    app: Annotated[
        str | None,
        Field(
            description="Application nommée par la demande (« avec Gedit », « dans l'éditeur de "
            "texte ») ; à omettre sinon"
        ),
    ] = None,
) -> str:
    """Ouvrir un fichier ou un dossier avec l'application choisie pour lui, ou avec celle que la \
demande nomme (app), même si elle n'est pas celle de ce type de fichier (un .sbl dans l'éditeur de \
texte). Un dossier s'ouvre dans la fenêtre du gestionnaire de fichiers si elle est au premier \
plan, sinon dans une nouvelle."""
    target = resolve_user_path(path)
    if not target.exists():
        raise ToolError(f"introuvable : {display_path(target)}{_near_names(target)}")
    if app and app.strip():
        before, since = apps._window_ids(), time.time()
        chosen = apps.open_with(app.strip(), str(target))
        opened = apps.observe_opening(before, target.name)
        agents = apps.wait_for_agents(chosen, since)
        return f"Ouvert avec {chosen.name} : {display_path(target)}{opened}{agents}"
    if target.is_dir() and (title := show_in_front_file_manager(target)) is not None:
        return f"Ouvert dans la fenêtre du gestionnaire de fichiers (« {title} ») : {display_path(target)}"
    before, since = apps._window_ids(), time.time()
    open_with_desktop(str(target))
    opened = apps.observe_opening(before, target.name)
    agents = apps.wait_for_agents(apps.chosen_for(str(target)), since) if target.is_file() else ""
    return f"Ouvert : {display_path(target)}{opened}{agents}"


def _near_names(target: Path) -> str:
    """The names close to the missing one in its folder: « court » when « cours » exists."""
    parent, missing = target.parent, target.name
    while not parent.exists() and parent != parent.parent:
        parent, missing = parent.parent, parent.name
    try:
        children = [c for c in parent.iterdir() if not is_hidden(c)]
    except OSError:
        return ""
    ranked = sorted(((nearness(missing, c.name), c) for c in children), key=lambda rc: -rc[0])
    keep = max(NEAR_RATIO, ranked[0][0] - NEAR_MARGIN) if ranked else 1.0
    close = [f"{c.name}/" if c.is_dir() else c.name for r, c in ranked[:MAX_NEAR] if r >= keep]
    if not close:
        return ""
    return f". Noms proches dans {display_path(parent)} (transcription déformée ?) : {', '.join(close)}"


def show_in_front_file_manager(folder: Path) -> str | None:
    """Show ``folder`` in the file manager window in front, if there is one: the user goes on
    browsing in the window just opened (« ouvre le dossier Documents », then « ouvre le
    dossier cours ») instead of getting a new window for each folder. The path is typed in its
    location bar (ctrl+L, common to file managers). Returns the window's title, None when the
    window in front is not the file manager (a new window is opened instead)."""
    if not keyboard.available() or (app := apps.app_for(ROLES_BY_KEY["file_manager"])) is None:
        return None
    try:
        windows = wayland.list_windows()
    except (wayland.WindowsUnavailable, OSError):
        return None
    front = next((w for w in windows if w.active), None)
    if front is None or normalize(front.app_id) != normalize(app.id.removesuffix(".desktop")):
        return None
    try:
        keyboard.press("ctrl+l")
        time.sleep(0.2)  # the location bar appears
        keyboard.type_text(str(folder))
        time.sleep(0.1)
        keyboard.press("Return")
    except (RuntimeError, OSError, ValueError):
        return None
    return front.title


def modifiable(path: Path, home: Path | None = None) -> Path:
    """``path`` if the tools may modify it: inside the home folder, not hidden. Raises otherwise."""
    home = (home or Path.home()).resolve()
    resolved = path.parent.resolve() / path.name  # the link itself, not its target
    try:
        rel = resolved.relative_to(home)
    except ValueError:
        raise ToolError(f"hors du dossier personnel : {display_path(resolved)}") from None
    if rel == Path("."):
        raise ToolError("le dossier personnel lui-même ne peut pas être modifié")
    if _hidden_part(home, rel.parts):
        raise ToolError(f"fichier ou dossier caché, non modifiable : {display_path(resolved)}")
    return resolved


def _hidden_part(base: Path, parts: tuple[str, ...]) -> bool:
    """One of the folders on the way, or the file itself, is hidden (« ~/AppData/… »)."""
    return any(is_hidden(base.joinpath(*parts[: i + 1])) for i in range(len(parts)))


def _destination(src: Path, destination: str) -> Path:
    """Where ``src`` goes: a bare name stays in its folder (renaming), a folder receives it
    under its own name, anything else is the new path. Checked: modifiable, free, its folder
    exists."""
    meant_folder = destination.rstrip().endswith(("/", os.sep))
    if not any(s in destination for s in ("/", os.sep)) and not destination.startswith("~"):
        dest = src.with_name(destination.strip())
    else:
        dest = resolve_user_path(destination)
    if dest.is_dir():
        dest = dest / src.name
    elif not dest.exists() and (meant_folder or (src.is_file() and src.suffix and not dest.suffix)):
        # « dans le dossier Classement 2024 » which does not exist: a file named after the folder
        # would be made (seen live), and a near folder taken by the model without asking
        raise ToolError(
            f"dossier introuvable : {display_path(dest)}{_near_names(dest)}. Si c'est bien un nouveau "
            "dossier : create_folder, puis copier ; sinon demander à l'utilisateur. Pour un nouveau nom "
            f"de fichier, le donner avec son extension ({src.suffix})"
        )
    dest = modifiable(dest)
    if dest.exists():
        raise ToolError(f"existe déjà, rien n'est écrasé : {display_path(dest)}")
    if not dest.parent.is_dir():
        raise ToolError(
            f"dossier de destination introuvable : {display_path(dest.parent)}{_near_names(dest.parent)}"
        )
    return dest


def readable_source(path: Path, home: Path | None = None) -> Path:
    """``path`` if it may be copied: never a hidden file or folder (keys, passwords,
    settings), which a copy would bring where the other tools see it (and a mail attach it)."""
    resolved = path.parent.resolve() / path.name
    home = (home or Path.home()).resolve()
    try:
        hidden = _hidden_part(home, resolved.relative_to(home).parts)
    except ValueError:  # elsewhere, names only (Windows' temporary folder is in AppData)
        hidden = any(part.startswith(".") for part in resolved.parts)
    if hidden:
        raise ToolError(f"fichier ou dossier caché, non copiable : {display_path(resolved)}")
    return resolved


def _tree_size(folder: Path) -> int:
    total = 0
    for root, _dirs, names in os.walk(folder):
        for name in names:
            with contextlib.suppress(OSError):
                total += (Path(root) / name).lstat().st_size
        if total > MAX_COPY_BYTES:
            break
    return total


@server.tool(annotations=CREATES)
def create_folder(
    path: Annotated[str, Field(description="Chemin du nouveau dossier, ex. ~/Documents/Sortie musée")],
) -> str:
    """Créer un dossier (dans le dossier personnel), avec les dossiers qui manquent au-dessus."""
    target = modifiable(resolve_user_path(path))
    if target.is_dir():
        return f"Le dossier existe déjà : {display_path(target)}"
    if target.exists():
        raise ToolError(f"un fichier porte déjà ce nom : {display_path(target)}")
    target.mkdir(parents=True)
    return f"Dossier créé : {display_path(target)}"


@server.tool(annotations=CREATES)
def copy_path(
    source: Annotated[str, Field(description="Fichier ou dossier à copier, ex. ~/Documents/rapport.odt")],
    destination: Annotated[
        str,
        Field(description="Dossier où le copier (même nom), nouveau nom (copie à côté), ou nouveau chemin"),
    ],
) -> str:
    """Copier un fichier ou un dossier (la copie va dans le dossier personnel). L'original ne \
change pas ; n'écrase jamais."""
    src = resolve_user_path(source)
    if not src.exists():
        raise ToolError(f"introuvable : {display_path(src)}{_near_names(src)}")
    src = readable_source(src)
    dest = _destination(src, destination)
    if src.is_dir() and dest.is_relative_to(src):
        raise ToolError("un dossier ne peut pas être copié dans lui-même")
    size = _tree_size(src) if src.is_dir() else src.stat().st_size
    if size > MAX_COPY_BYTES:
        raise ToolError(
            f"trop gros pour être copié ici ({human_size(size)}) : le faire avec le gestionnaire de fichiers"
        )
    try:
        if src.is_dir():
            shutil.copytree(src, dest, symlinks=True)
        else:
            shutil.copy2(src, dest)
    except OSError as exc:
        raise ToolError(f"copie impossible : {exc}") from exc
    return f"Copié : {display_path(src)} → {display_path(dest)}"


# Text files the model may write (an office document: the documents tools)
WRITABLE_SUFFIXES = (TEXT_SUFFIXES - {".rtf"}) | {".html", ".htm"}
MAX_WRITE_CHARS = 1_000_000


def _keep_old(target: Path) -> Path:
    """The file's present content kept where the file guard keeps what tools replace
    (agent/file_guard.py: a reflink or a copy, deleted after 14 days)."""
    from aivoicecontrol.agent import file_guard

    folder = file_guard._free(file_guard.base_dir() / time.strftime("%Y%m%d-%H%M%S"))
    folder.mkdir(parents=True)
    kept = folder / target.name
    if not file_guard._reflink(target, kept):
        shutil.copy2(target, kept)
    file_guard.prune(file_guard.base_dir())
    return kept


@server.tool(annotations=DESTRUCTIVE)
def write_text_file(
    path: Annotated[str, Field(description="Chemin du fichier texte, ex. ~/symbolical/bugs.md")],
    text: Annotated[str, Field(description="Le texte à écrire")],
    mode: Annotated[
        Literal["create", "replace", "append"],
        Field(
            description="create : nouveau fichier (refusé s'il existe) ; replace : remplacer tout le texte "
            "d'un fichier existant (l'ancien est gardé) ; append : ajouter à la fin (le fichier est créé "
            "s'il n'existe pas)"
        ),
    ] = "create",
) -> str:
    """Écrire un fichier texte (.txt, .md, .csv, .json, code…) dans le dossier personnel : le \
créer, remplacer son texte ou y ajouter à la fin, sans l'ouvrir dans un éditeur. Un document \
de bureautique (.odt, .docx) : outils de documents."""
    target = modifiable(resolve_user_path(path))
    if target.suffix.lower() not in WRITABLE_SUFFIXES:
        raise ToolError(
            f"pas un fichier texte : {display_path(target)} (extensions possibles : .txt, .md, .csv, .json…)"
        )
    if len(text) > MAX_WRITE_CHARS:
        raise ToolError(f"texte trop long ({len(text)} caractères, {MAX_WRITE_CHARS} au plus)")
    if target.is_dir():
        raise ToolError(f"c'est un dossier : {display_path(target)}")
    exists = target.exists()
    if mode == "create" and exists:
        raise ToolError(
            f"le fichier existe déjà : {display_path(target)} (mode replace pour remplacer son texte, "
            "append pour ajouter à la fin)"
        )
    if mode == "replace" and not exists:
        raise ToolError(
            f"introuvable : {display_path(target)}{_near_names(target)} (mode create pour le créer)"
        )
    if not target.parent.is_dir():
        raise ToolError(f"dossier introuvable : {display_path(target.parent)} (create_folder d'abord)")
    try:
        if mode == "append" and exists:
            old = target.read_text(encoding="utf-8")
            joined = text if not old or old.endswith("\n") else "\n" + text
            with target.open("a", encoding="utf-8") as file:
                file.write(joined)
            return f"Texte ajouté à la fin : {display_path(target)} ({len(text)} caractères)"
        kept = _keep_old(target) if exists else None
        tmp = target.with_name(f".{target.name}.aivc-tmp")
        tmp.write_text(text, encoding="utf-8")
        if exists:
            shutil.copymode(target, tmp)
        os.replace(tmp, target)
    except UnicodeDecodeError as exc:
        raise ToolError(f"pas un fichier texte UTF-8 : {display_path(target)}") from exc
    except OSError as exc:
        raise ToolError(f"écriture impossible : {exc}") from exc
    if kept is not None:
        return f"Texte remplacé : {display_path(target)} (ancien texte gardé : {display_path(kept)})"
    return f"Fichier créé : {display_path(target)} ({len(text)} caractères)"


@server.tool(annotations=DESTRUCTIVE)
def move_path(
    source: Annotated[str, Field(description="Chemin actuel, ex. ~/Documents/rapport.odt")],
    destination: Annotated[
        str, Field(description="Nouveau nom (renommage sur place), nouveau chemin, ou dossier de destination")
    ],
) -> str:
    """Déplacer ou renommer un fichier ou un dossier (dans le dossier personnel). N'écrase jamais."""
    src = resolve_user_path(source)
    if not src.exists():
        raise ToolError(f"introuvable : {display_path(src)}")
    src = modifiable(src)
    dest = _destination(src, destination)
    shutil.move(src, dest)
    return f"Déplacé : {display_path(src)} → {display_path(dest)}"


@server.tool(annotations=DESTRUCTIVE)
def trash_path(path: Annotated[str, Field(description="Chemin du fichier ou du dossier")]) -> str:
    """Mettre un fichier ou un dossier à la corbeille (récupérable)."""
    target = resolve_user_path(path)
    if not target.exists():
        raise ToolError(f"introuvable : {display_path(target)}")
    target = modifiable(target)
    if os.name == "nt":
        from aivoicecontrol.platform.windows.shell import recycle

        try:
            recycle(target)
        except OSError as exc:
            raise ToolError(str(exc)) from exc
        return f"Mis à la corbeille : {display_path(target)}"
    if not shutil.which("gio"):
        raise ToolError("corbeille indisponible (gio absent)")
    done = subprocess.run(["gio", "trash", "--", str(target)], capture_output=True, text=True, timeout=30)
    if done.returncode != 0:
        raise ToolError(f"mise à la corbeille impossible : {done.stderr.strip()[:200]}")
    return f"Mis à la corbeille : {display_path(target)}"


if __name__ == "__main__":
    server.run()
