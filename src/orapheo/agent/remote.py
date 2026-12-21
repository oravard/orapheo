"""Tool servers reached at an address (MCP Streamable HTTP), run by an application.

Some applications serve their tools themselves, inside their own process: LibreOffice with the
Nelson extension (``http://localhost:8766/mcp``). Such a server exists only while the
application runs, so it is joined when a tool is called, and joined again after the
application was closed and opened again.

The connection is held by a task of its own (``Link``): when the server goes away, the SDK
cancels the task that opened the connection, which must never be the assistant's.

A server run by a command can be joined the same way, at its first call, when it can start only
once its application runs: MailCraft's bridge stops at once without a window listening
(mailcraft.py), its tools are offered from what it listed as tried (``ServerSpec.known_tools``).

What a server last listed (its tools, what it says of their use) is kept, merged with what it
listed before (``remember``): its tools are offered even when the application is not open when
the assistant starts, and a server that lists only the tools of the document in front (Nelson:
Writer's or Calc's) does not seem to change its tools at each document.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from orapheo.appdirs import state_dir

if TYPE_CHECKING:
    from orapheo.agent.tools import ServerSpec

log = logging.getLogger(__name__)

CONNECT_TIMEOUT_S = 5.0
CLOSE_TIMEOUT_S = 3.0
LOST_WAIT_S = 0.5  # for the connection's task to see it broke
LOCAL_HOSTS = {"localhost"}


class LinkError(RuntimeError):
    """The server could not be joined: said to the model as it is."""


def url_problem(url: str) -> str:
    """Why an address is not taken ("" when it is): http on this computer only (a token sent in
    clear over the network could be read), https anywhere."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return f"adresse illisible : {url}"
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return f"adresse http:// ou https:// attendue : {url}"
    if parts.scheme == "http" and not is_local(parts.hostname):
        return f"une adresse http:// doit être sur cet ordinateur (localhost), sinon https:// : {url}"
    return ""


def is_local(host: str) -> bool:
    if host.lower() in LOCAL_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


# --- what a server listed ---------------------------------------------------------------


@dataclass
class Listed:
    """A tool as a server lists it (the attributes of the SDK's own ``Tool`` used here)."""

    name: str
    description: str
    input_schema: dict[str, Any]
    annotations: Any = None


def _cache_file(name: str, folder: Path | None = None) -> Path:
    return (folder or state_dir() / "servers") / f"{re.sub(r'[^A-Za-z0-9_-]', '_', name)}.json"


def _annotations(data: dict[str, Any] | None) -> Any:
    if not data:
        return None
    from mcp.types import ToolAnnotations

    return ToolAnnotations(read_only_hint=data.get("read_only"), destructive_hint=data.get("destructive"))


def _as_record(tool: Any) -> dict[str, Any]:
    annotations = getattr(tool, "annotations", None)
    record: dict[str, Any] = {
        "description": tool.description or "",
        "input_schema": dict(tool.input_schema),
    }
    if annotations is not None:
        record["annotations"] = {
            "read_only": annotations.read_only_hint,
            "destructive": annotations.destructive_hint,
        }
    return record


