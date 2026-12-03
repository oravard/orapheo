"""File tools: search, open, move or rename, move to the trash.

Hidden folders (``.cache``, ``.local``…) and bulky build folders are not searched. Paths are
shown with ``~`` for the home folder. Whatever the model asks, modifications stay inside the
home folder, never touch hidden files or folders, never overwrite, and deletion goes to the
trash.
"""

from __future__ import annotations

import fnmatch
import os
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

from aivoicecontrol.mcp_servers._common import DESTRUCTIVE, OPENS, READ_ONLY, human_size, open_with_desktop
from aivoicecontrol.userdirs import display_path, normalize, resolve_user_path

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


def _name_matcher(pattern: str | None):
    if not pattern:
        return lambda name: True
    wanted = normalize(pattern.strip())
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
) -> tuple[list[Found], bool]:
    """Matching files under ``folder``, and whether the search was cut short by the time budget.

    Folders match by name too (``kind`` "folder", or "any" with a name and no file criterion);
    skipped folders (``node_modules``, ``target``…) can be found, just not searched inside."""
    match_name = _name_matcher(name)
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
                if entry.name.startswith("."):
                    continue
                try:
                    if entry.is_dir(follow_symlinks=False):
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


@server.tool(annotations=READ_ONLY)
def search_files(
    name: Annotated[str | None, Field(description="Nom ou partie du nom ; motif accepté, ex. *.pdf")] = None,
    kind: Annotated[
        Literal["document", "image", "video", "audio", "archive", "code", "folder", "any"],
        Field(description="Type de fichier, ou folder pour les dossiers seulement"),
    ] = "any",
    folder: Annotated[
        str, Field(description="Dossier où chercher, ex. ~/Documents (défaut : dossier personnel)")
    ] = "~",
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
    root = resolve_user_path(folder)
    if not root.is_dir():
        raise ToolError(f"dossier introuvable : {display_path(root)}")
    found, truncated = search(
        root,
        name=name,
        kind=kind,
        after=_parse_date(modified_after, "modified_after"),
        before=_parse_date(modified_before, "modified_before"),
        min_size=int(min_size_mb * 1024 * 1024),
        contains_text=contains_text,
    )
    where = display_path(root)
    if not found and name and not any(c in name for c in "*?["):
        # a path whose « slash » was lost in transcription: « WorkspaceSurveoTarget »
        guess = resolve_user_path(str(root / name.strip()))
        if guess.exists() and guess.parent != root:
            st = guess.stat()
            found = [Found(guess, st.st_size, st.st_mtime, folder=guess.is_dir())]
    if not found:
        return f"Aucun fichier ni dossier trouvé dans {where}." + (
            " (recherche interrompue : trop longue)" if truncated else ""
        )
    found.sort(key=lambda f: (not f.folder, -f.mtime))
    shown = found[:max_results]
    lines = []
    for f in shown:
        modified = f"modifié le {datetime.fromtimestamp(f.mtime):%Y-%m-%d}"
        if f.folder:
            lines.append(f"{display_path(f.path)}/  (dossier, {modified})")
        else:
            lines.append(f"{display_path(f.path)}  ({human_size(f.size)}, {modified})")
    head = f"{len(found)} résultat(s) trouvé(s) dans {where}"
    if len(found) > len(shown):
        head += f", les {len(shown)} premiers (dossiers, puis fichiers les plus récents)"
    if truncated:
        head += " (recherche interrompue : trop longue, résultats partiels)"
    return head + " :\n" + "\n".join(lines)


@server.tool(annotations=OPENS)
def open_path(
    path: Annotated[str, Field(description="Chemin du fichier ou du dossier, ex. ~/Documents/a.pdf")],
) -> str:
    """Ouvrir un fichier ou un dossier avec son application par défaut."""
    target = resolve_user_path(path)
    if not target.exists():
        raise ToolError(f"introuvable : {display_path(target)}")
    open_with_desktop(str(target))
    return f"Ouvert : {display_path(target)}"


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
    if any(part.startswith(".") for part in rel.parts):
        raise ToolError(f"fichier ou dossier caché, non modifiable : {display_path(resolved)}")
    return resolved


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
    if "/" not in destination and not destination.startswith("~"):
        dest = src.with_name(destination.strip())  # a bare name: rename in place
    else:
        dest = resolve_user_path(destination)
    if dest.is_dir():
        dest = dest / src.name
    dest = modifiable(dest)
    if dest.exists():
        raise ToolError(f"existe déjà, rien n'est écrasé : {display_path(dest)}")
    if not dest.parent.is_dir():
        raise ToolError(f"dossier de destination introuvable : {display_path(dest.parent)}")
    shutil.move(src, dest)
    return f"Déplacé : {display_path(src)} → {display_path(dest)}"


@server.tool(annotations=DESTRUCTIVE)
def trash_path(path: Annotated[str, Field(description="Chemin du fichier ou du dossier")]) -> str:
    """Mettre un fichier ou un dossier à la corbeille (récupérable)."""
    target = resolve_user_path(path)
    if not target.exists():
        raise ToolError(f"introuvable : {display_path(target)}")
    target = modifiable(target)
    if not shutil.which("gio"):
        raise ToolError("corbeille indisponible (gio absent)")
    done = subprocess.run(["gio", "trash", "--", str(target)], capture_output=True, text=True, timeout=30)
    if done.returncode != 0:
        raise ToolError(f"mise à la corbeille impossible : {done.stderr.strip()[:200]}")
    return f"Mis à la corbeille : {display_path(target)}"


if __name__ == "__main__":
    server.run()
