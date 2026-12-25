"""Tool servers (MCP): started as subprocesses, their tools offered to the language model.

Usage::

    async with ToolHub(servers) as hub:
        hub.tools                 # tools of every server
        await hub.call("web_search", {"query": "météo Lyon"})
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import sys
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anyio

from orapheo.agent import remote
from orapheo.agent.file_guard import FileGuard
from orapheo.agent.remote import Link, LinkError, url_problem
from orapheo.agent.trust import NOT_ADDED, REFUSED, WHERE, TrustStore, listing_entry, tool_print
from orapheo.config import McpConfig
from orapheo.desktop.irreversible import CONFIRMED_META

log = logging.getLogger(__name__)

# Metadata key of a tool call: the user's request it belongs to (agent/agent.py)
REQUEST_META = "orapheo/request"
MAX_RESULT_CHARS = 8000  # tool output sent back to the model (a window read: ~6000)
STARTING_WAIT_S = 20.0  # for the server of an application just started (LibreOffice: ~5 s)
PEEK_TIMEOUT_S = 2.0  # a call of the assistant itself before a turn (ToolHub.peek): answered at once
STARTING_POLL_S = 0.5


class ToolError(RuntimeError):
    """A tool server could not be started or reached."""


# Said to the model when a server of ours answers in another version (``ServerSpec.server_version``)
OUTDATED = (
    "{name} répond dans une ancienne version ({found}, la {wanted} est installée) : il faut relancer "
    "l'application pour qu'elle prenne la nouvelle."
)


@dataclass
class LocalTool:
    """A tool of the assistant itself, offered as one of a server's (``ServerSpec.local_tools``):
    it acts on that server's application in a way its server does not (Symbolical's proposal
    accepted through the accessibility tree), and shares its offer, its permissions category
    and its lists (``accept_tools``…). ``run`` answers the model's text, or raises
    LookupError with what to tell it."""

    name: str
    description: str
    input_schema: dict[str, Any]
    run: Callable[[dict[str, Any]], Awaitable[str]]
    risky: bool = True
    read_only: bool = False


@dataclass
class ServerSpec:
    name: str
    command: str
    args: list[str] = field(default_factory=list)
    env: dict[str, str] | None = None
    instance: Any = None  # an MCPServer run inside the application (no subprocess)
    # reached at this address (MCP Streamable HTTP) instead of run by ``command``: a server an
    # application runs itself (agent/remote.py); ``headers``: sent with each request (its token)
    url: str = ""
    headers: dict[str, str] | None = None
    # An application's tools (a connector): offered only once the model asks for them (use_app)
    # or the request names the application. ``description``: its line in the catalog the model
    # sees; ``keywords``: words naming it in a request or a window title (its name by default).
    on_demand: bool = False
    description: str = ""
    keywords: list[str] = field(default_factory=list)
    hidden_tools: list[str] = field(default_factory=list)  # never offered (of no use here)
    only_tools: list[str] = field(default_factory=list)  # when given, the only ones offered
    safe_tools: list[str] = field(default_factory=list)  # only read, whatever the server says
    # tools reading or writing by an argument (« action »): {tool: {argument: [values only
    # reading]}} (server-side names): such a call is as safe as a tool of ``safe_tools``
    reading_calls: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    # an application whose tools depend on the kinds of its documents open (LibreOffice: Writer,
    # Calc): kind -> its tools (server-side names), offered only while a document of that kind is
    # open, the others always; what the model is told of each kind; how the assistant knows the
    # kinds open, before each turn (``ToolHub.peek``): (tool, arguments, reading of its answer)
    tool_kinds: dict[str, list[str]] = field(default_factory=dict)
    kind_advice: dict[str, str] = field(default_factory=dict)
    kinds_probe: tuple[str, dict[str, Any], Callable[[str], set[str]]] | None = None
    guard_files: bool = False  # files it replaces kept and reported (agent/file_guard.py)
    needs_trust: bool = False  # started only once the user trusts it (agent/trust.py)
    offer_only: bool = False  # never started: its application is installed, the user may add it
    advice: str = ""  # told to the model with its tools: when to prefer them
    hands_free: str = ""  # added to the advice for a request said hands-free
    # asked before each call: "" or why it cannot be made (answered at once, not called), but for
    # ``unchecked_tools`` (server-side names)
    check: Callable[[], str] | None = None
    unchecked_tools: list[str] = field(default_factory=list)
    # asked before each call, apart from the event loop (it may start its application and wait
    # for it): "" when the call can be made, else what to tell the model (gimp.prepare)
    prepare: Callable[[str], str] | None = None
    # told after a call that did not fail (server-side name), apart from the event loop: an undo
    # step made in Blender, whose extension runs code without one (blender.after_call)
    after_call: Callable[[str], None] | None = None
    # tools saving the user's document where it is: called only when the request says to save
    save_tools: list[str] = field(default_factory=list)
    # tools called only when the user's request says to accept (« valide », « applique »…), in a
    # request after the one that made the proposal (``propose_tools``): their words are the
    # confirmation, none asked (the editor's « apply the edit shown », judged in its diff view)
    accept_tools: list[str] = field(default_factory=list)
    propose_tools: list[str] = field(default_factory=list)
    # where the proposal waits for the user, told to the model when an accepting tool is not
    # called (agent/connectors.py unaccepted_text)
    proposal_place: str = ""
    # whether its application asks the user itself, in its window, before doing this call
    # (server-side name, arguments): no confirmation of the assistant's then, one is enough
    # (MailCraft's sending, mailcraft.py asks_user)
    asks_user: Callable[[str, dict[str, Any]], bool] | None = None
    # the assistant's own tools for its application, offered with the server's (``LocalTool``)
    local_tools: list[LocalTool] = field(default_factory=list)
    # reached at an address: its application runs (just started?), its server soon listens
    starting: Callable[[], bool] | None = None
    # what it lists, as tried (agent/remote.py): offered before ever joined; a program with it is
    # started at its first call (after ``prepare``), not with the others (MailCraft's bridge)
    known_tools: Path | None = None
    # the version its server says it is (ours, shipped with the assistant), and what is said when
    # another answers ({found}, {wanted}): neither offered nor approved again (``ToolHub._outdated``)
    server_version: str = ""
    outdated: str = ""

    @property
    def outside(self) -> bool:
        """Another program's server (an application's, one the user added), not one of ours:
        it neither takes « ~ » nor hides the home folder in what it answers."""
        ours = self.args[:1] == ["-m"] and len(self.args) > 1 and self.args[1].startswith("orapheo.")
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
        ServerSpec(name, sys.executable, ["-m", f"orapheo.mcp_servers.{name}"], dict(builtin_env))
        for name in config.builtin
    ]
    for entry in config.servers:
        try:
            specs.append(spec_from_entry(entry))
        except KeyError as exc:
            log.warning("MCP server ignored, %s missing: %r", exc, entry)
    return specs


def spec_from_entry(entry: dict[str, Any]) -> ServerSpec:
    """A server the user added (``[[mcp.servers]]``): another program, so run (or joined, at
    its ``url``) only once they trust it, the files it replaces kept. KeyError without its name,
    or without a command or an address."""
    url = str(entry.get("url", "")).strip()
    headers = entry.get("headers")
    return ServerSpec(
        entry["name"],
        "" if url else entry["command"],
        [] if url else list(entry.get("args", [])),
        None if url else entry.get("env"),
        url=url,
        headers={str(k): str(v) for k, v in headers.items()} if url and isinstance(headers, dict) else None,
        on_demand=bool(entry.get("on_demand", True)),
        description=str(entry.get("description", "")),
        keywords=[str(k) for k in entry.get("keywords", [])],
        hidden_tools=[str(t) for t in entry.get("hidden_tools", [])],
        only_tools=[str(t) for t in entry.get("tools", [])],
        safe_tools=[str(t) for t in entry.get("safe_tools", [])],
        reading_calls=_reading_calls(entry.get("reading_calls")),
        tool_kinds={
            str(k): [str(t) for t in v]
            for k, v in (entry.get("tool_kinds") or {}).items()
            if isinstance(v, list)
        },
        kind_advice={str(k): str(v) for k, v in (entry.get("kind_advice") or {}).items()},
        guard_files=True,  # we don't know what it writes
        needs_trust=True,
        advice=str(entry.get("advice", "")),
        hands_free=str(entry.get("hands_free", "")),
        save_tools=[str(t) for t in entry.get("save_tools", [])],
        accept_tools=[str(t) for t in entry.get("accept_tools", [])],
        propose_tools=[str(t) for t in entry.get("propose_tools", [])],
        proposal_place=str(entry.get("proposal_place", "")),
    )


def _reading_calls(value: Any) -> dict[str, dict[str, list[str]]]:
    """``reading_calls`` of a server's settings, anything malformed dropped."""
    if not isinstance(value, dict):
        return {}
    return {
        str(tool): {
            str(arg): [str(v) for v in values] for arg, values in args.items() if isinstance(values, list)
        }
        for tool, args in value.items()
        if isinstance(args, dict)
    }


