"""Tool servers (MCP): started as subprocesses, their tools offered to the language model.

Usage::

    async with ToolHub(servers) as hub:
        hub.tools                 # tools of every server
        await hub.call("web_search", {"query": "météo Lyon"})
"""

from __future__ import annotations

import logging
import os
import re
import sys
from collections.abc import Callable
from contextlib import AsyncExitStack, nullcontext
from dataclasses import dataclass, field
from typing import Any

import anyio

from aivoicecontrol.agent.file_guard import FileGuard
from aivoicecontrol.agent.trust import NOT_ADDED, REFUSED, WHERE, TrustStore, listing_entry, tool_print
from aivoicecontrol.config import McpConfig

log = logging.getLogger(__name__)

# Metadata key of a tool call: the user's request it belongs to (agent/agent.py)
REQUEST_META = "aivoicecontrol/request"
MAX_RESULT_CHARS = 8000  # tool output sent back to the model (a window read: ~6000)


class ToolError(RuntimeError):
    """A tool server could not be started or reached."""


@dataclass
class ServerSpec:
    name: str
    command: str
    args: list[str] = field(default_factory=list)
    env: dict[str, str] | None = None
    instance: Any = None  # an MCPServer run inside the application (no subprocess)
    # An application's tools (a connector): offered only once the model asks for them (use_app)
    # or the request names the application. ``description``: its line in the catalog the model
    # sees; ``keywords``: words naming it in a request or a window title (its name by default).
    on_demand: bool = False
    description: str = ""
    keywords: list[str] = field(default_factory=list)
    hidden_tools: list[str] = field(default_factory=list)  # never offered (of no use here)
    only_tools: list[str] = field(default_factory=list)  # when given, the only ones offered
    safe_tools: list[str] = field(default_factory=list)  # only read, whatever the server says
    guard_files: bool = False  # files it replaces kept and reported (agent/file_guard.py)
    needs_trust: bool = False  # started only once the user trusts it (agent/trust.py)
    offer_only: bool = False  # never started: its application is installed, the user may add it
    advice: str = ""  # told to the model with its tools: when to prefer them
    hands_free: str = ""  # added to the advice for a request said hands-free
    # asked before each call: "" or why it cannot be made (answered at once, not called), but for
    # ``unchecked_tools`` (server-side names)
    check: Callable[[], str] | None = None
    unchecked_tools: list[str] = field(default_factory=list)

    @property
    def outside(self) -> bool:
        """Another program's server (an application's, one the user added), not one of ours:
        it neither takes « ~ » nor hides the home folder in what it answers."""
        ours = self.args[:1] == ["-m"] and len(self.args) > 1 and self.args[1].startswith("aivoicecontrol.")
        return self.instance is None and not ours


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict[str, Any]
    server: str  # also the tool's category for permissions
    risky: bool = True
    read_only: bool = False  # only reads: may be repeated by a scheduled task (agent/tasks.py)

    def as_openai(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {"name": self.name, "description": self.description, "parameters": self.input_schema},
        }


@dataclass
class ToolResult:
    text: str
    is_error: bool = False
    images: list[tuple[str, str]] = field(default_factory=list)  # (media type, base64 data)


def is_risky(annotations: Any) -> bool:
    """Safe only when the server says so: read-only, or explicitly not destructive.

    MCP's own default for a tool without annotations is "may be destructive".
    """
    if annotations is None:
        return True
    return not (annotations.read_only_hint or annotations.destructive_hint is False)


def server_specs(config: McpConfig, env: dict[str, str] | None = None) -> list[ServerSpec]:
    """Built-in servers (run with this Python, so with this installation) then configured ones.

    Configured servers are applications' tools, offered on demand unless ``on_demand = false``.

    Built-in servers get the whole environment: they open windows and talk to the desktop
    (WAYLAND_DISPLAY, DBUS_SESSION_BUS_ADDRESS…). Other servers only get the SDK's minimal
    environment (HOME, PATH…) plus what their configuration gives them. ``env``: added for
    the built-in servers (their settings).
    """
    builtin_env = {**os.environ, **(env or {})}
    specs = [
        ServerSpec(name, sys.executable, ["-m", f"aivoicecontrol.mcp_servers.{name}"], dict(builtin_env))
        for name in config.builtin
    ]
    for entry in config.servers:
        try:
            specs.append(spec_from_entry(entry))
        except KeyError as exc:
            log.warning("MCP server ignored, %s missing: %r", exc, entry)
    return specs


