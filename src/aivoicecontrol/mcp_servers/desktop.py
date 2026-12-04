"""Desktop tools: the open windows and what they show, so the model sees the result of its actions.

- ``list_windows`` and ``focus_window``: from the compositor (COSMIC), every window, including
  those of programs that do not publish their content;
- ``read_window``: the content of a window through its accessibility tree (buttons, fields,
  links, menus, tabs, texts), numbered. It is sent to the model's provider: confirmed by
  default (``[permissions] tools``), never done for the programs of ``[desktop] never_read``.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import logging
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from aivoicecontrol.desktop import wayland
from aivoicecontrol.desktop.atspi import Accessibility, AccessibilityUnavailable, AppWindow, Node, Ref, enable
from aivoicecontrol.desktop.recommended import ROLES
from aivoicecontrol.desktop.tree import render
from aivoicecontrol.desktop.wayland import Window, WindowsUnavailable, activate
from aivoicecontrol.mcp_servers._common import OPENS, READ_ONLY, desktop_settings
from aivoicecontrol.mcp_servers.apps import MIN_SCORE, score
from aivoicecontrol.userdirs import mask_private, normalize

log = logging.getLogger(__name__)

server = MCPServer("desktop", log_level="WARNING")  # expected tool errors are not logged

MAX_CHARS = 6000  # of a window's content, for the model
LAZY_WAIT_S = 0.6  # Chromium builds its tree on the first reading

# Numbers of the last window read: element -> node (used by the actions, next step)
last_read: dict[str, object] = {"title": "", "refs": {}}


def _compositor_windows() -> list[Window] | None:
    try:
        return wayland.list_windows()
    except (WindowsUnavailable, OSError) as exc:
        log.debug("No window list: %s", exc)
        return None


def _same_title(a: str, b: str) -> bool:
    a, b = " ".join(a.split()), " ".join(b.split())
    return bool(a) and (a == b or a.startswith(b) or b.startswith(a))


def _published(window: Window, published: list[AppWindow]) -> AppWindow | None:
    """The accessibility tree of a compositor window (matched on the title)."""
    return next((p for p in published if _same_title(p.title, window.title)), None)


def _app_label(window: Window) -> str:
    return window.app_id.removesuffix(".desktop").split(".")[-1] or "?"


def _pick(windows: list[Window], name: str) -> Window:
    ranked = sorted(
        ((max(score(name, _app_label(w), w.app_id), 0.95 * score(name, w.title)), w) for w in windows),
        key=lambda sw: -sw[0],
    )
    if not ranked or ranked[0][0] < MIN_SCORE:
        # a word of the title is enough (« la fenêtre Wikipédia »)
        folded = normalize(name)
        found = [w for w in windows if folded and folded in normalize(f"{w.title} {w.app_id}")]
        if not found:
            names = "; ".join(f"{_app_label(w)} « {w.title} »" for w in windows)
            raise ToolError(f"aucune fenêtre ne correspond à « {name} ». Fenêtres ouvertes : {names}")
        return found[0]
    best = ranked[0][0]
    tied = [w for s, w in ranked if s >= best - 0.02]
    return next((w for w in tied if w.active), tied[0])


def _never_read(*names: str) -> bool:
    folded = normalize(" ".join(names))
    return any(normalize(p) in folded for p in desktop_settings().never_read if p.strip())


def _recommended_names() -> str:
    names = []
    for role in ROLES:
        if role.install not in names:
            names.append(role.install)
    return ", ".join(names)


# --- tools ------------------------------------------------------------------------------------


def _masked(tool):
    """User and machine names hidden from what the tool returns (window titles, contents)."""
    if inspect.iscoroutinefunction(tool):

        @functools.wraps(tool)
        async def wrapper(*args, **kwargs):
            try:
                return mask_private(await tool(*args, **kwargs))
            except ToolError as exc:
                raise ToolError(mask_private(str(exc))) from None

    else:

        @functools.wraps(tool)
        def wrapper(*args, **kwargs):
            try:
                return mask_private(tool(*args, **kwargs))
            except ToolError as exc:
                raise ToolError(mask_private(str(exc))) from None

    return wrapper


@server.tool(annotations=READ_ONLY)
@_masked
async def list_windows() -> str:
    """Lister les fenêtres ouvertes : programme, titre, celle au premier plan, et si leur \