def _known(spec: ServerSpec, folder: Path | None = None) -> dict[str, Any] | None:
    """What the server listed until now at this same address, completed by what it lists as
    tried (``spec.known_tools``, shipped with the assistant: offered before it was ever joined;
    a server listing only the tools of the document in front, Nelson, has not shown them all)."""
    listed: dict[str, Any] | None = None
    with contextlib.suppress(OSError, ValueError):
        data = json.loads(_cache_file(spec.name, folder).read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("url") == spec.url and isinstance(data.get("tools"), dict):
            listed = data
    shipped = _shipped(spec)
    if listed is None or shipped is None:
        return listed or shipped
    return {**listed, "tools": {**shipped["tools"], **listed["tools"]}}


def _shipped(spec: ServerSpec) -> dict[str, Any] | None:
    """What the server lists as tried (``spec.known_tools``, shipped with the assistant)."""
    if spec.known_tools is None:
        return None
    with contextlib.suppress(OSError, ValueError):
        data = json.loads(spec.known_tools.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("tools"), dict):
            return data
    return None


def _listed(data: dict[str, Any]) -> list[Listed]:
    return [
        Listed(
            name,
            str(t.get("description", "")),
            dict(t.get("input_schema") or {}),
            _annotations(t.get("annotations")),
        )
        for name, t in data["tools"].items()
        if isinstance(t, dict)
    ]


def shipped(spec: ServerSpec) -> list[Listed]:
    """The tools of the server as tried, shipped with the assistant (none if not)."""
    data = _shipped(spec)
    return _listed(data) if data is not None else []


def cached(spec: ServerSpec, folder: Path | None = None) -> tuple[list[Listed], str] | None:
    """What the server listed until now (or as tried, ``_known``)."""
    data = _known(spec, folder)
    if data is None:
        return None
    return _listed(data), str(data.get("instructions", ""))


def remember(
    spec: ServerSpec, tools: list[Any], instructions: str, folder: Path | None = None
) -> tuple[list[Listed], str]:
    """``tools`` merged into what the server listed before (a tool listed again replaces its
    former description), kept; the merged listing returned."""
    path = _cache_file(spec.name, folder)
    known: dict[str, Any] = {}
    if (data := _known(spec, folder)) is not None:
        known = dict(data["tools"])
        instructions = instructions or str(data.get("instructions", ""))  # not said this time
    for tool in tools:
        known[tool.name] = _as_record(tool)
    instructions = instructions or ""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {"url": spec.url, "instructions": instructions, "tools": known}, ensure_ascii=False, indent=1
            ),
            encoding="utf-8",
        )
    except OSError:
        log.warning("Tools of %s not kept", spec.name, exc_info=True)
    listing = cached(spec, folder) if path.exists() else None
    if listing is None:  # not written: what was listed now
        return [
            Listed(t.name, t.description or "", dict(t.input_schema), getattr(t, "annotations", None))
            for t in tools
        ], instructions
    return listing[0], instructions


# --- why a connection failed --------------------------------------------------------------


def _leaves(exc: BaseException) -> list[BaseException]:
    if isinstance(exc, BaseExceptionGroup):
        return [leaf for inner in exc.exceptions for leaf in _leaves(inner)]
    found = [exc]
    if exc.__cause__ is not None and exc.__cause__ is not exc:
        found += _leaves(exc.__cause__)
    return found


def _status(exc: BaseException) -> int | None:
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if isinstance(status, int):
        return status
    match = re.search(r"\b(401|403|404)\b", str(exc))
    return int(match.group(1)) if match else None


# A session the server no longer knows, as the MCP client reports it: « Session terminated » (a
# bare 404), or the server's own JSON-RPC error (the SDKs' « Session not found »; the editor
# extension of 17 December 2026 said « unknown session », and the call failed without joining again)
UNKNOWN_SESSION = re.compile(r"session (?:terminated|not found)|unknown session", re.IGNORECASE)


def nothing_sent(exc: BaseException) -> bool:
    """The failure happened before the server could do anything: nothing listening, or a
    session the server no longer knows (the application was opened again, the editor window
    reloaded). Calling again is then safe."""
    for leaf in _leaves(exc):
        if type(leaf).__name__ in ("ConnectError", "ConnectTimeout") or _status(leaf) == 404:
            return True
        if UNKNOWN_SESSION.search(str(leaf)):
            return True
    return False


def _where(spec: ServerSpec) -> str:
    return spec.url or f"programme {Path(spec.command).name}"


def describe(spec: ServerSpec, exc: BaseException) -> str:
    leaves = _leaves(exc)
    statuses = {_status(leaf) for leaf in leaves}
    if spec.url and statuses & {401, 403}:
        return f"{spec.name} refuse la connexion à {spec.url} : son jeton d'accès n'est pas le bon."
    if any(type(leaf).__name__ in ("ConnectError", "ConnectTimeout") for leaf in leaves):
        return (
            f"{spec.name} ne répond pas à {spec.url} : l'application qui porte ce serveur n'est "
            "sans doute pas ouverte."
        )
    shown = next((leaf for leaf in leaves if not isinstance(leaf, asyncio.CancelledError)), exc)
    return f"Connexion à {spec.name} ({_where(spec)}) impossible : {type(shown).__name__}: {shown}"


# --- the connection ------------------------------------------------------------------------


