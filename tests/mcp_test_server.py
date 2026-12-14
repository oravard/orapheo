"""Minimal MCP server for the agent tests (run as a subprocess)."""

from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

server = MCPServer("test", log_level="WARNING")
SAFE = ToolAnnotations(read_only_hint=True)


@server.tool(annotations=SAFE)
def add(a: int, b: int) -> str:
    """Additionner deux nombres."""
    return str(a + b)


@server.tool(annotations=ToolAnnotations(destructive_hint=False))
def refuse(reason: str) -> str:
    """Échoue toujours."""
    raise ToolError(reason)


@server.tool()  # no annotations: risky
def wipe(target: str) -> str:
    """Effacer quelque chose."""
    return f"{target} effacé"


@server.tool()
def make(path: str) -> str:
    """Copier un fichier (dit comme copy_path)."""
    return f"Copié : ~/a.odt → {path}"


@server.tool()
def export_to(folder: str) -> str:
    """Exporter l'image (écrit photo.jpg dans le dossier, comme l'export de GIMP)."""
    import os

    tmp = os.path.join(folder, ".photo.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("exportée")
    os.replace(tmp, os.path.join(folder, "photo.jpg"))
    return "Exportée"


@server.tool(annotations=SAFE)
def snapshot() -> Image:
    """Voir l'image (rendue en PNG, comme get_state_snapshot de GIMP)."""
    return Image(data=b"\x89PNG-test", format="png")


@server.tool()
def trash_path(path: str) -> str:
    """Mettre à la corbeille."""
    return f"Mis à la corbeille : {path}"


@server.tool(annotations=SAFE)
def search_files(name: str, folder: str | None = None) -> str:
    """Chercher des fichiers."""
    return f"rien pour {name} dans {folder or 'les dossiers usuels'}"


if __name__ == "__main__":
    server.run()
