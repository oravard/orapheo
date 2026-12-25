"""Content of the windows, through the accessibility tree (AT-SPI2, the protocol screen readers use).

Applications describe their windows on a dedicated D-Bus bus: roles (button, link, paragraph…),
names, states (focused, checked…) and text. Read here directly over D-Bus (jeepney, pure
Python): neither libatspi nor PyGObject is needed.

Most toolkits name the roles (``GetRoleName``); AccessKit, the Rust library (WordCraft, COSMIC's
applications), only gives their number (``GetRole``), translated here with the libatspi table.

Applications only publish this tree when accessibility is enabled at their start
(``org.a11y.Status.IsEnabled``, which this module can set); Chromium and Electron programs
also want ``ACCESSIBILITY_ENABLED=1`` in their environment or ``--force-renderer-accessibility``.
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass, field
from typing import Any

ACCESSIBLE = "org.a11y.atspi.Accessible"
PROPERTIES = "org.freedesktop.DBus.Properties"
DOCUMENT = "org.a11y.atspi.Document"
REGISTRY = ("org.a11y.atspi.Registry", "/org/a11y/atspi/accessible/root")
TEXT = "org.a11y.atspi.Text"
ACTION = "org.a11y.atspi.Action"
EDITABLE_TEXT = "org.a11y.atspi.EditableText"
COMPONENT = "org.a11y.atspi.Component"

CALL_TIMEOUT_S = 1.5  # a frozen application must not block the reading
MAX_NODES = 5000  # nodes read in one window
MAX_CHILDREN = 300  # children read under one node (huge tables, spreadsheets)
MAX_TEXT = 2000  # characters of text read per node
MAX_EDITABLE_TEXT = 20000  # ... in an editable field: the whole document of a text editor

# AT-SPI states (bit numbers of the state set)
ACTIVE, BUSY, CHECKED, COLLAPSED, EDITABLE, ENABLED = 1, 3, 4, 5, 7, 8
EXPANDABLE, EXPANDED, FOCUSED, MANAGES_DESCENDANTS = 9, 10, 12, 31
PRESSED, SELECTED, SENSITIVE, SHOWING, VISIBLE = 20, 23, 24, 25, 30

Ref = tuple[str, str]  # (bus name, object path)

# AtspiRole numbers, named as GetRoleName names them (libatspi's table, "push button" for 43).
ROLE_NAMES = (
    "invalid", "accelerator label", "alert", "animation", "arrow", "calendar", "canvas", "check box",
    "check menu item", "color chooser", "column header", "combo box", "date editor", "desktop icon",
    "desktop frame", "dial", "dialog", "directory pane", "drawing area", "file chooser", "filler",
    "focus traversable", "font chooser", "frame", "glass pane", "html container", "icon", "image",
    "internal frame", "label", "layered pane", "list", "list item", "menu", "menu bar", "menu item",
    "option pane", "page tab", "page tab list", "panel", "password text", "popup menu", "progress bar",
    "push button", "radio button", "radio menu item", "root pane", "row header", "scroll bar",
    "scroll pane", "separator", "slider", "spin button", "split pane", "status bar", "table",
    "table cell", "table column header", "table row header", "tearoff menu item", "terminal", "text",
    "toggle button", "tool bar", "tool tip", "tree", "tree table", "unknown", "viewport", "window",
    "extended", "header", "footer", "paragraph", "ruler", "application", "autocomplete", "editbar",
    "embedded", "entry", "chart", "caption", "document frame", "heading", "page", "section",
    "redundant object", "form", "link", "input method window", "table row", "tree item",
    "document spreadsheet", "document presentation", "document text", "document web",
    "document email", "comment", "list box", "grouping", "image map", "notification", "info bar",
    "level bar", "title bar", "block quote", "audio", "video", "definition", "article", "landmark",
    "log", "marquee", "math", "rating", "timer", "static", "math fraction", "math root", "subscript",
    "superscript", "description list", "description term", "description value", "footnote",
    "content deletion", "content insertion", "mark", "suggestion", "push button menu", "switch",
)  # fmt: skip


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
    in_document: bool = False  # inside a web page or a document

    def has(self, state: int) -> bool:
        return bool(self.states >> state & 1)

    @property
    def shown(self) -> bool:
        """On screen; in a document, also what is scrolled out of view (browsers describe the
        whole page: it is read without scrolling)."""
        return self.has(VISIBLE) and (self.has(SHOWING) or self.in_document)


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
        self._numbered_roles: set[str] = set()  # applications without GetRoleName (AccessKit)

    async def __aenter__(self) -> Accessibility:
        if sys.platform == "win32":
            raise AccessibilityUnavailable("pas d'AT-SPI sous Windows")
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

    async def properties(self, ref: Ref) -> dict[str, Any]:
        """Name and number of children. Qt does not implement GetAll: read one by one then."""
        try:
            (values,) = await self.call(ref, PROPERTIES, "GetAll", "s", (ACCESSIBLE,))
            return {key: value[1] for key, value in values.items()}
        except RuntimeError:
            ((_, name),), ((_, count),) = await asyncio.gather(
                self.call(ref, PROPERTIES, "Get", "ss", (ACCESSIBLE, "Name")),
                self.call(ref, PROPERTIES, "Get", "ss", (ACCESSIBLE, "ChildCount")),
            )
            return {"Name": name, "ChildCount": count}

    async def document_url(self, ref: Ref) -> str:
        """The address of a web page (Firefox's « DocURL »), shown or in a tab behind; "" if
        not known."""
        try:
            (url,) = await self.call(ref, DOCUMENT, "GetAttributeValue", "s", ("DocURL",))
        except Exception:
            return ""
        return str(url)

    # --- windows ---------------------------------------------------------------------------

    async def windows(self) -> list[AppWindow]:
        """Top-level windows of every application publishing its tree."""
        (apps,) = await self.call(REGISTRY, ACCESSIBLE, "GetChildren")
        found = await asyncio.gather(*(self._app_windows(tuple(app)) for app in apps))
        return [w for ws in found for w in ws]

    async def _app_windows(self, app: Ref) -> list[AppWindow]:
        try:
            props, (children,) = await asyncio.gather(
                self.properties(app),
                self.call(app, ACCESSIBLE, "GetChildren"),
            )
            app_name = props["Name"]
            infos = await asyncio.gather(*(self._title_and_state(tuple(c)) for c in children))
        except Exception:  # application gone, frozen, or with a broken tree
            return []
        return [AppWindow(app_name, title, tuple(ref), active) for ref, (title, active) in
                zip(children, infos, strict=True) if title is not None]  # fmt: skip

    async def _title_and_state(self, ref: Ref) -> tuple[str | None, bool]:
        try:
            props, (state,) = await asyncio.gather(
                self.properties(ref),
                self.call(ref, ACCESSIBLE, "GetState"),
            )
        except Exception:
            return None, False
        return props["Name"], bool(_bits(state) >> ACTIVE & 1)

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

    async def documents(self, ref: Ref, *, max_nodes: int = 3000) -> tuple[list[Node], list[Node]]:
        """The web documents of a browser window, the hidden tabs' too (``tree`` skips them:
        not shown), and its page tabs. Only the names and states: not read inside."""
        root = Node(ref)
        level, documents, tabs, count = [root], [], [], 0
        while level and count < max_nodes:
            count += len(level)
            await asyncio.gather(*(self._fill(node) for node in level))
            inside = []
            for node in level:
                if node.role.startswith("document"):
                    documents.append(node)
                    continue
                if node.role == "page tab":
                    tabs.append(node)
                inside.append(node)
            await asyncio.gather(*(self._list_children(node) for node in inside))
            level = [child for node in inside for child in node.children]
        return documents, tabs

    async def _fill(self, node: Node) -> None:
        try:
            values, role, (state,), (interfaces,) = await asyncio.gather(
                self.properties(node.ref),
                self.role(node.ref),
                self.call(node.ref, ACCESSIBLE, "GetState"),
                self.call(node.ref, ACCESSIBLE, "GetInterfaces"),
            )
        except Exception:
            return  # gone meanwhile: left empty (not shown)
        node.name = values.get("Name", "")
        node.child_count = values.get("ChildCount", 0)
        node.role, node.states, node.interfaces = role, _bits(state), list(interfaces)

    async def role(self, ref: Ref) -> str:
        """The role's name; from its number for the applications that do not name it."""
        if ref[0] not in self._numbered_roles:
            try:
                (name,) = await self.call(ref, ACCESSIBLE, "GetRoleName")
                return name
            except RuntimeError:  # D-Bus error: unknown method
                self._numbered_roles.add(ref[0])
        (number,) = await self.call(ref, ACCESSIBLE, "GetRole")
        return ROLE_NAMES[number] if 0 < number < len(ROLE_NAMES) else "unknown"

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
        inside = node.in_document or node.role.startswith("document")
        node.children = [Node(tuple(c), in_document=inside) for c in children[:MAX_CHILDREN]]

    async def _read_text(self, node: Node) -> None:
        editable = EDITABLE_TEXT in node.interfaces or node.has(EDITABLE)  # Chromium: the state only
        limit = MAX_EDITABLE_TEXT if editable else MAX_TEXT
        try:
            (text,) = await self.call(node.ref, TEXT, "GetText", "ii", (0, -1))
        except Exception:
            try:
                ((_, count),) = await self.call(node.ref, PROPERTIES, "Get", "ss", (TEXT, "CharacterCount"))
                (text,) = await self.call(node.ref, TEXT, "GetText", "ii", (0, min(count, limit)))
            except Exception:
                return
        node.text = text[:limit]

    # --- one element, and acting on it ----------------------------------------------------

    async def element(self, ref: Ref) -> Node:
        """One node, without its children (read again before acting on it)."""
        node = Node(ref)
        await self._fill(node)
        if not node.role:
            raise AccessibilityUnavailable("element gone")
        jobs = []
        if TEXT in node.interfaces:
            jobs.append(self._read_text(node))
        if ACTION in node.interfaces:
            jobs.append(self._read_actions(node))
        await asyncio.gather(*jobs)
        return node

    async def do_action(self, ref: Ref, index: int) -> bool:
        (done,) = await self.call(ref, ACTION, "DoAction", "i", (index,))
        return bool(done)

    async def set_text(self, ref: Ref, text: str) -> bool:
        (done,) = await self.call(ref, EDITABLE_TEXT, "SetTextContents", "s", (text,))
        return bool(done)

    async def select_text(self, ref: Ref, length: int, start: int = 0) -> bool:
        """Select ``length`` characters of a field from ``start`` (typing then replaces them);
        an empty selection puts the cursor there."""
        if length == 0:
            (done,) = await self.call(ref, TEXT, "SetCaretOffset", "i", (start,))
            return bool(done)
        (count,) = await self.call(ref, TEXT, "GetNSelections")
        if count:
            (done,) = await self.call(ref, TEXT, "SetSelection", "iii", (0, start, start + length))
        else:
            (done,) = await self.call(ref, TEXT, "AddSelection", "ii", (start, start + length))
        return bool(done)

    async def selection(self, ref: Ref) -> tuple[int, int, str] | None:
        """The text selected in an element: (start, end, text), None if nothing is."""
        (count,) = await self.call(ref, TEXT, "GetNSelections")
        if not count:
            return None
        start, end = await self.call(ref, TEXT, "GetSelection", "i", (0,))
        if end <= start:
            return None
        (text,) = await self.call(ref, TEXT, "GetText", "ii", (start, end))
        return start, end, text

    async def insert_text(self, ref: Ref, position: int, text: str) -> bool:
        """Insert at a character offset. The length is in bytes for GTK and Firefox (UTF-8);
        Qt takes that many characters at most: the whole text either way."""
        (done,) = await self.call(
            ref, EDITABLE_TEXT, "InsertText", "isi", (position, text, len(text.encode()))
        )
        return bool(done)

    async def delete_text(self, ref: Ref, start: int, end: int) -> bool:
        (done,) = await self.call(ref, EDITABLE_TEXT, "DeleteText", "ii", (start, end))
        return bool(done)

    async def extents(self, ref: Ref) -> tuple[int, int, int, int] | None:
        """Its place in its window (x, y, width, height), as its application counts it
        (desktop/badges.py); None if it does not say."""
        try:
            (box,) = await self.call(ref, COMPONENT, "GetExtents", "u", (1,))  # 1: in the window
        except Exception:
            return None
        return tuple(box)

    async def grab_focus(self, ref: Ref) -> bool:
        (done,) = await self.call(ref, COMPONENT, "GrabFocus")
        return bool(done)

    async def _read_actions(self, node: Node) -> None:
        """Action names. GetActions gives the translated names, empty in LibreOffice: then
        the names are asked one by one (« press »)."""
        try:
            (actions,) = await self.call(node.ref, ACTION, "GetActions")
        except Exception:
            return
        # Thunderbird names them « ;; »: no letter is no name
        names = [name if any(c.isalnum() for c in name) else "" for name, _description, _keys in actions]
        if names and not all(names):
            try:
                found = await asyncio.gather(
                    *(self.call(node.ref, ACTION, "GetName", "i", (i,)) for i in range(len(names)))
                )
                names = [name or own for name, (own,) in zip(names, found, strict=True)]
            except Exception:
                pass
        node.actions = names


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
    if sys.platform == "win32":
        raise AccessibilityUnavailable("pas d'AT-SPI sous Windows")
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