class Link:
    """The connection to one server, opened when asked, held by a task of its own.

    ``connect()`` gives the connected client (joining the server if needed) or raises
    LinkError; ``drop()`` lets it go (the next ``connect()`` joins again); ``generation``
    counts the connections made (a new one: its tools to check again)."""

    def __init__(self, spec: ServerSpec, connect_timeout_s: float = CONNECT_TIMEOUT_S) -> None:
        self.spec = spec
        self.connect_timeout_s = connect_timeout_s
        self.client: Any = None
        self.generation = 0
        self.error: BaseException | None = None  # of the last connection, when it broke
        self.stale = False  # the server said its tools changed
        # listing again costs nothing: on this computer, or a program of its own
        self.local = not spec.url or is_local(urlsplit(spec.url).hostname or "")
        self._wanted = asyncio.Event()
        self._release = asyncio.Event()
        self._waiters: list[asyncio.Future[Any]] = []
        self._closing = False
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name=f"mcp-link-{self.spec.name}")

    async def connect(self) -> Any:
        if self.client is not None:
            return self.client
        if self._task is None or self._task.done():
            raise LinkError(f"Connexion à {self.spec.name} fermée.")
        waiter: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        waiter.add_done_callback(lambda f: f.cancelled() or f.exception())  # never "not retrieved"
        self._waiters.append(waiter)
        self._wanted.set()
        try:
            return await asyncio.wait_for(asyncio.shield(waiter), self.connect_timeout_s)
        except TimeoutError:
            raise LinkError(
                f"{self.spec.name} ne répond pas ({_where(self.spec)}) en {self.connect_timeout_s:.0f} s."
            ) from None
        finally:
            if waiter in self._waiters:
                self._waiters.remove(waiter)

    async def lost(self, client: Any, wait_s: float = LOST_WAIT_S) -> bool:
        """Whether the connection ``client`` belongs to broke: a call failing on a server gone
        fails before the connection's task has seen it go, so that task is given a moment."""
        deadline = asyncio.get_running_loop().time() + wait_s
        while self.client is client and self.error is None:
            if asyncio.get_running_loop().time() >= deadline:
                return False
            await asyncio.sleep(0.01)
        return True

    def drop(self) -> None:
        """The connection let go (broken, or its server not trusted any more)."""
        self.client = None
        self._release.set()

    async def aclose(self) -> None:
        self._closing = True
        self._release.set()
        self._wanted.set()
        if self._task is None:
            return
        try:
            await asyncio.wait_for(asyncio.shield(self._task), CLOSE_TIMEOUT_S)
        except (TimeoutError, Exception):
            self._task.cancel()
            with contextlib.suppress(BaseException):
                await self._task

    async def _on_message(self, message: Any) -> None:
        if getattr(getattr(message, "root", message), "method", "") == "notifications/tools/list_changed":
            self.stale = True

    def _settle(self, client: Any = None, error: BaseException | None = None) -> None:
        for waiter in self._waiters:
            if waiter.done():
                continue
            if error is not None:
                waiter.set_exception(LinkError(describe(self.spec, error)))
            else:
                waiter.set_result(client)
        self._waiters.clear()

    async def _run(self) -> None:
        from mcp import Client, StdioServerParameters
        from mcp.client.streamable_http import streamable_http_client
        from mcp.shared._httpx_utils import create_mcp_http_client

        while True:
            await self._wanted.wait()
            self._wanted.clear()
            if self._closing:
                return
            self._release = asyncio.Event()
            connected = False
            try:
                if self.spec.url:
                    http: Any = create_mcp_http_client(headers=dict(self.spec.headers or {}) or None)
                    transport: Any = streamable_http_client(self.spec.url, http_client=http)
                else:  # a program, started now (its application runs)
                    http = contextlib.nullcontext()
                    transport = StdioServerParameters(
                        command=self.spec.command, args=self.spec.args, env=self.spec.env
                    )
                async with http, Client(transport, message_handler=self._on_message) as client:
                    self.client, connected = client, True
                    self.generation += 1
                    self.error = None
                    log.info("MCP server %s joined (%s)", self.spec.name, _where(self.spec))
                    self._settle(client)
                    if not self._closing:
                        await self._release.wait()
            except asyncio.CancelledError:
                task = asyncio.current_task()
                if self._closing or (task is not None and task.cancelling()):
                    raise  # the hub closing
                self.error = LinkError("connexion coupée")  # the SDK's own cancellation
                self._settle(error=self.error)
            except Exception as exc:
                self.error = exc
                self._settle(error=exc)
                if connected:
                    log.warning(
                        "MCP server %s: connection lost (%s)", self.spec.name, describe(self.spec, exc)
                    )
                else:
                    log.info("MCP server %s not joined: %s", self.spec.name, describe(self.spec, exc))
            finally:
                self.client = None
