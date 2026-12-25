"""Numbers shown on what can be clicked in the window in front (« montre les numéros », then
« clique 12 »): which elements get one, and where they are on the screen.

An application gives the place of its elements in its window (AT-SPI ``GetExtents``), the desktop
the place of the window (``Window.frame``): neither knows the whole. The window's shadow and its
title bar, counted by some and not by others, are worked out here (tried on 25 December 2026
under KDE, GNOME and COSMIC, with Firefox, VSCodium, LibreOffice, GTK 4 and Qt).

The picture is drawn by another program (desktop/overlay.py).
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from dataclasses import dataclass, field

from orapheo.desktop.atspi import (
    EDITABLE,
    EDITABLE_TEXT,
    ENABLED,
    SENSITIVE,
    SHOWING,
    Accessibility,
    Node,
    Ref,
)
from orapheo.desktop.tree import INTERACTIVE

log = logging.getLogger(__name__)

Box = tuple[float, float, float, float]  # x, y, width, height

MAX_BADGES = 400
# Numbered only when something can be done with them: a page's bullet points are list items
CONTAINERS = {"list item", "tree item", "text", "column header"}
NOT_NUMBERED = {"table cell", "row header"}  # a spreadsheet has thousands
# Chromium's, on nearly everything: its parent's click, the right-click menu
NO_ACTION = {"", "clickancestor", "showcontextmenu"}
# What is inside them does the same: a button's own text, a link's image
WHOLE = {"push button", "button", "link", "menu item", "check menu item", "radio menu item", "check box",
         "radio button", "switch", "toggle button"}  # fmt: skip
ROWS = {"list item", "tree item", "menu item", "check menu item", "radio menu item"}  # touching each other
MIN_SIDE = 4  # smaller on screen: hidden, or a line
SAME_PLACE = 6  # an element and the only one it holds
UNKNOWN: Box = (-1, -1, -1, -1)  # Firefox, the first time, for a page's content
UNKNOWN_WAIT_S, UNKNOWN_TRIES = 0.1, 10
MAX_OUTER_NODES = 300


@dataclass
class Badge:
    number: int
    node: Node
    box: Box  # on the screen, what is visible of it


def editable(node: Node) -> bool:
    return node.has(EDITABLE) or EDITABLE_TEXT in node.interfaces


def wanted(root: Node) -> list[Node]:
    """What can be clicked or typed in, in reading order, on screen as far as its states tell."""
    found = []

    def visit(node: Node) -> None:
        if node.role in INTERACTIVE and node.role not in NOT_NUMBERED and node.has(SHOWING):
            usable = node.has(SENSITIVE) or node.has(ENABLED)
            does = editable(node) or any(a.casefold() not in NO_ACTION for a in node.actions)
            # Qt gives its list items no action: they take the focus
            if usable and (does or node.role not in CONTAINERS or _own_list(node)):
                found.append(node)
                if node.role in WHOLE:
                    return
        for child in node.children:
            if child.shown:
                visit(child)

    visit(root)
    return found


def _own_list(node: Node) -> bool:
    return node.role in ("list item", "tree item") and not node.in_document


async def extents(a11y: Accessibility, nodes: list[Node]) -> list[Box | None]:
    """Where they are in their window; None for one that does not say."""
    boxes: list[Box | None] = list(await asyncio.gather(*(a11y.extents(n.ref) for n in nodes)))
    for _ in range(UNKNOWN_TRIES):
        again = [i for i, box in enumerate(boxes) if box == UNKNOWN]
        if not again:
            break
        await asyncio.sleep(UNKNOWN_WAIT_S)
        asked = await asyncio.gather(*(a11y.extents(nodes[i].ref) for i in again))
        for i, box in zip(again, asked, strict=True):
            boxes[i] = box
    return [box if box and box != UNKNOWN and box[2] > 0 and box[3] > 0 else None for box in boxes]


async def origin(a11y: Accessibility, root: Node, frame: Box) -> tuple[float, float]:
    """What to add to the places given by the application to have them on the screen."""
    (own,) = await extents(a11y, [root])
    if own is None:
        return frame[0], frame[1]
    if own[2] > frame[2] + 2 or own[3] > frame[3] + 2:
        # its shadow counted without saying so (Chromium): the element of the visible size
        outer = _outer(root)
        for box in await extents(a11y, outer):
            if box and abs(box[2] - frame[2]) <= 2 and abs(box[3] - frame[3]) <= 2:
                return frame[0] - box[0], frame[1] - box[1]
    # a title bar and borders added by the desktop: the content is centered, at the bottom
    side = max((frame[2] - own[2]) / 2, 0)
    top = max(frame[3] - own[3] - side, 0)
    return frame[0] + side - own[0], frame[1] + top - own[1]


def _outer(root: Node) -> list[Node]:
    """The containers of the window, the outermost first, not the page's content."""
    level, found = root.children, []
    while level and len(found) < MAX_OUTER_NODES:
        found += level
        level = [c for n in level for c in n.children if not c.in_document]
    return found[:MAX_OUTER_NODES]


def visible(box: Box, frame: Box) -> Box | None:
    left, top = max(box[0], frame[0]), max(box[1], frame[1])
    right = min(box[0] + box[2], frame[0] + frame[2])
    bottom = min(box[1] + box[3], frame[1] + frame[3])
    if right - left < MIN_SIDE or bottom - top < MIN_SIDE:
        return None
    return left, top, right - left, bottom - top


