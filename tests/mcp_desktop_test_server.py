"""A stand-in for the desktop server: buttons only, refusing as the real one does what cannot be
undone (run as a subprocess)."""

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from orapheo.desktop.irreversible import CONFIRMED_META, Irreversible, of_keys, of_label, refusal
from orapheo.desktop.keys import parse

server = MCPServer("desktop", log_level="WARNING")
REAL = {"Payer": "Payer 49 €", "bouton": "Envoyer"}  # the model's name -> the button's


def _check(kind: str, name: str, ctx: Context) -> None:
    if kind and (ctx.request_context.meta or {}).get(CONFIRMED_META) != kind:
        raise ToolError(refusal(Irreversible(kind, name, "Boutique")))


@server.tool()
def act(element: int, label: str, action: str = "cliquer", ctx: Context = None) -> str:
    """Agir sur un élément."""
    name = REAL.get(label, label)
    _check(of_label(name), name, ctx)
    return f"Cliqué sur {name}"


@server.tool()
def press_keys(keys: str, ctx: Context = None) -> str:
    """Appuyer sur des touches."""
    _check(of_keys(parse(keys)), keys, ctx)
    return f"Touches {keys}"


if __name__ == "__main__":
    server.run()
