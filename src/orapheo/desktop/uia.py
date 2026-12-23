"""Content of the windows on Windows, through UI Automation (what Windows' screen readers use).

The same interface as atspi.py (``Accessibility``, ``Node``, the AT-SPI role names, states and
interface names), so that the desktop tools work unchanged: a UI Automation control type becomes
the AT-SPI role it stands for (« Button » → « push button »), its patterns become actions
(Invoke → « click », Toggle → « toggle »…) and states.

A window's whole tree comes in one call (a cache request over the subtree), then is read in
this process. Elements have no lasting identifier (LibreOffice's have no runtime id): each one
read is kept under a number of our own (its ``Ref``) for the actions that follow.

LibreOffice publishes its paragraphs only through the older interface (MSAA): their text is
read from it, but cannot be selected or changed from here.

All calls run on one thread of their own, in COM's multithreaded apartment.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from orapheo.desktop.atspi import (
    ACTION,
    CHECKED,
    COLLAPSED,
    COMPONENT,
    EDITABLE,
    EDITABLE_TEXT,
    ENABLED,
    EXPANDABLE,
    EXPANDED,
    FOCUSED,
    MAX_CHILDREN,
    MAX_EDITABLE_TEXT,
    MAX_NODES,
    MAX_TEXT,
    PRESSED,
    SELECTED,
    SENSITIVE,
    SHOWING,
    TEXT,
    VISIBLE,
    AccessibilityUnavailable,
    AppWindow,
    Node,
    Ref,
)

log = logging.getLogger(__name__)

KEPT_ELEMENTS = 30000  # elements remembered for the actions (the oldest forgotten)

# Control type ids (UIA_*ControlTypeId) → AT-SPI role names
ROLES = {
    50000: "push button", 50001: "calendar", 50002: "check box", 50003: "combo box", 50004: "entry",
    50005: "link", 50006: "image", 50007: "list item", 50008: "list", 50009: "menu", 50010: "menu bar",
    50011: "menu item", 50012: "progress bar", 50013: "radio button", 50014: "scroll bar",
    50015: "slider", 50016: "spin button", 50017: "status bar", 50018: "page tab list",
    50019: "page tab", 50020: "label", 50021: "tool bar", 50022: "tool tip", 50023: "tree",
    50024: "tree item", 50025: "panel", 50026: "grouping", 50027: "unknown", 50028: "table",
    50029: "list item", 50030: "document web", 50031: "push button", 50032: "frame", 50033: "panel",
    50034: "header", 50035: "column header", 50036: "table", 50037: "title bar", 50038: "separator",
    50039: "panel", 50040: "tool bar",
}  # fmt: skip
EDIT, TEXT_TYPE, CUSTOM, DOCUMENT, WINDOW, MENU_ITEM = 50004, 50020, 50025, 50030, 50032, 50011
TITLE_BAR = 50037  # its value is the window's title: neither a text of its own nor a field
COMBO_BOX, SPINNER, LINK = 50003, 50016, 50005
FIELDS = {EDIT, COMBO_BOX, SPINNER, DOCUMENT}  # a value one types (a link's value is its address)
# Web pages (Chromium, Firefox): the ARIA role says more than the control type
ARIA_ROLES = {
    "heading": "heading", "paragraph": "paragraph", "article": "article", "form": "form",
    "navigation": "landmark", "main": "landmark", "banner": "landmark", "contentinfo": "landmark",
    "complementary": "landmark", "region": "landmark", "search": "landmark", "dialog": "dialog",
    "alertdialog": "dialog", "alert": "alert", "blockquote": "block quote", "cell": "table cell",
    "gridcell": "table cell", "row": "table row", "columnheader": "column header",
    "rowheader": "row header", "textbox": "entry", "searchbox": "entry", "switch": "switch",
    "tab": "page tab", "tablist": "page tab list", "listitem": "list item", "status": "status bar",
}  # fmt: skip

STATE_READONLY, STATE_FOCUSED = 0x40, 0x4  # MSAA states (LegacyIAccessible)
TOGGLE_ON = 1
EXPAND_COLLAPSED, EXPAND_LEAF = 0, 3

# A Chromium or Electron page is drawn in a child window of this class
PAGE_AREA_CLASS = "Chrome_RenderWidgetHostHWND"
PAGE_WAIT_S, PAGE_TRIES = 0.4, 5  # the page published at most 2 s after the first reading


def _has_document(node: Node) -> bool:
    return node.role.startswith("document") or any(_has_document(c) for c in node.children)


def _page_area(hwnd: int) -> bool:
    """The window shows a Chromium or Electron page (whose tree may come later)."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32")
    found = []
    name = ctypes.create_unicode_buffer(64)

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(child, _):
        user32.GetClassNameW(child, name, len(name))
        if name.value == PAGE_AREA_CLASS:
            found.append(child)
            return False
        return True

    user32.EnumChildWindows(wintypes.HWND(hwnd), visit, 0)
    return bool(found)