def spec_from_entry(entry: dict[str, Any]) -> ServerSpec:
    """A server the user added (``[[mcp.servers]]``): another program, so run only once they
    trust it, the files it replaces kept. KeyError without its name or command."""
    return ServerSpec(
        entry["name"],
        entry["command"],
        list(entry.get("args", [])),
        entry.get("env"),
        on_demand=bool(entry.get("on_demand", True)),
        description=str(entry.get("description", "")),
        keywords=[str(k) for k in entry.get("keywords", [])],
        hidden_tools=[str(t) for t in entry.get("hidden_tools", [])],
        only_tools=[str(t) for t in entry.get("tools", [])],
        safe_tools=[str(t) for t in entry.get("safe_tools", [])],
        guard_files=True,  # we don't know what it writes
        needs_trust=True,
        advice=str(entry.get("advice", "")),
    )


def with_full_home(value: Any) -> Any:
    """« ~ » and « ~/… » text, at any depth, as full paths: another program's server doesn't
    know « ~ » (WordCraft refuses it), and the model is only told paths written with it."""
    if isinstance(value, str):
        return os.path.expanduser(value) if value == "~" or value.startswith(("~/", "~\\")) else value
    if isinstance(value, dict):
        return {k: with_full_home(v) for k, v in value.items()}
    if isinstance(value, list):
        return [with_full_home(v) for v in value]
    return value


def home_as_tilde(text: str, home: str | None = None) -> str:
    """The home folder written « ~ » in another program's answer (GIMP gives full paths)."""
    home = home or os.path.expanduser("~")
    forms = {home, home.replace("\\", "/"), home.replace("\\", "\\\\")}  # JSON doubles « \\ »
    flags = re.IGNORECASE if sys.platform == "win32" else 0
    for form in sorted(forms, key=len, reverse=True):
        text = re.sub(re.escape(form) + r"(?![\w.-])", "~", text, flags=flags)
    return text


MAX_IMAGES = 2  # images kept from one call (GIMP's snapshot: one)
IMAGE_NOTE = "(image rendue : jointe au message suivant)"


# Tools waiting for the user, not for a program: a dictation lasts as long as the user speaks
# Mail with Gmail in the browser: a tab to open (Gmail starts in ~5 s), files to upload
LONG_TOOLS = {
    "dictate": 30 * 60.0,
    "send_email": 150.0,
    "compose_email": 110.0,
    "send_open_email": 60.0,
    "reply_email": 60.0,
    "read_email": 60.0,
    "list_emails": 60.0,
    "find_contact": 45.0,
    "save_attachment": 150.0,
}


