"""Symbolical's proposal accepted or rejected by voice (the user's request, 18 Dec 2026: the
changes the model makes in a sheet wait in it as a proposal, and nothing let the user accept it
without the mouse).

Symbolical's own tool server (``symbolical mcp``, a relay to the window that accepts assistants)
has no tool for it, on purpose: the user decides, in the sheet. While a proposal waits, a bar at
the top of the window says what it changes, with the buttons « Suivante », « Tout accepter »,
« Tout rejeter » (Next, Accept All, Reject All). The assistant presses one through the
accessibility tree (AT-SPI), as the user's hand would, when the user's request says so (the gate
of ``ServerSpec.accept_tools``, as for the editor's diff): Symbolical stays as it is, and its next
call tells the model what the user decided.

Tried on Symbolical 1.0 (PyQt6, 18 Dec 2026, the user's test sheet): the window is on the bus as
« dk.pracedru.Symbolical »; the bar is an unnamed tool bar, shown only while a proposal waits; its
buttons answer « Press » with the window behind others, and the bar is gone right after. In
another language than French or English, the buttons are known by their place in the bar.
Linux only (AT-SPI): on Windows the user clicks.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aivoicecontrol.userdirs import normalize

if TYPE_CHECKING:
    from aivoicecontrol.desktop.atspi import Node

log = logging.getLogger(__name__)

APP_ID = "dk.pracedru.Symbolical"  # its desktop file, and its name on the accessibility bus
PRESS = "Press"
# the buttons of the bar, in their order: Next, Accept All, Reject All
ACCEPT_NAMES = ("tout accepter", "accept all")
REJECT_NAMES = ("tout rejeter", "reject all")
ACCEPT_PLACE, REJECT_PLACE = 1, 2
GONE_WAIT_S = 3.0  # the bar hides once the regions are decided (the engine computes them)
POLL_S = 0.15

ACCEPT_TOOL = "accept_proposal"
REJECT_TOOL = "reject_proposal"

NO_WINDOW = (
    "Symbolical n'est pas ouvert, ou sa fenêtre ne se montre pas à l'accessibilité : rien à "
    "accepter ni à rejeter."
)
NO_PROPOSAL = (
    "Aucune proposition n'attend dans Symbolical (la barre « Proposition de l'assistant » n'est "
    "pas affichée) : déjà acceptée ou rejetée par l'utilisateur, ou annulée."
)
SEVERAL = (
    "Plusieurs feuilles de Symbolical ont une proposition en attente ({titles}) : redemander avec "
    "sheet, le nom de la feuille voulue."
)
NOT_GONE = (
    "Le bouton « {button} » a été pressé, mais la barre de la proposition est toujours là : "
    "demander à l'utilisateur de regarder la feuille."
)


def relay_command() -> tuple[str, list[str]]:
    """The command of Symbolical's relay, as Symbolical was installed (its own relay_launch): the
    script of pip (an assistant of the desktop has not the PATH of the terminal), the Snap, else
    the Flatpak (whose relay Symbolical does not support yet)."""
    for found in (
        shutil.which("symbolical"),
        str(Path.home() / ".local" / "bin" / "symbolical"),
        "/snap/bin/symbolical",
    ):
        if found and os.path.isfile(found) and os.access(found, os.X_OK):
            return found, ["mcp"]
    return "flatpak", ["run", "--command=symbolical", APP_ID, "mcp"]


def is_symbolical(app: str, title: str) -> bool:
    """Its window, by its name on the bus, or its title « Symbolical: sheet.sbl » (not a page
    about Symbolical in a browser)."""
    return "symbolical" in app.lower() or title.lower().startswith("symbolical:")


def _buttons(node: Node) -> list[Node]:
    found = [node] if node.role == "push button" and node.shown else []
    for child in node.children:
        found += _buttons(child)
    return found


def _has_label(node: Node) -> bool:
    return node.role == "label" or any(_has_label(c) for c in node.children)


def proposal_buttons(root: Node) -> list[Node] | None:
    """The buttons of the proposal's bar shown in a window: Next, Accept All, Reject All; None
    when no proposal waits. Known by their names, else as the bar's three buttons beside its
    text (another language)."""
    bars: list[Node] = []

    def walk(node: Node) -> None:
        if node.role == "tool bar" and node.shown:
            bars.append(node)
        for child in node.children:
            walk(child)

    walk(root)
    for bar in bars:
        buttons = _buttons(bar)
        names = [normalize(b.name) for b in buttons]
        if any(n in ACCEPT_NAMES for n in names) and any(n in REJECT_NAMES for n in names):
            accept = next(b for b, n in zip(buttons, names, strict=True) if n in ACCEPT_NAMES)
            reject = next(b for b, n in zip(buttons, names, strict=True) if n in REJECT_NAMES)
            rest = [b for b in buttons if b is not accept and b is not reject]
            return [rest[0] if rest else accept, accept, reject]
    for bar in bars:
        buttons = _buttons(bar)
        if len(buttons) == 3 and _has_label(bar) and all(PRESS in b.actions for b in buttons):
            return buttons
    return None


async def _pending(access: Any, sheet: str) -> list[tuple[Any, list[Node]]]:
    """(window, its bar's buttons) of each window of Symbolical where a proposal waits."""
    windows = [w for w in await access.windows() if w.title and is_symbolical(w.app, w.title)]
    if not windows:
        raise LookupError(NO_WINDOW)
    if sheet:
        wanted = normalize(sheet)
        windows = [w for w in windows if wanted in normalize(w.title)] or windows
    found = []
    for window in windows:
        buttons = proposal_buttons(await access.tree(window.ref))
        if buttons is not None:
            found.append((window, buttons))
    return found


async def decide(accept: bool, sheet: str = "", *, access_factory: Any = None) -> str:
    """Press « Tout accepter » or « Tout rejeter » in the window whose proposal waits; what to
    tell the model. LookupError when it cannot be done (no window, no proposal, several)."""
    if access_factory is None:
        from aivoicecontrol.desktop.atspi import Accessibility

        access_factory = Accessibility
    async with access_factory() as access:
        found = await _pending(access, sheet)
        if not found:
            raise LookupError(NO_PROPOSAL)
        if len(found) > 1:
            titles = ", ".join(f"« {w.title} »" for w, _ in found)
            raise LookupError(SEVERAL.format(titles=titles))
        ((window, buttons),) = found
        button = buttons[ACCEPT_PLACE if accept else REJECT_PLACE]
        actions = button.actions or [PRESS]
        index = actions.index(PRESS) if PRESS in actions else 0
        if not await access.do_action(button.ref, index):
            raise LookupError(f"Le bouton « {button.name} » de Symbolical n'a pas répondu.")
        log.info("Symbolical: « %s » pressed in « %s »", button.name, window.title)
        waited = 0.0
        while waited < GONE_WAIT_S:
            await asyncio.sleep(POLL_S)
            waited += POLL_S
            if proposal_buttons(await access.tree(window.ref)) is None:
                done = "acceptée" if accept else "rejetée"
                return f"Proposition {done} dans la feuille « {window.title} »."
        raise LookupError(NOT_GONE.format(button=button.name))


async def accept_proposal(arguments: dict[str, Any]) -> str:
    return await decide(True, str(arguments.get("sheet") or ""))


async def reject_proposal(arguments: dict[str, Any]) -> str:
    return await decide(False, str(arguments.get("sheet") or ""))


SHEET_ARG = {
    "sheet": {
        "type": "string",
        "description": (
            "le nom de la feuille (son fichier), seulement quand plusieurs fenêtres de Symbolical "
            "ont une proposition en attente"
        ),
    }
}
SCHEMA = {"type": "object", "properties": SHEET_ARG}


def local_tools() -> list[Any]:
    """The assistant's own tools for Symbolical's proposal (``ServerSpec.local_tools``); none
    outside Linux."""
    from aivoicecontrol.agent.tools import LocalTool

    if not sys.platform.startswith("linux"):
        return []
    return [
        LocalTool(
            ACCEPT_TOOL,
            "Accepte toute la proposition en attente dans la feuille de Symbolical (le bouton "
            "« Tout accepter » de sa barre, pressé pour l'utilisateur), quand sa demande le dit "
            "(« valide », « accepte », « applique »).",
            SCHEMA,
            accept_proposal,
        ),
        LocalTool(
            REJECT_TOOL,
            "Rejette toute la proposition en attente dans la feuille de Symbolical (le bouton "
            "« Tout rejeter »), quand l'utilisateur dit « abandonne », « rejette » ou « refuse ».",
            SCHEMA,
            reject_proposal,
            risky=False,
        ),
    ]