class _Uia:
    """UI Automation on its own thread; the elements read, under our numbers."""

    def __init__(self) -> None:
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="uia")
        self.ready = False
        self.elements: OrderedDict[str, Any] = OrderedDict()
        self.raw: dict[str, str] = {}  # the text as the program gives it (« \r » line breaks)
        self.in_document: set[str] = set()  # elements read inside a document (roles depend on it)
        self.waited: set[str] = set()  # windows whose page was waited for once (``documents``)
        self.lock = threading.Lock()

    def start(self) -> None:
        """On the UI Automation thread."""
        if self.ready:
            return
        sys.coinit_flags = 0  # COINIT_MULTITHREADED, read by comtypes when imported
        import comtypes
        import comtypes.client

        try:  # this thread, when comtypes was first imported by another one
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        except OSError as exc:
            log.debug("COM already set up on this thread: %s", exc)
        self.C = comtypes
        self.M = comtypes.client.GetModule("UIAutomationCore.dll")
        M = self.M
        self.uia = comtypes.client.CreateObject(M.CUIAutomation, interface=M.IUIAutomation)
        self.props = {
            "type": M.UIA_ControlTypePropertyId, "name": M.UIA_NamePropertyId,
            "focus": M.UIA_HasKeyboardFocusPropertyId, "enabled": M.UIA_IsEnabledPropertyId,
            "offscreen": M.UIA_IsOffscreenPropertyId, "password": M.UIA_IsPasswordPropertyId,
            "aria": M.UIA_AriaRolePropertyId, "invoke": M.UIA_IsInvokePatternAvailablePropertyId,
            "value": M.UIA_IsValuePatternAvailablePropertyId,
            "expand": M.UIA_IsExpandCollapsePatternAvailablePropertyId,
            "selitem": M.UIA_IsSelectionItemPatternAvailablePropertyId,
            "text": M.UIA_IsTextPatternAvailablePropertyId,
            "toggle": M.UIA_IsTogglePatternAvailablePropertyId,
            "toggled": M.UIA_ToggleToggleStatePropertyId,
            "selected": M.UIA_SelectionItemIsSelectedPropertyId,
            "expanded": M.UIA_ExpandCollapseExpandCollapseStatePropertyId,
            "valuetext": M.UIA_ValueValuePropertyId, "readonly": M.UIA_ValueIsReadOnlyPropertyId,
            "legacy": M.UIA_IsLegacyIAccessiblePatternAvailablePropertyId,
            "lvalue": M.UIA_LegacyIAccessibleValuePropertyId,
            "lstate": M.UIA_LegacyIAccessibleStatePropertyId,
            "laction": M.UIA_LegacyIAccessibleDefaultActionPropertyId,
            "runtime": M.UIA_RuntimeIdPropertyId,
        }  # fmt: skip
        self.subtree = self._request(M.TreeScope_Subtree)
        self.single = self._request(M.TreeScope_Element)
        self.level = self._request(M.TreeScope_Element | M.TreeScope_Children)
        self.ready = True

    def _request(self, scope: int) -> Any:
        request = self.uia.CreateCacheRequest()
        for pid in self.props.values():
            request.AddProperty(pid)
        request.TreeScope = scope
        request.TreeFilter = self.uia.ControlViewCondition
        return request

    # --- elements and our numbers ---------------------------------------------------------

    def keep(self, element: Any, path: str) -> Ref:
        """The element under a key that stays from one reading to the next (the numbers shown to
        the model are kept by key): its runtime id, else its place in the window."""
        runtime = self.get(element, "runtime", None)
        key = "r" + ".".join(str(i) for i in runtime) if isinstance(runtime, tuple) and runtime else path
        with self.lock:
            self.elements[key] = element
            self.elements.move_to_end(key)
            while len(self.elements) > KEPT_ELEMENTS:
                old, _ = self.elements.popitem(last=False)
                self.raw.pop(old, None)
                self.in_document.discard(old)
        return ("uia", key)

    def element(self, ref: Ref) -> Any:
        if ref[0] == "hwnd":
            try:
                return self.uia.ElementFromHandle(int(ref[1]))
            except Exception as exc:
                raise AccessibilityUnavailable(f"fenêtre fermée : {exc}") from exc
        with self.lock:
            found = self.elements.get(ref[1])
        if found is None:
            raise AccessibilityUnavailable("element gone")
        return found

    def get(self, element: Any, key: str, default: Any = None) -> Any:
        """A cached property; ``default`` when the element does not support it."""
        try:
            value = element.GetCachedPropertyValue(self.props[key])
        except Exception:
            return default
        if default is not None and not isinstance(value, type(default)):
            return default  # « not supported » comes as a COM object
        return value

    # --- reading --------------------------------------------------------------------------

    def tree(self, ref: Ref, max_nodes: int) -> Node:
        """The window's tree. A Chromium or Electron window not read for a while publishes its
        frame and toolbars but not yet its page: read again until the page comes (Chrome on
        Windows, 0.7 s after the first reading), else the model sees no content."""
        root = self._read(ref, max_nodes)
        if ref[0] == "hwnd" and not _has_document(root) and _page_area(int(ref[1])):
            for _ in range(PAGE_TRIES):
                time.sleep(PAGE_WAIT_S)
                root = self._read(ref, max_nodes)
                if _has_document(root):
                    break
            else:
                log.debug("Chromium page not published in window %s", ref[1])
        return root

    def _read(self, ref: Ref, max_nodes: int) -> Node:
        try:
            cached = self.element(ref).BuildUpdatedCache(self.subtree)
        except AccessibilityUnavailable:
            raise
        except Exception as exc:
            raise AccessibilityUnavailable(f"fenêtre illisible : {exc}") from exc
        budget = [max_nodes]
        root = self.node(cached, ref, False, budget, f"p{ref[1]}", root=True)
        return root or Node(ref)

    def documents(self, ref: Ref, max_nodes: int) -> tuple[list[Node], list[Node]]:
        """The web pages of a browser window and its page tabs, not read inside. Chrome only
        publishes the page of the tab shown: the tabs behind have their name alone."""
        found = self._documents(ref, max_nodes)
        if not found[0] and ref[1] not in self.waited and ref[0] == "hwnd" and _page_area(int(ref[1])):
            for _ in range(PAGE_TRIES):  # not published yet (see ``tree``); waited for once only
                time.sleep(PAGE_WAIT_S)
                found = self._documents(ref, max_nodes)
                if found[0]:
                    break
            self.waited.add(ref[1])
        return found

    def _documents(self, ref: Ref, max_nodes: int) -> tuple[list[Node], list[Node]]:
        documents, tabs, count = [], [], 0
        level = [(self.element(ref), f"p{ref[1]}")]
        while level and count < max_nodes:
            following = []
            for element, path in level:
                try:
                    children = element.BuildUpdatedCache(self.level).GetCachedChildren()
                    length = min(children.Length, MAX_CHILDREN) if children else 0
                except Exception as exc:  # gone meanwhile
                    log.debug("Part of the window not read: %s", exc)
                    continue
                for i in range(length):
                    child = children.GetElement(i)
                    place = f"{path}/{i}:{self.get(child, 'type', 0)}"
                    node = self.node(child, None, False, None, place)
                    count += 1
                    if node.role.startswith("document"):
                        documents.append(node)
                        continue
                    if node.role == "page tab":
                        tabs.append(node)
                    following.append((child, place))
            level = following
        return documents, tabs

    def document_url(self, ref: Ref) -> str:
        """A web page's address: its value."""
        value = self._value(ref)
        return (value.CurrentValue or "") if value is not None else ""

    def node(
        self,
        element: Any,
        ref: Ref | None,
        in_document: bool,
        budget: list[int] | None,
        path: str = "",
        root: bool = False,
    ) -> Node | None:
        """A node (with its children when ``budget``, counting the nodes read); ``path``: its
        place in the window, its key when it has no runtime id; ``root``: asked for by itself,
        read even off screen (the page of a minimized window)."""
        if budget is not None:
            if budget[0] <= 0:
                return None
            budget[0] -= 1
        ref = ref or self.keep(element, path)
        if in_document:
            self.in_document.add(ref[1])
        kind = self.get(element, "type", 0)
        name = self.get(element, "name", "")
        node = Node(ref, name=name, in_document=in_document)
        node.role = self._role(element, kind, in_document)
        self._states(node, element, kind)
        node.actions = self._actions(element)
        node.interfaces = [COMPONENT] + ([ACTION] if node.actions else [])
        self._text(node, element, kind)
        if budget is None or not (node.shown or root):
            return node
        try:
            children = element.GetCachedChildren()
            count = children.Length if children else 0
        except Exception:
            count = 0
        if kind == DOCUMENT and node.has(EDITABLE) and node.text:
            node.child_count = count
            return node  # an editor's text is in the node: its children only repeat it
        if not count and kind == DOCUMENT:  # a web page: the window's cache stops at its border
            try:
                children = element.BuildUpdatedCache(self.subtree).GetCachedChildren()
                count = children.Length if children else 0
            except Exception as exc:
                log.debug("Page not read: %s", exc)
        node.child_count = count
        inside = in_document or kind == DOCUMENT
        for i in range(min(count, MAX_CHILDREN)):
            child_element = children.GetElement(i)
            kind_name = f"{self.get(child_element, 'type', 0)}"
            child = self.node(child_element, None, inside, budget, f"{path}/{i}:{kind_name}")
            if child is None:
                break
            node.children.append(child)
        return node

    def _role(self, element: Any, kind: int, in_document: bool) -> str:
        aria = self.get(element, "aria", "")
        if aria in ARIA_ROLES:
            return ARIA_ROLES[aria]
        if kind == EDIT and self.get(element, "password", False):
            return "password text"
        if kind == TEXT_TYPE:
            return "static" if in_document else "label"
        if kind == CUSTOM and in_document and self.get(element, "lvalue", ""):
            return "paragraph"  # LibreOffice's paragraphs
        if kind == DOCUMENT and self._editable(element, kind):
            return "document text"
        if kind == MENU_ITEM and self.get(element, "toggle", False):
            return "check menu item"
        if kind == WINDOW and not in_document:
            return "frame"
        return ROLES.get(kind, "unknown")

    def _editable(self, element: Any, kind: int) -> bool:
        if kind not in FIELDS:
            return False
        if self.get(element, "value", False):
            return not self.get(element, "readonly", True)
        if kind in (DOCUMENT, EDIT) and self.get(element, "legacy", False):
            return not self.get(element, "lstate", STATE_READONLY) & STATE_READONLY
        return False

    def _states(self, node: Node, element: Any, kind: int) -> None:
        bits = [VISIBLE]
        if not self.get(element, "offscreen", False):
            bits.append(SHOWING)
        if self.get(element, "enabled", True):
            bits += [ENABLED, SENSITIVE]
        if self.get(element, "focus", False):
            bits.append(FOCUSED)
        if self.get(element, "toggle", False) and self.get(element, "toggled", 0) == TOGGLE_ON:
            bits += [CHECKED, PRESSED]
        if self.get(element, "selitem", False) and self.get(element, "selected", False):
            bits.append(SELECTED)
        if self.get(element, "expand", False):
            state = self.get(element, "expanded", EXPAND_LEAF)
            if state != EXPAND_LEAF:
                bits += [EXPANDABLE, COLLAPSED if state == EXPAND_COLLAPSED else EXPANDED]
        if self._editable(element, kind):
            bits.append(EDITABLE)
        node.states = sum(1 << b for b in set(bits))

    def _actions(self, element: Any) -> list[str]:
        actions = []
        if self.get(element, "invoke", False):
            actions.append("click")
        if self.get(element, "toggle", False):
            actions.append("toggle")
        if self.get(element, "selitem", False):
            actions.append("select")
        if self.get(element, "expand", False):
            state = self.get(element, "expanded", EXPAND_LEAF)
            if state != EXPAND_LEAF:
                actions.append("open" if state == EXPAND_COLLAPSED else "close")
        if not actions and self.get(element, "legacy", False) and self.get(element, "laction", ""):
            actions.append("default")
        return actions

    def _text(self, node: Node, element: Any, kind: int) -> None:
        editable = node.has(EDITABLE)
        limit = MAX_EDITABLE_TEXT if editable else MAX_TEXT
        raw = ""
        if kind in (TITLE_BAR, WINDOW):  # a window's value is its title, or Firefox's own page
            return
        if kind == DOCUMENT and not editable:  # a web page's value is its address
            if self.get(element, "text", False):
                node.interfaces.append(TEXT)
            return
        if self.get(element, "value", False) and node.role != "password text":
            raw = self.get(element, "valuetext", "")
        elif kind == DOCUMENT and editable and self.get(element, "text", False):
            raw = self._document_text(element, limit)
        elif kind in (CUSTOM, TEXT_TYPE) and not node.name:
            raw = self.get(element, "lvalue", "")  # LibreOffice's paragraphs
        if raw or self.get(element, "text", False) or self.get(element, "value", False):
            node.interfaces.append(TEXT)
        if editable and self.get(element, "value", False):
            node.interfaces.append(EDITABLE_TEXT)
        if raw:
            self.raw[node.ref[1]] = raw
        node.text = _plain(raw)[:limit]

    def _document_text(self, element: Any, limit: int) -> str:
        try:
            pattern = element.GetCurrentPattern(self.M.UIA_TextPatternId).QueryInterface(
                self.M.IUIAutomationTextPattern
            )
            return pattern.DocumentRange.GetText(limit)
        except Exception as exc:
            log.debug("Document text not read: %s", exc)
            return ""

    def fresh(self, ref: Ref) -> Node:
        try:
            element = self.element(ref).BuildUpdatedCache(self.single)
        except AccessibilityUnavailable:
            raise
        except Exception as exc:
            raise AccessibilityUnavailable(f"element gone: {exc}") from exc
        if ref[0] == "uia":
            with self.lock:
                self.elements[ref[1]] = element
        return self.node(element, ref, ref[1] in self.in_document, None)

    # --- acting ---------------------------------------------------------------------------

    def pattern(self, ref: Ref, pattern_id: int, interface: Any) -> Any:
        return self.element(ref).GetCurrentPattern(pattern_id).QueryInterface(interface)

    def do_action(self, ref: Ref, index: int) -> bool:
        M = self.M
        node = self.fresh(ref)
        if not 0 <= index < len(node.actions):
            return False
        action = node.actions[index]
        if action == "click":
            self.pattern(ref, M.UIA_InvokePatternId, M.IUIAutomationInvokePattern).Invoke()
        elif action == "toggle":
            self.pattern(ref, M.UIA_TogglePatternId, M.IUIAutomationTogglePattern).Toggle()
        elif action == "select":
            self.pattern(ref, M.UIA_SelectionItemPatternId, M.IUIAutomationSelectionItemPattern).Select()
        elif action in ("open", "close"):
            pattern = self.pattern(ref, M.UIA_ExpandCollapsePatternId, M.IUIAutomationExpandCollapsePattern)
            pattern.Expand() if action == "open" else pattern.Collapse()
        else:
            self.pattern(
                ref, M.UIA_LegacyIAccessiblePatternId, M.IUIAutomationLegacyIAccessiblePattern
            ).DoDefaultAction()
        return True

    def _value(self, ref: Ref) -> Any | None:
        try:
            return self.pattern(ref, self.M.UIA_ValuePatternId, self.M.IUIAutomationValuePattern)
        except Exception:
            return None

    def set_text(self, ref: Ref, text: str) -> bool:
        value = self._value(ref)
        if value is None or value.CurrentIsReadOnly:
            return False
        raw = value.CurrentValue
        value.SetValue(_line_breaks(text, raw))
        return True

    def replace_text(self, ref: Ref, start: int, end: int, text: str) -> bool:
        """``start`` to ``end`` (offsets in the text as read) replaced by ``text``."""
        value = self._value(ref)
        if value is None or value.CurrentIsReadOnly:
            return False
        raw = value.CurrentValue
        a, b = _raw_offset(raw, start), _raw_offset(raw, end)
        value.SetValue(raw[:a] + _line_breaks(text, raw) + raw[b:])
        return True

    def _text_pattern(self, ref: Ref) -> Any | None:
        try:
            return self.pattern(ref, self.M.UIA_TextPatternId, self.M.IUIAutomationTextPattern)
        except Exception:
            return None

    def select_text(self, ref: Ref, length: int, start: int) -> bool:
        pattern = self._text_pattern(ref)
        if pattern is None:
            return False
        M = self.M
        document = pattern.DocumentRange
        try:
            raw = document.GetText(-1)
        except Exception as exc:  # LibreOffice: no text through UI Automation
            log.debug("Text not selectable: %s", exc)
            return False
        a, b = _raw_offset(raw, start), _raw_offset(raw, start + length)
        span = document.Clone()
        span.MoveEndpointByRange(M.TextPatternRangeEndpoint_End, span, M.TextPatternRangeEndpoint_Start)
        span.MoveEndpointByUnit(M.TextPatternRangeEndpoint_End, M.TextUnit_Character, b)
        span.MoveEndpointByUnit(M.TextPatternRangeEndpoint_Start, M.TextUnit_Character, a)
        span.Select()
        return True

    def selection(self, ref: Ref) -> tuple[int, int, str] | None:
        pattern = self._text_pattern(ref)
        if pattern is None:
            return None
        M = self.M
        try:
            ranges = pattern.GetSelection()
        except Exception:
            return None
        if not ranges or not ranges.Length:
            return None
        chosen = ranges.GetElement(0)
        text = chosen.GetText(-1)
        if not text:
            return None
        before = pattern.DocumentRange.Clone()
        before.MoveEndpointByRange(M.TextPatternRangeEndpoint_End, chosen, M.TextPatternRangeEndpoint_Start)
        start = len(_plain(before.GetText(-1)))
        selected = _plain(text)
        return start, start + len(selected), selected

    def grab_focus(self, ref: Ref) -> bool:
        self.element(ref).SetFocus()
        return True


