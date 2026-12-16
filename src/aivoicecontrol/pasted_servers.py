"""Tool servers the user adds by pasting the JSON block a server's documentation gives.

The forms READMEs show: ``{"mcpServers": {"name": {"command": …, "args": […], "env": {…}}}}``
(Claude Desktop, Cursor…), ``{"servers": {…}}`` (VS Code), the inner ``"name": {…}`` alone, or
one server ``{"command": …}`` without a name. Servers run by a command (stdio), and those an
application runs, reached at an address (``"url"``, Streamable HTTP: ``"type": "http"``, with
``"headers"`` such as its token); not the older SSE transport nor WebSockets. What comes out is
a ``[[mcp.servers]]`` entry, started (or joined) only once the user trusts it (agent/trust.py).
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlsplit

from aivoicecontrol.agent.remote import url_problem

HTTP_TYPES = {"http", "streamable-http", "streamableHttp", "streamable_http"}
OTHER_REMOTE_TYPES = {"sse", "ws", "websocket"}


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
    """A name for a server pasted without one: its package (« @scope/server-x@1.2 » → server-x),
    or the host of its address."""
    if isinstance(entry.get("url"), str) and "command" not in entry:
        host = urlsplit(entry["url"]).hostname or "serveur"
        return "serveur-local" if host in ("localhost", "127.0.0.1", "::1") else host.split(".")[0]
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
        if not name:
            raise PasteError(f"« {raw_name} » : nom de serveur inutilisable, donnez-lui un nom en lettres.")
        if name in names:
            raise PasteError(f"Le nom « {name} » est déjà pris : changez-le dans le bloc collé.")
        kind = str(server.get("type", server.get("transport", "")))
        if kind in OTHER_REMOTE_TYPES:
            raise PasteError(
                f"« {raw_name} » utilise un transport (« {kind} ») que l'assistant ne prend pas en "
                "charge : seuls les serveurs lancés par une commande ou joints en HTTP le sont."
            )
        if "url" in server or kind in HTTP_TYPES:
            entries.append(_remote_entry(raw_name, name, server))
            names.add(name)
            continue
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
        names.add(name)
        entry: dict[str, Any] = {"name": name, "command": command.strip(), "args": args}
        if env:
            entry["env"] = env
        entries.append(entry)
    if not entries:
        raise PasteError("Aucun serveur à ajouter dans ce bloc.")
    return entries


def _remote_entry(raw_name: str, name: str, server: dict[str, Any]) -> dict[str, Any]:
    url = server.get("url")
    if not isinstance(url, str) or not url.strip():
        raise PasteError(f"« {raw_name} » : l'adresse du serveur (« url ») manque.")
    url = url.strip()
    headers = server.get("headers") or {}
    if not isinstance(headers, dict):
        raise PasteError(f"« {raw_name} » : « headers » doit être un objet (Nom : valeur).")
    headers = {str(k): str(v) for k, v in headers.items()}
    if any("${" in v or re.search(r"<[^>]+>", v) for v in [url, *headers.values()]):
        raise PasteError(
            f"« {raw_name} » contient une valeur à remplir (${{…}} ou <…>) : remplacez-la par la "
            "vraie valeur (son jeton d'accès, par exemple) avant de coller le bloc."
        )
    if problem := url_problem(url):
        raise PasteError(f"« {raw_name} » : {problem}")
    entry: dict[str, Any] = {"name": name, "url": url}
    if headers:
        entry["headers"] = headers
    return entry
