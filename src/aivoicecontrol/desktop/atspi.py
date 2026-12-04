"""Content of the windows, through the accessibility tree (AT-SPI2, the protocol screen readers use).

Applications describe their windows on a dedicated D-Bus bus: roles (button, link, paragraph…),
names, states (focused, checked…) and text. Read here directly over D-Bus (jeepney, pure
Python): neither libatspi nor PyGObject is needed.

Applications only publish this tree when accessibility is enabled at their start
(``org.a11y.Status.IsEnabled``, which this module can set); Chromium and Electron programs
also want ``ACCESSIBILITY_ENABLED=1`` in their environment or ``--force-renderer-accessibility``.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

ACCESSIBLE = "org.a11y.atspi.Accessible"
PROPERTIES = "org.freedesktop.DBus.Properties"
REGISTRY = ("org.a11y.atspi.Registry", "/org/a11y/atspi/accessible/root")
TEXT = "org.a11y.atspi.Text"
ACTION = "org.a11y.atspi.Action"

CALL_TIMEOUT_S = 1.5  # a frozen application must not block the reading
MAX_NODES = 5000  # nodes read in one window
MAX_CHILDREN = 300  # children read under one node (huge tables, spreadsheets)
MAX_TEXT = 2000  # characters of text read per node

# AT-SPI states (bit numbers of the state set)
ACTIVE, CHECKED, COLLAPSED, EDITABLE, ENABLED = 1, 4, 5, 7, 8
EXPANDABLE, EXPANDED, FOCUSED, MANAGES_DESCENDANTS = 9, 10, 12, 31
PRESSED, SELECTED, SENSITIVE, SHOWING, VISIBLE = 20, 23, 24, 25, 30

Ref = tuple[str, str]  # (bus name, object path)


class AccessibilityUnavailable(RuntimeError):
    """No accessibility bus (no desktop session, or AT-SPI not installed)."""


@dataclass
class Node:
    ref: Ref
    role: str = ""
    name: str = ""
    states: int = 0
    interfaces: list[str] = field(default_factory=list)
    text: str = ""
    actions: list[str] = field(default_factory=list)
    children: list[Node] = field(default_factory=list)
    child_count: int = 0

    def has(self, state: int) -> bool:
        return bool(self.states >> state & 1)

    @property
    def shown(self) -> bool:
        return self.has(SHOWING) and self.has(VISIBLE)


@dataclass
class AppWindow:
    app: str  # application name on the accessibility bus ("Firefox", "soffice"…)
    title: str
    ref: Ref
    active: bool  # according to the application: unreliable under Wayland


def _bits(state: list[int]) -> int:
    return sum(word << (32 * i) for i, word in enumerate(state))


class Accessibility:
    """Connection to the accessibility bus.

    Usage::

        async with Accessibility() as a11y:
            for window in await a11y.windows(): ...
            root = await a11y.tree(window.ref)
    """

    def __init__(self) -> None:
        self._router: Any = None
        self._context: Any = None

    async def __aenter__(self) -> Accessibility:
        from jeepney.io.asyncio import open_dbus_router

        try:
            address = await bus_address()
            self._context = open_dbus_router(address)
            self._router = await self._context.__aenter__()
        except AccessibilityUnavailable:
            raise
        except Exception as exc:
            raise AccessibilityUnavailable(f"accessibility bus unreachable: {exc}") from exc
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._context is not None:
            await self._context.__aexit__(*exc)

    async def call(self, ref: Ref, interface: str, method: str, signature: str | None = None,
                   body: tuple = ()) -> tuple:  # fmt: skip
        return await _call(self._router, ref, interface, method, signature, body)

    # --- windows ---------------------------------------------------------------------------

    async def windows(self) -> list[AppWindow]:
        """Top-level windows of every application publishing its tree."""
        (apps,) = await self.call(REGISTRY, ACCESSIBLE, "GetChildren")
        found = await asyncio.gather(*(self._app_windows(tuple(app)) for app in apps))
        return [w for ws in found for w in ws]

    async def _app_windows(self, app: Ref) -> list[AppWindow]:
        try:
            props, (children,) = await asyncio.gather(
                self.call(app, PROPERTIES, "GetAll", "s", (ACCESSIBLE,)),
                self.call(app, ACCESSIBLE, "GetChildren"),
            )
            app_name = props[0]["Name"][1]
            infos = await asyncio.gather(*(self._title_and_state(tuple(c)) for c in children))
        except Exception:  # application gone, frozen, or with a broken tree
            return []
        return [AppWindow(app_name, title, tuple(ref), active) for ref, (title, active) in
                zip(children, infos, strict=True) if title is not None]  # fmt: skip

    async def _title_and_state(self, ref: Ref) -> tuple[str | None, bool]:
        try:
            props, (state,) = await asyncio.gather(
                self.call(ref, PROPERTIES, "GetAll", "s", (ACCESSIBLE,)),
                self.call(ref, ACCESSIBLE, "GetState"),
            )
        except Exception:
            return None, False
        return props[0]["Name"][1], bool(_bits(state) >> ACTIVE & 1)

    # --- tree ------------------------------------------------------------------------------

    async def tree(self, ref: Ref, *, max_nodes: int = MAX_NODES) -> Node:
        """The visible part of a window: hidden subtrees (closed menus, other tabs) are not read.

        Read level by level, the calls of a level in parallel: ~0.1 s for a thousand nodes.
        """
        root = Node(ref)
        level, count = [root], 0
        while level and count < max_nodes:
            level = level[: max_nodes - count]
            count += len(level)
            await asyncio.gather(*(self._fill(node) for node in level))
            visible = [n for n in level if n is root or n.shown]
            await asyncio.gather(*(self._read_children(n) for n in visible))
            level = [child for n in visible for child in n.children]
        return root

    async def _fill(self, node: Node) -> None:
        try:
            props, (role,), (state,), (interfaces,) = await asyncio.gather(
                self.call(node.ref, PROPERTIES, "GetAll", "s", (ACCESSIBLE,)),
                self.call(node.ref, ACCESSIBLE, "GetRoleName"),
                self.call(node.ref, ACCESSIBLE, "GetState"),
                self.call(node.ref, ACCESSIBLE, "GetInterfaces"),
            )
        except Exception:
            return  # gone meanwhile: left empty (not shown)
        values = props[0]
        node.name = values.get("Name", ("s", ""))[1]
        node.child_count = values.get("ChildCount", ("i", 0))[1]
        node.role, node.states, node.interfaces = role, _bits(state), list(interfaces)

    async def _read_children(self, node: Node) -> None:
        jobs = []
        if TEXT in node.interfaces:
            jobs.append(self._read_text(node))
        if ACTION in node.interfaces:
            jobs.append(self._read_actions(node))
        jobs.append(self._list_children(node))
        await asyncio.gather(*jobs)

    async def _list_children(self, node: Node) -> None:
        if node.child_count <= 0 or (node.has(MANAGES_DESCENDANTS) and node.child_count > MAX_CHILDREN):
            return
        try:
            if node.child_count <= MAX_CHILDREN:
                (children,) = await self.call(node.ref, ACCESSIBLE, "GetChildren")
            else:
                children = [
                    c for (c,) in await asyncio.gather(
                        *(self.call(node.ref, ACCESSIBLE, "GetChildAtIndex", "i", (i,))
                          for i in range(MAX_CHILDREN))
                    )
                ]  # fmt: skip
        except Exception:
            return
        node.children = [Node(tuple(c)) for c in children[:MAX_CHILDREN]]

    async def _read_text(self, node: Node) -> None:
        try:
            (text,) = await self.call(node.ref, TEXT, "GetText", "ii", (0, -1))
        except Exception:
            try:
                ((_, count),) = await self.call(node.ref, PROPERTIES, "Get", "ss", (TEXT, "CharacterCount"))
                (text,) = await self.call(node.ref, TEXT, "GetText", "ii", (0, min(count, MAX_TEXT)))
            except Exception:
                return
        node.text = text[:MAX_TEXT]

    async def _read_actions(self, node: Node) -> None:
        try:
            (actions,) = await self.call(node.ref, ACTION, "GetActions")
        except Exception:
            return
        node.actions = [name for name, _description, _keys in actions]


async def _call(router: Any, ref: Ref, interface: str, method: str, signature: str | None,
                body: tuple) -> tuple:  # fmt: skip
    from jeepney import DBusAddress, MessageType, new_method_call

    address = DBusAddress(ref[1], bus_name=ref[0], interface=interface)
    message = new_method_call(address, method, signature, body)
    reply = await asyncio.wait_for(router.send_and_get_reply(message), CALL_TIMEOUT_S)
    if reply.header.message_type == MessageType.error:
        raise RuntimeError(f"{method}: {reply.body[0] if reply.body else 'error'}")
    return reply.body


A11Y_BUS = ("org.a11y.Bus", "/org/a11y/bus")
STATUS = "org.a11y.Status"


async def _session_call(method: str, interface: str, signature: str | None = None, body: tuple = ()) -> tuple:
    from jeepney.io.asyncio import open_dbus_router

    try:
        async with open_dbus_router("SESSION") as router:
            return await _call(router, A11Y_BUS, interface, method, signature, body)
    except Exception as exc:
        raise AccessibilityUnavailable(f"accessibility bus unavailable: {exc}") from exc


async def bus_address() -> str:
    (address,) = await _session_call("GetAddress", "org.a11y.Bus")
    return address


async def is_enabled() -> bool:
    ((_, value),) = await _session_call("Get", PROPERTIES, "ss", (STATUS, "IsEnabled"))
    return bool(value)


async def enable() -> bool:
    """Ask applications to publish their tree (those started from now on). Persistent: the
    session keeps it (``toolkit-accessibility``), as when a screen reader is turned on.
    Returns whether it was off before."""
    if await is_enabled():
        return False
    await _session_call("Set", PROPERTIES, "ssv", (STATUS, "IsEnabled", ("b", True)))
    return True
