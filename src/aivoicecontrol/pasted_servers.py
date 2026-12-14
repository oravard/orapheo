"""Tool servers the user adds by pasting the JSON block a server's documentation gives.

The forms READMEs show: ``{"mcpServers": {"name": {"command": …, "args": […], "env": {…}}}}``
(Claude Desktop, Cursor…), ``{"servers": {…}}`` (VS Code), the inner ``"name": {…}`` alone, or
one server ``{"command": …}`` without a name. Only servers run by a command (stdio) are taken:
those reached at an address (HTTP) are not supported yet. What comes out is a ``[[mcp.servers]]``
entry, started only once the user trusts it (agent/trust.py).
"""

from __future__ import annotations

import json
import re
from typing import Any

REMOTE_TYPES = {"http", "sse", "streamable-http", "streamableHttp", "ws", "websocket"}


class PasteError(ValueError):
    """Said to the user as it is."""


def _load(text: str) -> Any:
    text = text.strip().rstrip(",")
    if not text:
        raise PasteError("Collez d'abord le bloc JSON du serveur.")
    try:
        return json.loads(text)
    except ValueError as first:
        try:  # « "name": { … } » copied without its braces
            return json.loads("{" + text + "}")
        except ValueError:
            raise PasteError(f"Ce n'est pas un bloc JSON valide : {first}") from None


def _name_from(entry: dict[str, Any]) -> str:
    """A name for a server pasted without one: its package (« @scope/server-x@1.2 » → server-x)."""
    for arg in reversed([a for a in entry.get("args", []) if isinstance(a, str)]):
        if not arg.startswith("-") and re.search(r"[A-Za-z]", arg):
            arg = arg.rsplit("/", 1)[-1]
            return re.split(r"@|==|>=", arg)[0] or "serveur"
    command = str(entry.get("command", "serveur"))
    return re.split(r"[\\/]", command)[-1].removesuffix(".exe") or "serveur"


def clean_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "-", name).strip("-")[:40]


def _servers(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise PasteError("Le bloc doit être un objet JSON ({ … }).")
    for key in ("mcpServers", "servers", "mcp_servers"):
        if isinstance(data.get(key), dict):
            return data[key]
    if isinstance(data.get("mcp"), dict) and isinstance(data["mcp"].get("servers"), dict):
        return data["mcp"]["servers"]  # VS Code's settings.json
    if "command" in data or "url" in data:
        return {_name_from(data): data}
    if data and all(isinstance(v, dict) for v in data.values()):
        return data
    raise PasteError("Aucun serveur trouvé : le bloc attendu contient « mcpServers » ou « command ».")


def _texts(value: Any, what: str, name: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, (str, int, float)) for v in value):
        raise PasteError(f"« {name} » : {what} doit être une liste de textes.")
    return [str(v) for v in value]


def parse_servers(text: str, taken: set[str] = frozenset()) -> list[dict[str, Any]]:  # type: ignore[assignment]
    """The ``[[mcp.servers]]`` entries of a pasted block. PasteError says what is wrong.
    ``taken``: names already used (our servers, those added, the catalog's)."""
    entries = []
    names = set(taken)
    for raw_name, server in _servers(_load(text)).items():
        name = clean_name(str(raw_name))
        if not isinstance(server, dict):
            raise PasteError(f"« {raw_name} » : un objet JSON est attendu.")
        if server.get("disabled") is True:
            continue
        if "url" in server or str(server.get("type", "")) in REMOTE_TYPES:
            raise PasteError(
                f"« {raw_name} » est un serveur joint par une adresse (HTTP) : pas encore pris en "
                "charge, seuls les serveurs lancés par une commande le sont."
            )
        command = server.get("command")
        if not isinstance(command, str) or not command.strip():
            raise PasteError(f"« {raw_name} » : la commande qui lance le serveur (« command ») manque.")
        args = _texts(server.get("args", []), "« args »", raw_name)
        env = server.get("env") or {}
        if not isinstance(env, dict):
            raise PasteError(f"« {raw_name} » : « env » doit être un objet (NOM : valeur).")
        env = {str(k): str(v) for k, v in env.items()}
        if any("${" in v for v in [command, *args, *env.values()]):
            raise PasteError(
                f"« {raw_name} » contient une valeur à remplir (${{…}}) : remplacez-la par la vraie "
                "valeur (une clé, un chemin) avant de coller le bloc."
            )
        if not name:
            raise PasteError(f"« {raw_name} » : nom de serveur inutilisable, donnez-lui un nom en lettres.")
        if name in names:
            raise PasteError(f"Le nom « {name} » est déjà pris : changez-le dans le bloc collé.")
        names.add(name)
        entry: dict[str, Any] = {"name": name, "command": command.strip(), "args": args}
        if env:
            entry["env"] = env
        entries.append(entry)
    if not entries:
        raise PasteError("Aucun serveur à ajouter dans ce bloc.")
    return entries
