"""Tool servers added by pasting the JSON block of their documentation (pasted_servers.py)."""

import pytest

from aivoicecontrol.pasted_servers import PasteError, parse_servers

CLAUDE_DESKTOP = """{
  "mcpServers": {
    "filesystem": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"]},
    "github": {"command": "docker", "args": ["run", "-i", "ghcr.io/github/github-mcp-server"],
               "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": "ghp_x", "RETRIES": 3}}
  }
}"""


def test_the_forms_readmes_give():
    entries = parse_servers(CLAUDE_DESKTOP)
    assert entries == [
        {
            "name": "filesystem",
            "command": "npx",
            "args": ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"],
        },
        {
            "name": "github",
            "command": "docker",
            "args": ["run", "-i", "ghcr.io/github/github-mcp-server"],
            "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": "ghp_x", "RETRIES": "3"},
        },
    ]
    vscode = '{"servers": {"calc": {"type": "stdio", "command": "uvx", "args": ["calc-mcp"]}}}'
    assert parse_servers(vscode)[0]["name"] == "calc"
    fragment = '"gimp": {"command": "uvx", "args": ["gimp3-mcp"]},'  # copied without its braces
    assert parse_servers(fragment) == [{"name": "gimp", "command": "uvx", "args": ["gimp3-mcp"]}]
    alone = '{"command": "npx", "args": ["-y", "@scope/server-weather@1.2.0"]}'
    assert parse_servers(alone)[0]["name"] == "server-weather"
    assert parse_servers('{"mcpServers": {"Mon serveur!": {"command": "x"}}}')[0]["name"] == "Mon-serveur"
    disabled = '{"mcpServers": {"a": {"command": "x", "disabled": true}, "b": {"command": "y"}}}'
    assert [e["name"] for e in parse_servers(disabled)] == ["b"]


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("", "Collez d'abord"),
        ("pas du json", "pas un bloc JSON valide"),
        ('{"mcpServers": {"w": {"url": "https://example.com/mcp"}}}', "adresse (HTTP)"),
        ('{"servers": {"w": {"type": "http", "command": "x"}}}', "adresse (HTTP)"),
        ('{"mcpServers": {"w": {"args": ["x"]}}}', "« command »"),
        ('{"mcpServers": {"w": {"command": "x", "env": {"KEY": "${input:key}"}}}}', "valeur à remplir"),
        ('{"mcpServers": {"web": {"command": "x"}}}', "« web » est déjà pris"),
        ('{"mcpServers": {"a": {"command": "x"}, "a!": {"command": "y"}}}', "« a » est déjà pris"),
        ('{"mcpServers": {"w": {"command": "x", "args": "-y"}}}', "liste de textes"),
        ("[1, 2]", "objet JSON"),
    ],
)
def test_what_is_wrong_is_said(text, said):
    with pytest.raises(PasteError, match=said.replace("(", r"\(").replace(")", r"\)").replace("$", r"\$")):
        parse_servers(text, {"web"})
