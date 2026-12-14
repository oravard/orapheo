"""Web tools: searches and addresses opened in the user's browser, the page read once loaded.

All the pages of one request of the user are shown in the same tab: the first opens a tab,
the next ones are typed in its address bar (ctrl+L, as the file manager in files.py), as long
as that tab is still the one shown in its window. A request that searches ten times used to
leave ten tabs behind.
"""

from __future__ import annotations

import asyncio
import os
import re
import time
from dataclasses import dataclass
from typing import Annotated
from urllib.parse import quote_plus

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from aivoicecontrol.agent.tools import REQUEST_META
from aivoicecontrol.desktop import keys as keyboard
from aivoicecontrol.desktop import wayland
from aivoicecontrol.mcp_servers._common import OPENS, buttons_only, desktop_settings, open_with_desktop

SEARCH_URL = os.environ.get("AIVC_SEARCH_URL", "https://duckduckgo.com/?q={query}")
PAGE_CHARS = 6000  # text of a page sent back (the agent cuts tool results at 8000)
FOCUS_WAIT_S = 1.0

server = MCPServer("web", log_level="WARNING")  # expected tool errors are not logged


@dataclass
class Tab:
    """The tab the pages of a request are shown in."""

    request: str
    window: str  # compositor identifier of the browser window
    title: str  # its title when last read: the tab is still shown while it is unchanged


_tab: Tab | None = None


def search_url(query: str) -> str:
    return SEARCH_URL.replace("{query}", quote_plus(query))


_SCHEME = re.compile(r"^https?://", re.IGNORECASE)
_BARE = re.compile(r"^(www\.)?[\w-]+(\.[\w-]+)*\.[a-z]{2,}(/\S*)?$", re.IGNORECASE)  # mwm.ai/fr/apps


def as_url(text: str) -> str | None:
    """``text`` as a web address (``https://`` added to a bare domain), None if it is not one."""
    text = text.strip()
    if " " in text:
        return None
    if _SCHEME.match(text):
        return text
    if _BARE.match(text):
        return "https://" + text
    return None


def _request(ctx: Context | None) -> str | None:
    try:
        meta = ctx.request_context.meta if ctx is not None else None
    except (AttributeError, ValueError):
        return None
    return (meta or {}).get(REQUEST_META)


def _window_by_id(window_id: str) -> wayland.Window | None:
    return next((w for w in wayland.list_windows() if w.id == window_id), None)


def navigate(tab: Tab, url: str, *, focus_wait_s: float = FOCUS_WAIT_S) -> bool:
    """Show ``url`` in ``tab``: its window brought to the front and checked, then the address
    typed in its address bar. False, nothing typed, when the tab is no longer the one shown
    (window closed, the user went to another tab or page) or the window does not come to the
    front: the keys must never reach another window."""
    if not keyboard.available():
        return False
    try:
        window = _window_by_id(tab.window)
        if window is None or window.title != tab.title:
            return False
        if not window.active:
            wayland.activate(window.id)
            deadline = time.monotonic() + focus_wait_s
            while (window := _window_by_id(tab.window)) is not None and not window.active:
                if time.monotonic() >= deadline:
                    return False
                time.sleep(0.05)
        if window is None or not window.active or window.title != tab.title:
            return False
        keyboard.press("ctrl+l")
        time.sleep(0.2)  # the address bar takes the focus, its text selected
        # On a results page of its own search engine, Firefox keeps the words searched in the
        # address bar, in that engine's « search mode » (its icon shown): an address typed
        # there went to the engine as a search (seen with DuckDuckGo, Firefox 160). The first
        # BackSpace empties the bar, the second leaves that mode (nothing otherwise).
        keyboard.press("BackSpace")
        keyboard.press("BackSpace")
        keyboard.type_text(url)
        time.sleep(0.1)
        keyboard.press("Delete")  # an address completed by the browser beyond what was typed
        keyboard.press("Return")
    except (wayland.WindowsUnavailable, RuntimeError, OSError, ValueError):
        return False
    return True