def _plain(raw: str) -> str:
    """Line breaks as « \\n » (Notepad gives « \\r », Win32 fields « \\r\\n »)."""
    return raw.replace("\r\n", "\n").replace("\r", "\n")


def _raw_offset(raw: str, index: int) -> int:
    """The offset in the program's text of ``index`` in the text as read (``_plain``)."""
    i = n = 0
    while n < index and i < len(raw):
        i += 2 if raw.startswith("\r\n", i) else 1
        n += 1
    return i


def _line_breaks(text: str, raw: str) -> str:
    """Line breaks written as the program writes them."""
    if "\r\n" in raw:
        return text.replace("\r\n", "\n").replace("\n", "\r\n")
    if "\r" in raw:
        return text.replace("\r\n", "\n").replace("\n", "\r")
    return text


_uia: _Uia | None = None
_uia_lock = threading.Lock()


def _instance() -> _Uia:
    global _uia
    with _uia_lock:
        if _uia is None:
            _uia = _Uia()
        return _uia


def focus_window(hwnd: int) -> None:
    """Give a window the focus through UI Automation (from any thread, waits for it)."""
    uia = _instance()

    def focus() -> None:
        uia.start()
        uia.uia.ElementFromHandle(hwnd).SetFocus()

    uia.executor.submit(focus).result(timeout=5)


