"""Minimal MCP server for the agent tests (run as a subprocess)."""

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

server = MCPServer("test")


@server.tool()
def add(a: int, b: int) -> str:
    """Additionner deux nombres."""
    return str(a + b)


@server.tool()
def refuse(reason: str) -> str:
    """Échoue toujours."""
    raise ToolError(reason)


if __name__ == "__main__":
    server.run()
