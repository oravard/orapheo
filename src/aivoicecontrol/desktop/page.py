"""The page a browser shows, read once it has loaded (results of a web search).

The browser window is found through the compositor (its title holds the search), then the
page currently shown — the one web document on screen, not the other tabs — is read through
the accessibility tree and written as plain text.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable
from dataclasses import dataclass

from aivoicecontrol.desktop import wayland
from aivoicecontrol.desktop.atspi import SHOWING, Accessibility, AccessibilityUnavailable, Node
from aivoicecontrol.desktop.tree import render
from aivoicecontrol.userdirs import normalize

LOAD_WAIT_S = 8.0  # for the window, then for the page to stop changing
POLL_S = 0.4


def page_text(document: Node, max_chars: int, controls_only: bool = False) -> str:
    """The page as plain text, without the element numbers (they would mean nothing here).
    ``controls_only``: only its buttons, links and fields (tree.render)."""
    text = render(document, max_chars=max_chars, controls_only=controls_only).text
    lines = []
    for line in text.splitlines():
        line = re.sub(r"^(\s*)\[\d+\] ", r"\1", line)
        line = re.sub(r"\[\d+ ([^\]]*)\]", r"\1", line)
        if line.lstrip().startswith("(partie "):  # a long page: its first part only
            if "suite" in line:
                lines.append("(début de la page seulement : la suite avec read_window, part=2)")
            continue
        lines.append(line)
    return "\n".join(lines)


def _shown_document(node: Node) -> Node | None:
    """The web document on screen (the tab shown): breadth first, not the hidden tabs."""
    level = [node]
    while level:
        for n in level:
            if n.role in ("document web", "document frame") and n.has(SHOWING):
                return n
        level = [c for n in level for c in n.children]
    return None


@dataclass
class PageRead:
    text: str
    window: str  # the compositor's identifier of the browser window
    title: str  # its title once the page loaded: the tab shown


async def read_page(
    choose: Callable[[wayland.Window], bool],
    *,
    max_chars: int = 5000,
    wait_s: float = LOAD_WAIT_S,
    clock: Callable[[], float] = time.monotonic,
    controls_only: Callable[[str], bool] = lambda title: False,
) -> PageRead | None:
    """The page shown in the first browser window ``choose`` accepts, read once it stops
    changing (title and text), or None: no such window in ``wait_s``, browser not readable,
    other desktop. The window is looked up again at each try: its title changes as it loads.
    ``controls_only(title)``: a page read only for its buttons, links and fields."""
    deadline = clock() + wait_s
    previous: tuple[str, str] | None = None
    try:
        async with Accessibility() as a11y:
            while True:
                try:
                    windows = wayland.list_windows()
                except (wayland.WindowsUnavailable, OSError):
                    return None
                window = next((w for w in windows if choose(w)), None)
                read = None
                if window is not None:
                    title = " ".join(window.title.split())
                    published = await a11y.windows()
                    found = next(
                        (p for p in published if p.title and " ".join(p.title.split()) == title), None
                    )
                    if found is not None:
                        document = _shown_document(await a11y.tree(found.ref))
                        read = PageRead(
                            page_text(document, max_chars, controls_only(window.title)) if document else "",
                            window.id,
                            window.title,
                        )
                if read is not None and read.text and (read.title, read.text) == previous:
                    return read
                if clock() >= deadline:
                    return read if read is not None and read.text else None
                previous = (read.title, read.text) if read is not None else None
                await asyncio.sleep(POLL_S)
    except AccessibilityUnavailable:
        return None


def search_words(query: str) -> list[str]:
    """Words of a search found in the title of its results page."""
    return [w for w in re.findall(r"\w+", normalize(query)) if len(w) > 2][:4]


def title_has(title: str, words: list[str]) -> bool:
    folded = normalize(title)
    return all(w in folded for w in words)


async def read_search_page(
    query: str,
    *,
    max_chars: int = 5000,
    wait_s: float = LOAD_WAIT_S,
    clock: Callable[[], float] = time.monotonic,
) -> str | None:
    """Text of the results page of ``query`` once loaded, or None (window not found, browser
    not readable, other desktop)."""
    words = search_words(query)
    read = await read_page(
        lambda w: title_has(w.title, words), max_chars=max_chars, wait_s=wait_s, clock=clock
    )
    return read.text if read else None