class Accessibility:
    """The interface of atspi.Accessibility, through UI Automation."""

    async def __aenter__(self) -> Accessibility:
        self._uia = _instance()
        try:
            await self._call(self._uia.start)
        except AccessibilityUnavailable:
            raise
        except Exception as exc:
            raise AccessibilityUnavailable(f"UI Automation indisponible : {exc}") from exc
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def _call(self, function, *args):
        loop = asyncio.get_running_loop()
        try:
            return await loop.run_in_executor(self._uia.executor, function, *args)
        except (AccessibilityUnavailable, TimeoutError):
            raise
        except OSError as exc:  # COMError: the element or its program is gone
            raise RuntimeError(str(exc)) from exc

    async def windows(self) -> list[AppWindow]:
        from orapheo.desktop.wayland import WindowsUnavailable, list_windows

        try:
            windows = await asyncio.to_thread(list_windows)
        except (WindowsUnavailable, OSError) as exc:
            raise AccessibilityUnavailable(str(exc)) from exc
        return [AppWindow(w.app_id, w.title, ("hwnd", w.id), w.active) for w in windows]

    async def tree(self, ref: Ref, *, max_nodes: int = MAX_NODES) -> Node:
        return await self._call(self._uia.tree, ref, max_nodes)

    async def documents(self, ref: Ref, *, max_nodes: int = 3000) -> tuple[list[Node], list[Node]]:
        return await self._call(self._uia.documents, ref, max_nodes)

    async def document_url(self, ref: Ref) -> str:
        """The address of a web page; "" if not known (a tab behind has no page published)."""
        try:
            return str(await self._call(self._uia.document_url, ref))
        except Exception:
            return ""

    async def element(self, ref: Ref) -> Node:
        return await self._call(self._uia.fresh, ref)

    async def do_action(self, ref: Ref, index: int) -> bool:
        return await self._call(self._uia.do_action, ref, index)

    async def set_text(self, ref: Ref, text: str) -> bool:
        return await self._call(self._uia.set_text, ref, text)

    async def select_text(self, ref: Ref, length: int, start: int = 0) -> bool:
        return await self._call(self._uia.select_text, ref, length, start)

    async def selection(self, ref: Ref) -> tuple[int, int, str] | None:
        return await self._call(self._uia.selection, ref)

    async def insert_text(self, ref: Ref, position: int, text: str) -> bool:
        return await self._call(self._uia.replace_text, ref, position, position, text)

    async def delete_text(self, ref: Ref, start: int, end: int) -> bool:
        return await self._call(self._uia.replace_text, ref, start, end, "")

    async def grab_focus(self, ref: Ref) -> bool:
        return await self._call(self._uia.grab_focus, ref)
