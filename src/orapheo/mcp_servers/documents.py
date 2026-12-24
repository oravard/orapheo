"""Tool server: documents read, corrected and converted from their files (orapheo.documents).

A document open in a window is read from its file: when the window shows text the file does not
have, the changes are not saved, and the model is told to ask the user before going on.

Run: ``python -m orapheo.mcp_servers.documents`` (stdio).
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field

from orapheo import documents
from orapheo.documents import Correction, DocumentError
from orapheo.mcp_servers._common import OPENS, READ_ONLY, desktop_settings
from orapheo.userdirs import display_path, is_hidden, normalize, resolve_user_path

log = logging.getLogger(__name__)

server = MCPServer("documents", log_level="WARNING")

PART_CHARS = 15000  # characters of a document given at once
SEARCH_DEPTH = 6
LIST_MARK = re.compile(r"^\s*(?:[•◦▪‣·●○■□➢➤✓\-–—*]|\d+[.)]|[a-zA-Z][.)])\s+")


def _find(path: str) -> Path:
    """The document: a path (« ~/Documents/x.odt »), else a file name searched in the home
    folder (a window's title gives only the name), the most recent first."""
    target = resolve_user_path(path)
    if target.is_file():
        return target
    name = normalize(Path(path.strip().strip("\"'")).name)
    if not name:
        raise ToolError("aucun document donné")
    home = Path.home()
    found: list[Path] = []
    for root, dirs, files in os.walk(home):
        depth = len(Path(root).relative_to(home).parts)
        if depth >= SEARCH_DEPTH:
            dirs.clear()
        dirs[:] = [d for d in dirs if not _skipped(Path(root) / d)]
        found += [Path(root) / f for f in files if normalize(f) == name]
    if not found:
        raise ToolError(f"document introuvable : {path} (chercher son chemin avec search_files)")
    found.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return found[0]


def _skipped(folder: Path) -> bool:
    """Hidden folders (dot ones, on Windows also AppData…) and Windows junctions."""
    return is_hidden(folder) or (os.name == "nt" and folder.is_junction())


# --- a document open with unsaved changes -------------------------------------------------------


def _plain(text: str) -> str:
    return " ".join(documents.fold(text).split())


async def unsaved_changes(path: Path, paragraphs: list[str]) -> str | None:
    """Why the file of ``path`` may not be the user's latest work, for the model: a window
    showing it with text the file does not have (changes not saved), or LibreOffice offering to
    recover it (closed without saving). None when nothing says so, or nothing can be read."""
    if not desktop_settings().read_windows:
        return None
    from orapheo.desktop.atspi import AccessibilityUnavailable
    from orapheo.mcp_servers import apps, desktop

    Accessibility = desktop.Accessibility  # AT-SPI, or UI Automation on Windows

    windows = desktop._compositor_windows() or []
    name = normalize(path.name)
    shown = [w for w in windows if normalize(w.title).startswith(name)]
    recovering = [w for w in windows if apps.recovery_notice(w.title)]
    if not shown and not recovering:
        return None
    saved = _plain(" ".join(paragraphs))
    try:
        async with Accessibility() as a11y:
            published = await a11y.windows()
            for window in recovering:
                found = desktop._published(window, published, windows)
                listed = found is None  # unreadable: it may be this document
                if found is not None:
                    root = await a11y.tree(found.ref)
                    stem = normalize(path.stem)
                    listed = any(stem in normalize(f"{n.name} {n.text}") for n in _walk(root))
                if listed:
                    return RECOVERY.format(window=window.title)
            for window in shown:
                found = desktop._published(window, published, windows)
                if found is None:
                    continue
                root = await a11y.tree(found.ref)
                for node in _walk(root):
                    if node.role not in ("paragraph", "heading") or not node.in_document:
                        continue
                    text = _plain(LIST_MARK.sub("", node.text))
                    if text and text not in saved:
                        return UNSAVED.format(window=f"« {window.title} » (par exemple : « {text[:80]} »)")
    except (AccessibilityUnavailable, RuntimeError, TimeoutError, OSError) as exc:
        log.debug("Window of %s not compared: %s", path, exc)
        if recovering:  # unreadable: it may be this document
            return RECOVERY.format(window=recovering[0].title)
    return None


def _walk(node):
    yield node
    for child in node.children:
        yield from _walk(child)


UNSAVED = (
    "ATTENTION : le document ouvert dans {window} a des changements non enregistrés, que le fichier "
    "n'a pas. Ne pas continuer : demander à l'utilisateur s'il faut l'enregistrer d'abord (si oui : "
    "press_keys « ctrl+s » dans cette fenêtre, puis recommencer)."
)
RECOVERY = (
    "ATTENTION : LibreOffice propose de récupérer une version non enregistrée de ce document (fenêtre "
    "« {window} ») : le fichier n'a peut-être pas le dernier travail de l'utilisateur. Ne pas continuer : "
    "lui demander s'il faut récupérer cette version (puis l'enregistrer) ou l'abandonner ; ne jamais "
    "choisir seul."
)


async def _refuse_unsaved(path: Path, paragraphs: list[str] | None = None) -> None:
    if paragraphs is None:
        try:
            paragraphs = documents.paragraphs_of(path)
        except DocumentError:
            return
    if (warning := await unsaved_changes(path, paragraphs)) is not None:
        raise ToolError(warning)


# --- tools ------------------------------------------------------------------------------------


@server.tool(annotations=READ_ONLY)
async def read_document(
    path: Annotated[
        str,
        Field(
            description="Chemin du document (~/Documents/x.odt), ou son nom tel qu'affiché dans le "
            "titre de sa fenêtre"
        ),
    ],
    part: Annotated[int, Field(description="Partie à lire quand le document est long (1, 2…)", ge=1)] = 1,
) -> str:
    """Lire tout le texte d'un document (Writer, Word, texte, RTF…) depuis son fichier, \
paragraphes numérotés, même ce qui n'est pas affiché à l'écran : pour relire, corriger, \
résumer. Préférer à read_window pour le texte d'un document. Signale un document ouvert dont \
les changements ne sont pas enregistrés."""
    target = _find(path)
    try:
        paragraphs = documents.paragraphs_of(target)
    except DocumentError as exc:
        raise ToolError(str(exc)) from exc
    warning = await unsaved_changes(target, paragraphs)
    warning = f"{warning}\n" if warning else ""
    parts, current, size = [], [], 0
    for n, text in enumerate(paragraphs, 1):
        line = f"[{n}] {text}"
        if current and size + len(line) > PART_CHARS:
            parts.append(current)
            current, size = [], 0
        current.append(line)
        size += len(line) + 1
    parts.append(current)
    if part > len(parts):
        raise ToolError(f"le document n'a que {len(parts)} partie(s)")
    where = f", partie {part}/{len(parts)}" if len(parts) > 1 else ""
    more = f"\n(suite : part={part + 1})" if part < len(parts) else "\n(fin du document)"
    head = f"Document « {display_path(target)} » ({len(paragraphs)} paragraphes{where}) :"
    return warning + head + "\n" + "\n".join(parts[part - 1]) + more


class CorrectionItem(BaseModel):
    find: str = Field(
        description="Passage exact à corriger, recopié de read_document (quelques mots autour de la faute)"
    )
    replace: str = Field(description="Le même passage corrigé")
    paragraph: int | None = Field(None, description="Numéro du paragraphe, si le passage revient ailleurs")
    all: bool = Field(False, description="true : corriger toutes les occurrences (même faute répétée)")


@server.tool(annotations=OPENS)
async def save_corrected_copy(
    path: Annotated[str, Field(description="Chemin du document, ou son nom")],
    corrections: Annotated[list[CorrectionItem], Field(description="Toutes les corrections, en une fois")],
) -> str:
    """Enregistrer une copie corrigée d'un document à côté de l'original, nommée « nom (corrigé) » : \
l'original n'est jamais modifié et la mise en forme (gras, titres, listes) est gardée. Pour \
corriger les fautes ou modifier un passage d'un document : read_document, puis cet outil avec \
toutes les corrections. Pas pour un document ouvert dans une application dont les outils sont \
offerts (LibreOffice, WordCraft) : le corriger avec eux. Dire ensuite à l'utilisateur le nom de la copie."""
    target = _find(path)
    await _refuse_unsaved(target)
    items = [Correction(c.find, c.replace, c.paragraph, c.all) for c in corrections]
    if not items:
        raise ToolError("aucune correction donnée")
    try:
        dest, outcome = documents.write_corrected_copy(target, items)
    except DocumentError as exc:
        raise ToolError(str(exc)) from exc
    failed = "".join(f"\n- « {c.find} » : {why}" for c, why in outcome.failed)
    if dest is None:
        raise ToolError(f"aucune correction faite, pas de copie :{failed}")
    count = sum(n for _, n in outcome.done)
    lines = [
        f"Copie corrigée enregistrée : {display_path(dest)} ({count} correction(s) ; "
        f"l'original « {target.name} » n'est pas modifié)."
    ]
    if failed:
        lines.append(f"Non faites ({len(outcome.failed)}) :{failed}")
    return "\n".join(lines)


@server.tool(annotations=OPENS)
async def export_pdf(
    path: Annotated[str, Field(description="Chemin du document (Writer, Word, Calc, Impress…), ou son nom")],
) -> str:
    """Créer le PDF d'un document, à côté de lui (même nom en .pdf, numéroté s'il existe déjà) : \
pour l'envoyer, l'imprimer ou le partager. Renvoie le chemin du PDF."""
    target = _find(path)
    await _refuse_unsaved(target)
    start = time.monotonic()
    try:
        pdf = documents.export_pdf(target)
    except DocumentError as exc:
        raise ToolError(str(exc)) from exc
    log.info("PDF of %s in %.1f s", target, time.monotonic() - start)
    return f"PDF créé : {display_path(pdf)}"


def _warm_up() -> None:
    """LibreOffice's own profile is made on its first start (~10 s): done now, not during the
    first request."""
    if documents.soffice_profile().exists():
        return
    import tempfile

    try:
        with tempfile.TemporaryDirectory(prefix="orapheo-warm-") as tmp:
            source = Path(tmp) / "x.txt"
            source.write_text("x")
            documents.soffice_convert(source, Path(tmp), "odt")
    except (DocumentError, OSError) as exc:
        log.debug("LibreOffice warm-up: %s", exc)


if __name__ == "__main__":
    threading.Thread(target=_warm_up, daemon=True).start()
    server.run()
