"""Web tools: searches opened in the user's browser, their results read on the page."""

from __future__ import annotations

import os
from typing import Annotated
from urllib.parse import quote_plus

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from aivoicecontrol.mcp_servers._common import OPENS, desktop_settings, open_with_desktop

SEARCH_URL = os.environ.get("AIVC_SEARCH_URL", "https://duckduckgo.com/?q={query}")

server = MCPServer("web", log_level="WARNING")  # expected tool errors are not logged


def search_url(query: str) -> str:
    return SEARCH_URL.replace("{query}", quote_plus(query))


@server.tool(annotations=OPENS)
async def web_search(query: Annotated[str, Field(description="Termes de la recherche")]) -> str:
    """Lancer une recherche web dans le navigateur de l'utilisateur. La page s'affiche à l'écran \
et son texte est renvoyé une fois chargée (résultats, extraits, encadrés comme la météo)."""
    query = query.strip()
    if not query:
        raise ToolError("recherche vide")
    open_with_desktop(search_url(query))
    opened = f"Recherche « {query} » ouverte dans le navigateur."
    if not desktop_settings().read_windows:
        return opened
    from aivoicecontrol.desktop.page import read_search_page
    from aivoicecontrol.userdirs import mask_private

    text = await read_search_page(query)
    if not text:
        return (
            f"{opened} Page de résultats non lue (navigateur non lisible ou lent) : la lire avec read_window."
        )
    return f"{opened} Page de résultats :\n{mask_private(text)}"


if __name__ == "__main__":
    server.run()