def number(nodes: list[Node], boxes: list[Box | None], base: tuple[float, float], frame: Box) -> list[Badge]:
    """A number from 1 for each element seen in the window; one for two at the same place."""
    seen: list[tuple[Node, Box]] = []
    taken: set[tuple[int, int, int, int]] = set()
    for node, box in zip(nodes, boxes, strict=True):
        if box is None:
            continue
        shown = visible((box[0] + base[0], box[1] + base[1], box[2], box[3]), frame)
        if shown is None:
            continue
        cell = tuple(round(v / SAME_PLACE) for v in shown)
        if cell in taken:
            continue
        taken.add(cell)
        seen.append((node, shown))
    # Firefox has two « Fermer », one within the other
    named = {(n.role, n.name): [] for n, _ in seen if n.name}
    for node, box in seen:
        if node.name:
            named[node.role, node.name].append(box)
    kept = [
        (n, b) for n, b in seen if not any(o != b and _within(b, o) for o in named.get((n.role, n.name), ()))
    ]
    return [Badge(i, node, box) for i, (node, box) in enumerate(kept[:MAX_BADGES], 1)]


def _within(box: Box, other: Box) -> bool:
    return visible(box, other) == box


async def badges_of(a11y: Accessibility, root: Node, frame: Box) -> list[Badge]:
    nodes = wanted(root)
    boxes, base = await asyncio.gather(extents(a11y, nodes), origin(a11y, root, frame))
    return number(nodes, boxes, base, frame)


# --- where the numbers are written ------------------------------------------------------------

DIGIT_WIDTH, PADDING, HEIGHT = 7, 7, 15


def is_row(badge: Badge) -> bool:
    return badge.node.role in ROWS and badge.box[2] > 3 * badge.box[3]


def arrange(badges: list[tuple[int, Box, bool]]) -> list[tuple[int, int, int, int, int]]:
    """(number, x, y, width, height) of each label: astride the corner of its element, to leave
    its icon or its text readable, moved to another corner rather than over another label. The
    third value: a row of a list, labelled at its middle (its corner is the next row's too)."""
    placed: list[tuple[int, int, int, int, int]] = []
    for figure, (x, y, width, height), row in badges:
        w, h = PADDING + DIGIT_WIDTH * len(str(figure)), HEIGHT
        left, top = x - w / 2, y - h / 2
        right, bottom = x + width - w / 2, y + height - h / 2
        middle = y + height / 2 - h / 2
        heights = (middle, top, bottom) if row else (top, bottom, middle)
        corners = [(a, b) for b in heights for a in (left, right)]
        spots = [(max(round(a), 0), max(round(b), 0)) for a, b in corners]
        free = next(
            (s for s in spots if not any(_over(s[0], s[1], w, h, *p[1:]) for p in placed)),
            spots[0],
        )
        placed.append((figure, *free, w, h))
    return placed


def _over(x: int, y: int, w: int, h: int, x2: int, y2: int, w2: int, h2: int) -> bool:
    return x < x2 + w2 and x2 < x + w and y < y2 + h2 and y2 < y + h


# --- the program drawing them -----------------------------------------------------------------

START_S = 8.0


class OverlayUnavailable(RuntimeError):
    """The numbers cannot be drawn on this desktop."""


@dataclass
class Overlay:
    """The numbers on the screen, as long as the program drawing them runs: it stops when its
    input closes, so with the assistant too."""

    command: list[str] = field(default_factory=lambda: [sys.executable, "-m", "orapheo.desktop.overlay"])
    process: asyncio.subprocess.Process | None = None

    async def show(self, badges: list[Badge]) -> None:
        pipe = asyncio.subprocess.PIPE
        self.process = process = await asyncio.create_subprocess_exec(
            *self.command, stdin=pipe, stdout=pipe, stderr=pipe
        )
        labels = arrange([(b.number, b.box, is_row(b)) for b in badges])
        said, problem = b"", ""
        try:
            process.stdin.write(json.dumps(labels).encode() + b"\n")
            await process.stdin.drain()
            said = await asyncio.wait_for(process.stdout.readline(), START_S)
        except (TimeoutError, OSError) as exc:
            problem = repr(exc)
        if said.strip() == b"shown":
            return
        self.hide()  # it stops, and what it wrote can be read to the end
        try:
            errors = (await asyncio.wait_for(process.stderr.read(), 2.0)).decode(errors="replace")
        except TimeoutError:
            errors = ""
            process.kill()
        log.warning("Numbers not drawn: %s %s", problem, errors[-1000:])
        if "xcb-cursor" in errors and "could not connect" not in errors:  # Qt always names it
            raise OverlayUnavailable("il manque la bibliothèque libxcb-cursor (paquet xcb-util-cursor)")
        raise OverlayUnavailable("dessin par-dessus les fenêtres impossible sur ce bureau")

    def hide(self) -> None:
        process, self.process = self.process, None
        if process is not None and process.returncode is None:
            process.stdin.close()


async def moved(a11y: Accessibility, refs: list[Ref], before: list[Box | None]) -> bool:
    """The window scrolled, or shows something else: a good part of these elements is elsewhere."""
    now = await asyncio.gather(*(a11y.extents(ref) for ref in refs))
    changed = sum(a != b for a, b in zip(now, before, strict=True))
    return changed * 4 > len(refs)