def reads_only(spec: ServerSpec | None, tool: str, arguments: dict[str, Any] | None) -> bool:
    """This call of ``tool`` (server-side name) only reads, by its arguments
    (``ServerSpec.reading_calls``: Nelson's « calc_search » with action « search »)."""
    rules = spec.reading_calls.get(tool) if spec is not None else None
    if not rules or not isinstance(arguments, dict):
        return False
    return all(str(arguments.get(arg, "")) in values for arg, values in rules.items())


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
    # MailCraft's: what needs the owner is asked in its window, 50 s at most (mailcraft.py)
    "send_message": 90.0,
    "execute": 90.0,
    "batch": 120.0,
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
        self._links: dict[str, Link] = {}  # server name -> its connection, for those at an address
        self._checked: dict[str, int] = {}  # server name -> the connection whose tools were checked
        self._registered: dict[str, set[str]] = {}  # server name -> its tools offered (its names)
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
                if spec.url or spec.known_tools is not None:  # joined at its first call if need be
                    await self._join(spec, trusting)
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
                if trusting and (why := self._tools_changed(spec, listing.tools)):
                    await own.aclose()
                    self._wait_for_user(spec, why)
                    continue
                self._stack.push_async_callback(own.aclose)
                self._clients[spec.name] = client
                self._register(spec, listing.tools, getattr(client, "instructions", None) or "")
        except BaseException:
            await self._stack.aclose()
            raise
        return self

    async def _join(self, spec: ServerSpec, trusting: bool) -> None:
        """A server at an address, or a program that can start only once its application runs
        (``known_tools``): joined now if its application runs, else offered with the tools it
        listed before (joined at the first call); not at all if it never answered."""
        if spec.url and (problem := url_problem(spec.url)):
            log.warning("MCP server %s ignored: %s", spec.name, problem)
            return
        link = Link(spec)
        link.start()
        try:
            client = await link.connect()
            if outdated := self._outdated(spec, client):
                link.drop()
                raise LinkError(outdated)
            listing = await client.list_tools()
            tools, instructions = remote.remember(
                spec, listing.tools, getattr(client, "instructions", None) or ""
            )
            self._checked[spec.name] = link.generation
        except Exception as exc:
            known = remote.cached(spec)
            if known is None:
                await link.aclose()
                log.warning("MCP server %s unavailable: %s", spec.name, exc)
                return
            tools, instructions = known
            log.info("MCP server %s not joined (%s): the tools it listed before offered", spec.name, exc)
        if trusting and (why := self._tools_changed(spec, tools)):
            await link.aclose()
            self._wait_for_user(spec, why)
            return
        self._stack.push_async_callback(link.aclose)
        self._links[spec.name] = link
        self._register(spec, tools, instructions)

    @staticmethod
    def _outdated(spec: ServerSpec, client: Any) -> str:
        """ "" or why the server answering is not the one shipped with the assistant: an editor
        window started before its extension was updated still runs the former one (the address
        goes to the window in front). Its tools are then neither those approved nor a change for
        the user to approve again: only that window is to be reloaded."""
        if not spec.server_version:
            return ""
        found = str(getattr(getattr(client, "server_info", None), "version", "") or "?")
        if found == spec.server_version:
            return ""
        log.warning("MCP server %s answers in version %s, %s expected", spec.name, found, spec.server_version)
        return (spec.outdated or OUTDATED).format(name=spec.name, found=found, wanted=spec.server_version)

    def _tools_changed(self, spec: ServerSpec, tools: list[Any]) -> str:
        """ "" when ``tools`` are those the user approved (agent/trust.py), else what changed."""
        every = {
            t.name: (tool_print(t.description or "", dict(t.input_schema)), t.description or "")
            for t in tools
        }
        prints = {
            name: value
            for name, value in every.items()
            if name not in spec.hidden_tools and (not spec.only_tools or name in spec.only_tools)
        }
        kept = {t.name: listing_entry(every[t.name][0], t.description or "", t.annotations) for t in tools}
        # as tried and shipped with the assistant: a tool its card offers from now on is no change
        vetted = {t.name: tool_print(t.description, t.input_schema) for t in remote.shipped(spec)}
        return self.trust.check_tools(spec, prints, kept, vetted)  # type: ignore[union-attr]

    def server_name(self, name: str) -> str:
        """A tool's name on its server (one offered renamed: « gimp_type_text »)."""
        return self._server_names.get(name, name)

    def _register(self, spec: ServerSpec, tools: list[Any], instructions: str) -> None:
        if spec.on_demand:
            self.on_demand[spec.name] = spec
        if text := instructions.strip():
            self.instructions[spec.name] = text
        known = self._registered.setdefault(spec.name, set())
        for t in tools:
            if t.name in known or t.name in self.hidden or t.name in spec.hidden_tools:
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
            known.add(t.name)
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
        for local in spec.local_tools:
            if local.name in known:
                continue
            if local.name in self._by_tool:
                log.warning(
                    "Tool %s of the assistant for %s hidden by %s",
                    local.name,
                    spec.name,
                    self._by_tool[local.name],
                )
                continue
            self._by_tool[local.name] = spec.name
            known.add(local.name)
            self.tools.append(
                Tool(
                    local.name,
                    local.description,
                    dict(local.input_schema),
                    spec.name,
                    local.risky,
                    local.read_only,
                )
            )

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

    async def call(
        self, name: str, arguments: dict[str, Any], *, request: str | None = None, confirmed: str = ""
    ) -> ToolResult:
        """``request``: identifies the user's request the call belongs to, given to the server in
        the call's metadata (``REQUEST_META``): the web server reuses its tab within a request.
        ``confirmed``: the kind of irreversible action the user agreed to (desktop/irreversible.py)."""
        server = self._by_tool.get(name)
        if server is None:
            return ToolResult(f"Outil inconnu : {name}", is_error=True)
        spec = next((s for s in self.specs if s.name == server), None)
        local = next((t for t in spec.local_tools if t.name == name), None) if spec is not None else None
        if local is not None:
            return await self._local_call(local, arguments)
        tool = self._server_names.get(name, name)
        checked = spec is not None and spec.check is not None and tool not in spec.unchecked_tools
        if checked and (problem := spec.check()):  # type: ignore[union-attr]
            return ToolResult(problem, is_error=True)
        if (
            spec is not None
            and spec.prepare is not None
            and (problem := await asyncio.to_thread(spec.prepare, tool))
        ):
            return ToolResult(problem, is_error=True)
        timeout = LONG_TOOLS.get(name, self.call_timeout_s)
        outside = spec is not None and spec.outside
        if outside:
            arguments = with_full_home(arguments)
        guarded = spec is not None and spec.guard_files and tool not in spec.safe_tools
        guard = FileGuard(arguments, saving=tool in spec.save_tools) if guarded else None  # type: ignore[union-attr]
        try:
            with guard or nullcontext(), anyio.fail_after(timeout):
                meta = {REQUEST_META: request} if request else None
                if confirmed and server == "desktop":  # ours only
                    meta = {**(meta or {}), CONFIRMED_META: confirmed}
                if server in self._links:
                    result = await self._remote_call(server, tool, arguments, meta)
                else:
                    result = await self._clients[server].call_tool(tool, arguments, meta=meta)
        except LinkError as exc:
            return ToolResult(str(exc), is_error=True)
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
        if spec is not None and spec.after_call is not None and not result.is_error:
            try:
                await asyncio.to_thread(spec.after_call, tool)
            except Exception:
                log.exception("After the call of %s", name)
        if len(text) > MAX_RESULT_CHARS:
            text = text[:MAX_RESULT_CHARS] + "\n[… résultat tronqué]"
        if outside:  # the user name never goes to the model
            text = home_as_tilde(text)
        if guard is not None:
            text += guard.report()
        return ToolResult(text, bool(result.is_error), images)

    async def peek(self, server: str, tool: str, arguments: dict[str, Any]) -> str | None:
        """A reading call the assistant makes itself, not the model (neither journaled nor
        guarded): only when the server answers at once, its application neither started nor
        waited for (the documents open in LibreOffice, before each turn). None when it cannot
        be made, or fails."""
        try:
            with anyio.fail_after(PEEK_TIMEOUT_S):
                if (link := self._links.get(server)) is not None:
                    client = await self._remote_client(server, link, wait=False)
                elif (client := self._clients.get(server)) is None:
                    return None
                result = await client.call_tool(tool, arguments)
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                raise  # the request withdrawn
            return None  # its connection broke: found again by the next call
        except Exception as exc:
            log.debug("MCP server %s not asked (%s): %s", server, tool, exc)
            return None
        if result.is_error:
            return None
        return "\n".join(block.text for block in result.content if getattr(block, "type", "") == "text")

    async def _local_call(self, local: LocalTool, arguments: dict[str, Any]) -> ToolResult:
        """A tool of the assistant itself (``LocalTool``), in this process."""
        timeout = LONG_TOOLS.get(local.name, self.call_timeout_s)
        try:
            with anyio.fail_after(timeout):
                return ToolResult(await local.run(arguments))
        except LookupError as exc:
            return ToolResult(str(exc.args[0]) if exc.args else str(exc), is_error=True)
        except TimeoutError:
            return ToolResult(f"L'outil {local.name} n'a pas répondu en {timeout:.0f} s", is_error=True)
        except Exception as exc:
            log.exception("Tool %s failed", local.name)
            return ToolResult(f"Échec de l'outil {local.name} : {exc}", is_error=True)

    async def _remote_call(self, server: str, tool: str, arguments: dict[str, Any], meta: Any) -> Any:
        """A call to a server at an address: joined first if needed; called again once when the
        connection was found broken before anything was sent (the application closed, or opened
        again since: a session it no longer knows). LinkError says why it could not be made."""
        link = self._links[server]
        for attempt in (1, 2):
            client = await self._remote_client(server, link)
            try:
                result = await client.call_tool(tool, arguments, meta=meta)
            except asyncio.CancelledError:
                task = asyncio.current_task()
                if task is not None and task.cancelling():
                    raise  # ours: the call's time is up, or the request withdrawn
                failure: BaseException = link.error or LinkError("connexion coupée")
            except Exception as exc:
                if not remote.nothing_sent(exc) and not await link.lost(client):
                    raise  # the server's own failure, the connection fine
                failure = exc
            else:
                if link.stale or link.local:  # its tools may have changed (a document opened)
                    with contextlib.suppress(Exception):
                        await self._relist(server, link, client)
                return result
            link.drop()
            unsent = remote.nothing_sent(failure) or (
                link.error is not None and remote.nothing_sent(link.error)
            )
            if attempt == 2 or not unsent:
                why = remote.describe(link.spec, failure)
                raise LinkError(
                    f"La connexion à {server} a été perdue pendant l'appel ({why}) : "
                    "vérifiez ce qui a été fait avant de recommencer."
                )
            log.info("MCP server %s: connection found broken, joined again", server)
        raise AssertionError("unreachable")

    async def _remote_client(self, server: str, link: Link, *, wait: bool = True) -> Any:
        """The connected client; on a new connection, its tools listed again (``_relist``).
        Nothing listening while its application runs (just started by the model: LibreOffice's
        server listens a few seconds later): waited for, up to ``STARTING_WAIT_S`` (``wait``)."""
        deadline = asyncio.get_running_loop().time() + STARTING_WAIT_S
        while True:
            try:
                client = await link.connect()
                break
            except LinkError:
                starting = link.spec.starting
                if (
                    not wait
                    or link.error is None
                    or not remote.nothing_sent(link.error)
                    or starting is None
                    or asyncio.get_running_loop().time() >= deadline
                    or not await asyncio.to_thread(starting)
                ):
                    raise
                await asyncio.sleep(STARTING_POLL_S)
        if self._checked.get(server) != link.generation:
            await self._relist(server, link, client)
        return client

    async def _relist(self, server: str, link: Link, client: Any) -> None:
        """What the server lists now: kept (merged), checked for a server the user added
        against the tools they approved, its new tools offered from the model's next turn (an
        application listing those of the document in front: Writer's once one is open)."""
        spec = link.spec
        link.stale = False
        if outdated := self._outdated(spec, client):
            link.drop()  # joined again at the next call: the window in front may have changed
            raise LinkError(outdated)
        listing = await client.list_tools()
        tools, instructions = remote.remember(
            spec, listing.tools, getattr(client, "instructions", None) or ""
        )
        if instructions.strip():
            self.instructions[server] = instructions.strip()
        if self.trust is not None and spec.needs_trust and (why := self._tools_changed(spec, tools)):
            link.drop()
            self._wait_for_user(spec, why)
            self.tools = [t for t in self.tools if t.server != server]
            raise LinkError(f"{server} attend l'accord de l'utilisateur ({WHERE}) : {why}")
        self._checked[server] = link.generation
        self._register(spec, tools, instructions)