contenu est lisible avec read_window."""
    windows = _compositor_windows()
    published = await _published_windows()
    if windows is None:
        if published is None:
            raise ToolError("liste des fenêtres indisponible sur ce bureau")
        lines = [f"- {p.app} « {p.title} »{' (active)' if p.active else ''}" for p in published]
        return "Fenêtres dont le contenu est lisible :\n" + "\n".join(lines)
    if not windows:
        return "Aucune fenêtre ouverte."
    lines = []
    for w in windows:
        flags = []
        if w.active:
            flags.append("au premier plan")
        if w.minimized:
            flags.append("réduite")
        readable = published is not None and _published(w, published) is not None
        flags.append("contenu lisible" if readable else "contenu non lisible")
        lines.append(f"- {_app_label(w)} « {w.title} » ({', '.join(flags)})")
    return "Fenêtres ouvertes :\n" + "\n".join(lines)


async def _published_windows() -> list[AppWindow] | None:
    if not desktop_settings().read_windows:
        return None
    try:
        async with Accessibility() as a11y:
            return await a11y.windows()
    except AccessibilityUnavailable as exc:
        log.debug("No accessibility: %s", exc)
        return None


@_masked
async def read_window(
    window: Annotated[
        str | None, Field(description="Programme ou partie du titre ; si absent, la fenêtre au premier plan")
    ] = None,
    query: Annotated[
        str | None, Field(description="Ne garder que les éléments contenant ces mots (onglet, bouton…)")
    ] = None,
) -> str:
    """Lire le contenu visible d'une fenêtre : boutons, champs, liens, menus, onglets et textes, \
numérotés et indentés. Sert à vérifier le résultat d'une action ou à trouver une information \
affichée."""
    settings = desktop_settings()
    if not settings.read_windows:
        raise ToolError("lecture des fenêtres désactivée dans la configuration")
    windows = _compositor_windows()
    try:
        async with Accessibility() as a11y:
            published = await a11y.windows()
            target_title, app, active, ref = _target(windows, published, window)
            if _never_read(app, target_title):
                raise ToolError(f"lecture de « {target_title} » interdite par la configuration ({app})")
            root = await a11y.tree(ref)
            if _size(root) <= 2:  # Chromium, Electron: the tree is built on the first reading
                await asyncio.sleep(LAZY_WAIT_S)
                root = await a11y.tree(ref)
    except AccessibilityUnavailable as exc:
        raise ToolError(f"lecture des fenêtres indisponible : {exc}") from exc
    rendered = render(root, query=query or "", max_chars=MAX_CHARS,
                      hide_background_tabs=settings.hide_background_tabs)  # fmt: skip
    last_read.update(title=target_title, refs=rendered.refs)
    where = " (au premier plan)" if active else ""
    if query and not rendered.shown:
        return f"Rien ne contient « {query} » dans la fenêtre « {target_title} »{where}."
    if rendered.total <= 1:
        return (
            f"La fenêtre « {target_title} » ({app}) ne publie que son cadre : pas de contenu lisible. "
            "Un programme Chromium ou Electron lancé hors de l'assistant doit être relancé par lui."
        )
    return f"Fenêtre « {target_title} » ({app}){where} :\n{rendered.text}"


def _target(
    windows: list[Window] | None, published: list[AppWindow], name: str | None
) -> tuple[str, str, bool, Ref]:
    """The window to read: (title, program, in front, accessibility node)."""
    if windows is not None:  # the compositor knows the active window and every window
        if not windows:
            raise ToolError("aucune fenêtre ouverte")
        window = _pick(windows, name) if name else next((w for w in windows if w.active), None)
        if window is None:
            raise ToolError("aucune fenêtre au premier plan : préciser laquelle lire")
        found = _published(window, published)
        if found is None:
            raise ToolError(
                f"la fenêtre « {window.title} » ({_app_label(window)}) ne publie pas son contenu : "
                "programme incompatible (applications COSMIC…) ou démarré avant l'activation de la "
                "lecture des fenêtres (le relancer). Applications qui se lisent bien : "
                f"{_recommended_names()}."
            )
        return window.title, found.app, window.active, found.ref
    if not published:
        raise ToolError("aucune fenêtre lisible")
    if name:
        ranked = sorted(published, key=lambda p: -max(score(name, p.app), 0.95 * score(name, p.title)))
        chosen = ranked[0]
    else:
        active = [p for p in published if p.active]
        if len(active) != 1:
            raise ToolError("fenêtre au premier plan inconnue : préciser laquelle lire")
        chosen = active[0]
    return chosen.title, chosen.app, chosen.active, chosen.ref


def _size(node: Node) -> int:
    return 1 + sum(_size(c) for c in node.children)


@server.tool(annotations=OPENS)
@_masked
def focus_window(
    window: Annotated[str, Field(description="Programme ou partie du titre de la fenêtre")],
) -> str:
    """Mettre une fenêtre au premier plan (elle sort aussi de la réduction)."""
    windows = _compositor_windows()
    if windows is None:
        raise ToolError("changement de fenêtre indisponible sur ce bureau")
    target = _pick(windows, window)
    try:
        activate(target.id)
    except (WindowsUnavailable, OSError) as exc:
        raise ToolError(f"impossible de passer à la fenêtre « {target.title} » : {exc}") from exc
    return f"Fenêtre « {target.title} » ({_app_label(target)}) au premier plan."


def _enable_accessibility() -> None:
    """Programs started from now on publish their content (persistent, as for a screen reader)."""
    try:
        if asyncio.run(enable()):
            log.info("Accessibility turned on: programs started from now on can be read")
    except AccessibilityUnavailable as exc:
        log.debug("Accessibility not turned on: %s", exc)


if desktop_settings().read_windows:  # otherwise not offered to the model at all
    server.tool(annotations=READ_ONLY)(read_window)


if __name__ == "__main__":
    if desktop_settings().read_windows:
        _enable_accessibility()
    server.run()