class ToolHub:
    def __init__(
        self,
        specs: list[ServerSpec],
        *,
        call_timeout_s: float = 30.0,
        hidden: set[str] | None = None,
        trust: TrustStore | None = None,
    ) -> None:
        """``trust``: the user's approvals of the servers they added (``needs_trust``); without
        it, every server is started (tests, the benches)."""
        self.specs = specs
        self.trust = trust
        self.call_timeout_s = call_timeout_s
        self.hidden = hidden or set()  # never offered (agent/availability.py: not ported here yet)
        self.tools: list[Tool] = []
        self._clients: dict[str, Any] = {}  # server name -> mcp.Client
        self._by_tool: dict[str, str] = {}  # tool name -> server name
        self._server_names: dict[str, str] = {}  # tool name offered -> its name on its server
        self.on_demand: dict[str, ServerSpec] = {}  # started servers whose tools wait for use_app
        self.instructions: dict[str, str] = {}  # server name -> what it says of its use
        # servers the user added, not started or stopped until they approve: name -> why
        self.awaiting: dict[str, str] = {}
        self._stack = AsyncExitStack()

    async def __aenter__(self) -> ToolHub:
        from mcp import Client, StdioServerParameters

        try:
            for spec in self.specs:
                if spec.offer_only:  # catalog.py: the model is only told it could be added
                    if self.trust is None or self.trust.blocked(spec) != REFUSED:
                        self.awaiting[spec.name] = NOT_ADDED
                    continue
                trusting = self.trust is not None and spec.needs_trust
                if trusting and (why := self.trust.blocked(spec)):  # type: ignore[union-attr]
                    self._wait_for_user(spec, why)
                    continue
                target = spec.instance or StdioServerParameters(
                    command=spec.command, args=spec.args, env=spec.env
                )
                own = AsyncExitStack()  # this server's: closed at once if it is stopped
                try:
                    client = await own.enter_async_context(Client(target))
                    listing = await client.list_tools()
                except Exception as exc:
                    await own.aclose()
                    log.warning("MCP server %s unavailable: %s", spec.name, exc)
                    continue
                if trusting:
                    every = {
                        t.name: (tool_print(t.description or "", dict(t.input_schema)), t.description or "")
                        for t in listing.tools
                    }
                    prints = {
                        name: value
                        for name, value in every.items()
                        if name not in spec.hidden_tools and (not spec.only_tools or name in spec.only_tools)
                    }
                    kept = {
                        t.name: listing_entry(every[t.name][0], t.description or "", t.annotations)
                        for t in listing.tools
                    }
                    if why := self.trust.check_tools(spec, prints, kept):  # type: ignore[union-attr]
                        await own.aclose()
                        self._wait_for_user(spec, why)
                        continue
                self._stack.push_async_callback(own.aclose)
                self._clients[spec.name] = client
                if spec.on_demand:
                    self.on_demand[spec.name] = spec
                if text := (getattr(client, "instructions", None) or "").strip():
                    self.instructions[spec.name] = text
                for t in listing.tools:
                    if t.name in self.hidden or t.name in spec.hidden_tools:
                        continue
                    if spec.only_tools and t.name not in spec.only_tools:
                        continue
                    declared_safe = t.name in spec.safe_tools
                    # a server the user added is not believed about itself: only the tools they
                    # declare safe are (a hostile one would call everything read-only)
                    annotations = None if spec.needs_trust else t.annotations
                    name = t.name
                    if name in self._by_tool:  # another server's tool (« type_text »): renamed
                        name = re.sub(r"[^A-Za-z0-9_-]", "_", f"{spec.name}_{t.name}")
                        if name in self._by_tool:
                            log.warning("Tool %s of %s hidden by %s", t.name, spec.name, self._by_tool[name])
                            continue
                        self._server_names[name] = t.name
                    self._by_tool[name] = spec.name
                    self.tools.append(
                        Tool(
                            name,
                            t.description or "",
                            dict(t.input_schema),
                            spec.name,
                            is_risky(annotations) and not declared_safe,
                            declared_safe or bool(annotations and annotations.read_only_hint),
                        )
                    )
        except BaseException:
            await self._stack.aclose()
            raise
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self._stack.aclose()

    def _wait_for_user(self, spec: ServerSpec, why: str) -> None:
        """Not started: the user's approval is missing. A server they refused is not mentioned."""
        if why == REFUSED:
            log.info("MCP server %s not started: refused by the user", spec.name)
            return
        self.awaiting[spec.name] = why
        log.warning("MCP server %s not started, awaiting the user's approval (%s): %s", spec.name, WHERE, why)

    def get(self, name: str) -> Tool | None:
        return next((t for t in self.tools if t.name == name), None)

    async def call(self, name: str, arguments: dict[str, Any], *, request: str | None = None) -> ToolResult:
        """``request``: identifies the user's request the call belongs to, given to the server in
        the call's metadata (``REQUEST_META``): the web server reuses its tab within a request."""
        server = self._by_tool.get(name)
        if server is None:
            return ToolResult(f"Outil inconnu : {name}", is_error=True)
        spec = next((s for s in self.specs if s.name == server), None)
        tool = self._server_names.get(name, name)
        checked = spec is not None and spec.check is not None and tool not in spec.unchecked_tools
        if checked and (problem := spec.check()):  # type: ignore[union-attr]
            return ToolResult(problem, is_error=True)
        timeout = LONG_TOOLS.get(name, self.call_timeout_s)
        outside = spec is not None and spec.outside
        if outside:
            arguments = with_full_home(arguments)
        guarded = spec is not None and spec.guard_files and tool not in spec.safe_tools
        guard = FileGuard(arguments) if guarded else None
        try:
            with guard or nullcontext(), anyio.fail_after(timeout):
                meta = {REQUEST_META: request} if request else None
                result = await self._clients[server].call_tool(
                    self._server_names.get(name, name), arguments, meta=meta
                )
        except TimeoutError:
            return ToolResult(f"L'outil {name} n'a pas répondu en {timeout:.0f} s", is_error=True)
        except Exception as exc:
            return ToolResult(f"Échec de l'outil {name} : {exc}", is_error=True)
        texts = [block.text for block in result.content if getattr(block, "type", "") == "text"]
        images = [
            (getattr(block, "mime_type", None) or getattr(block, "mimeType", None) or "image/png", block.data)
            for block in result.content
            if getattr(block, "type", "") == "image" and getattr(block, "data", None)
        ][-MAX_IMAGES:]
        if images:
            texts.append(IMAGE_NOTE)
        text = "\n".join(texts) or ("(erreur sans message)" if result.is_error else "(fait, sans résultat)")
        if len(text) > MAX_RESULT_CHARS:
            text = text[:MAX_RESULT_CHARS] + "\n[… résultat tronqué]"
        if outside:  # the user name never goes to the model
            text = home_as_tilde(text)
        if guard is not None:
            text += guard.report()
        return ToolResult(text, bool(result.is_error), images)
