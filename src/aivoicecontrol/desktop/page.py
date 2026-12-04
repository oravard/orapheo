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

from aivoicecontrol.desktop import wayland
from aivoicecontrol.desktop.atspi import SHOWING, Accessibility, AccessibilityUnavailable, Node
from aivoicecontrol.desktop.tree import render
from aivoicecontrol.userdirs import normalize

LOAD_WAIT_S = 8.0  # for the window, then for the page to stop changing
POLL_S = 0.4


def page_text(document: Node, max_chars: int) -> str:
    """The page as plain text, without the element numbers (they would mean nothing here)."""
    text = render(document, max_chars=max_chars).text
    lines = []
    for line in text.splitlines():
        line = re.sub(r"^(\s*)\[\d+\] ", r"\1", line)
        line = re.sub(r"\[\d+ ([^\]]*)\]", r"\1", line)
        if not line.lstrip().startswith("(partie "):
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


def _matches(title: str, words: list[str]) -> bool:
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
    words = [w for w in re.findall(r"\w+", normalize(query)) if len(w) > 2][:4]
    deadline = clock() + wait_s
    window = None
    while window is None and clock() < deadline:
        try:
            windows = wayland.list_windows()
        except (wayland.WindowsUnavailable, OSError):
            return None
        window = next((w for w in windows if _matches(w.title, words)), None)
        if window is None:
            await asyncio.sleep(POLL_S)
    if window is None:
        return None
    try:
        async with Accessibility() as a11y:
            published = await a11y.windows()
            title = " ".join(window.title.split())
            found = next((p for p in published if p.title and " ".join(p.title.split()) == title), None)
            if found is None:
                return None
            previous = ""
            while True:  # until the page stops changing (results come after the title)
                document = _shown_document(await a11y.tree(found.ref))
                text = page_text(document, max_chars) if document else ""
                if (text and text == previous) or clock() >= deadline:
                    return text or None
                previous = text
                await asyncio.sleep(POLL_S)
    except AccessibilityUnavailable:
        return None