async def show(url: str, request: str | None, words: list[str] | None = None) -> tuple[bool, str | None]:
    """Show ``url`` in the request's tab, or a new one. Returns (tab reused, page text): no
    text when window reading is off or the page could not be read. ``words``: those the
    title of the page will hold (a search), else any new title of the window."""
    global _tab
    from aivoicecontrol.desktop.page import read_page, title_has

    tab = _tab if request is not None and _tab is not None and _tab.request == request else None
    try:
        before = {(w.id, w.title) for w in wayland.list_windows()}
    except (wayland.WindowsUnavailable, OSError):
        before = None
    if tab is not None and not await asyncio.to_thread(navigate, tab, url):
        tab = None
    if tab is None:
        open_with_desktop(url)
    if not desktop_settings().read_windows or before is None:
        return tab is not None, None

    def choose(window: wayland.Window) -> bool:
        if tab is not None and window.id != tab.window:
            return False
        if words:
            return title_has(window.title, words)
        if tab is not None:
            return window.title != tab.title
        return window.active and (window.id, window.title) not in before

    read = await read_page(choose, max_chars=PAGE_CHARS, controls_only=buttons_only)
    if read is not None and request is not None:
        _tab = Tab(request, read.window, read.title)
    return tab is not None, read.text if read else None


def _shown(what: str, reused: bool) -> str:
    return f"{what} ouverte dans le navigateur ({'même onglet' if reused else 'nouvel onglet'})."


async def _open_address(url: str, ctx: Context | None) -> str:
    from aivoicecontrol.userdirs import mask_private

    reused, text = await show(url, _request(ctx))
    opened = _shown(f"Page {url}", reused)
    if not desktop_settings().read_windows:
        return opened
    if not text:
        return f"{opened} Page non lue (navigateur non lisible ou lent) : la lire avec read_window."
    return (
        f"{opened} Pour y cliquer ou saisir : d'abord read_window sur le navigateur, qui donne les "
        f"numéros des éléments pour act. Contenu :\n{mask_private(text)}"
    )


@server.tool(annotations=OPENS)
async def web_search(
    query: Annotated[str, Field(description="Termes de la recherche")], ctx: Context = None
) -> str:
    """Lancer une recherche web dans le navigateur de l'utilisateur. La page s'affiche à l'écran \
et son texte est renvoyé une fois chargée (résultats, extraits, encadrés comme la météo). Pour \
ouvrir un lien trouvé, utiliser open_url."""
    from aivoicecontrol.desktop.page import search_words
    from aivoicecontrol.userdirs import mask_private

    query = query.strip()
    if not query:
        raise ToolError("recherche vide")
    if (url := as_url(query)) is not None:  # an address given as a search: opened as such
        return await _open_address(url, ctx)
    reused, text = await show(search_url(query), _request(ctx), search_words(query))
    opened = _shown(f"Recherche « {query} »", reused)
    if not desktop_settings().read_windows:
        return opened
    if not text:
        return (
            f"{opened} Page de résultats non lue (navigateur non lisible ou lent) : la lire avec read_window."
        )
    return f"{opened} Page de résultats :\n{mask_private(text)}"


@server.tool(annotations=OPENS)
async def open_url(
    url: Annotated[str, Field(description="Adresse de la page, ex. https://fr.wikipedia.org/wiki/Brest")],
    ctx: Context = None,
) -> str:
    """Ouvrir une page web (un lien d'une page de résultats, une adresse donnée) dans le \
navigateur de l'utilisateur et renvoyer son texte une fois chargée. Les pages d'une même \
demande s'ouvrent dans le même onglet."""
    address = as_url(url)
    if address is None:
        raise ToolError(f"adresse web invalide : {url!r} (pour chercher des mots, utiliser web_search)")
    return await _open_address(address, ctx)


if __name__ == "__main__":
    server.run()
