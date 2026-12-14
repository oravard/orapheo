"""An accessibility tree written for a language model: short, numbered, without repetitions.

A window holds hundreds of nodes, most of them layout (sections, panels, fillers). Kept:
what can be used (buttons, links, fields, menus, tabs…), text (headings, paragraphs, labels)
and named containers (toolbars, dialogs, documents), indented under each other::

    [1] frame « guide_ia.odt — LibreOffice Writer »
      [2] tool bar « Standard »
        [3] push button « Enregistrer »
      [4] document text « guide_ia » (modifiable)
        [5] paragraph : Avant de créer quoi que ce soit, il faut chercher…

Links inside a paragraph are written in its text, with their number:
``paragraph : Les [12 ponts antiques] sont trois [13 ponts de bois]…``.
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass, field

from aivoicecontrol.desktop.atspi import (
    CHECKED,
    COLLAPSED,
    EDITABLE,
    EDITABLE_TEXT,
    ENABLED,
    EXPANDABLE,
    EXPANDED,
    FOCUSED,
    PRESSED,
    SELECTED,
    SENSITIVE,
    Node,
    Ref,
)

INTERACTIVE = {
    "push button", "button", "toggle button", "check box", "radio button", "switch", "menu item",
    "check menu item", "radio menu item", "menu", "combo box", "entry", "password text", "text",
    "text box", "search box", "spin button", "slider", "link", "page tab", "list item", "tree item",
    "table cell", "column header", "row header",
}  # fmt: skip
TEXTUAL = {
    "heading", "label", "paragraph", "static", "caption", "status bar", "alert", "notification",
    "tool tip", "title bar", "description term", "description value", "block quote", "article",
}  # fmt: skip
NAMED_CONTAINERS = {
    "dialog", "file chooser", "window", "frame", "alert dialog", "tool bar", "menu bar", "page tab list",
    "list", "list box", "tree", "tree table", "table", "form", "landmark", "panel", "section", "grouping",
    "scroll pane", "split pane", "internal frame", "group",
}  # fmt: skip
# Pages read only for what can be used (« controls only »: [desktop] buttons_only, pages that
# may show pupils' data): no text, no field's value, no table or list content, no heading.
CONTROLS = {
    "push button", "button", "toggle button", "check box", "radio button", "switch", "menu item",
    "check menu item", "radio menu item", "menu", "combo box", "entry", "password text",
    "search box", "spin button", "slider", "link", "page tab",
}  # fmt: skip
CONTROL_CONTAINERS = {"frame", "window", "dialog", "alert dialog", "file chooser", "tool bar",
                      "menu bar", "page tab list"}  # fmt: skip
WRAPPERS = {"list item", "table cell", "section", "panel", "grouping", "landmark", "group"}
# Containers that may hold text of their own: an HTML mail written in <div> (Thunderbird) has
# its text, links included, in sections, without any paragraph.
TEXT_CONTAINERS = {"section", "panel", "grouping", "group", "landmark", "form"}
EMPTY_WITHOUT_TEXT = {"text", "text box", "table cell", "list item", "image"}
# Multi-line editable fields (the body of a text editor): their content is written line by line.
FIELD_ROLES = {"text", "text box", "entry", "document text"}
UNNAMED_FIELD = "texte du document"  # name given to such a field without one, to designate it
MAX_FIELD_LINE = 1000
INLINE_ROLES = {"link", "static", "text", "superscript", "subscript", "emphasis", "strong", "mark",
                "content deletion", "content insertion", "code", "time"}  # fmt: skip

EMBEDDED = "￼"  # object replacement character: a child object in the parent's text
INVISIBLE = re.compile("[\u200b-\u200f\u2060\ufeff\u00ad\ue000-\uf8ff]")  # invisible, private-use icons
MAX_LABEL = 160
MAX_TEXT = 300


def clean(text: str) -> str:
    return " ".join(INVISIBLE.sub("", text).split())


def shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def fold(text: str) -> str:
    """Lower case without accents, for searching."""
    decomposed = unicodedata.normalize("NFD", text.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


@dataclass
class Item:
    """One line: its parts are text, or (ref, text) for an element numbered within the line."""

    depth: int
    ref: Ref
    parts: list[str | tuple[Ref, str]]
    search: str  # folded text of the line, for queries
    name: str = ""
    role: str = ""
    actionable: bool = False
    content: bool = False  # a line of a multi-line field's text: written without a number


@dataclass
class Rendered:
    text: str
    refs: dict[int, Ref] = field(default_factory=dict)  # element number -> node
    shown: int = 0
    total: int = 0
    hidden_tabs: int = 0
    parts: int = 1


class _Builder:
    def __init__(self, hide_background_tabs: bool, query: str, controls_only: bool = False) -> None:
        self.hide_tabs = hide_background_tabs
        self.controls_only = controls_only
        self.query = [w for w in fold(query).split() if w]
        self.hidden_tabs = 0
        self.fields: set[str] = set()  # multi-line texts already written (an editor's minimap)

    def visit(self, node: Node, depth: int, is_root: bool = False, inherited: str = "") -> list[Item]:
        """Lines of a node and its subtree; ``inherited``: the name of a container holding only
        this node (Writer's sidebar: a named panel around an unnamed button)."""
        if not is_root and not node.shown:
            return []
        name = clean(node.name)
        role = node.role
        if role == "page tab" and self.hide_tabs and not node.has(SELECTED) and not self._matches(name):
            self.hidden_tabs += 1
            return []
        lines = None if self.controls_only else _field_lines(node)
        if lines is not None:
            if node.text in self.fields:  # the same text again: an overview of the editor
                return []
            self.fields.add(node.text)
            name = name or UNNAMED_FIELD
        if lines is not None or self.controls_only:  # controls only: no text, links read apart
            text, inline, inlined = "", [], set()
        else:
            text, inline, inlined = self._text(node)
        if not name and not text and node.role in INTERACTIVE:
            name = _content_name(node) or inherited
        line_text = "" if role == "password text" else text
        kept = is_root or self._kept(node, name, line_text)
        child_depth = depth + 1 if kept else depth
        children: list[Item] = []
        visible = [c for c in node.children if c.shown and id(c) not in inlined]
        if lines is not None:  # the field's text, repeated by a child (Chromium)
            visible = [c for c in visible if c.role not in INLINE_ROLES]
        passed = name if role in WRAPPERS and len(visible) == 1 else ""
        label = ""  # a field without a name takes the label just before it (« Rechercher : »)
        for child in visible:
            children += self.visit(child, child_depth, inherited=passed or label)
            label = clean(child.name).rstrip(" :") if child.role == "label" else ""
        if not kept:
            return children
        item = self._item(node, depth, name, line_text, inline)
        children = self._drop_echoes(item, children)
        if role.startswith("document") and lines is None and not line_text and not node.children:
            item.parts.append(" (vide)")  # nothing published inside: said, not left to guess
        if lines:
            content = [Item(depth + 1, node.ref, [line], fold(line), content=True) for line in lines]
            return [item, *content, *children]
        if not is_root and role in WRAPPERS and len(children) == 1 and children[0].depth == depth + 1:
            only = children[0]
            if not name or name == only.name or name == clean(" ".join(_plain(only.parts))):
                only.depth = depth  # a list item around its link: the link alone
                return [only]
        return [item, *children]

    def _kept(self, node: Node, name: str, text: str) -> bool:
        role = node.role
        if role.startswith("document"):
            return True
        if self.controls_only:
            return bool(name) and (role in CONTROLS or role in CONTROL_CONTAINERS)
        if role in INTERACTIVE:
            return bool(name or text)  # an element without a name cannot be designated
        if role in TEXTUAL:
            return bool(name or text)
        if role in TEXT_CONTAINERS and text and node.in_document:  # outside: echoes (a mail list's cells)
            return True
        return role in NAMED_CONTAINERS and bool(name)

    def _text(self, node: Node) -> tuple[str, list[str | tuple[Ref, str]], set[int]]:
        """The node's text, its embedded children written in place (links numbered)."""
        raw = INVISIBLE.sub("", node.text)
        if EMBEDDED not in raw:
            text = clean(raw)
            return text, [shorten(text, MAX_TEXT)] if text else [], set()
        pieces = raw.split(EMBEDDED)
        if len(pieces) - 1 != len(node.children):  # unknown layout: drop the markers
            text = clean(raw.replace(EMBEDDED, " "))
            return text, [shorten(text, MAX_TEXT)] if text else [], set()
        parts: list[str | tuple[Ref, str]] = []
        inlined: set[int] = set()
        budget = MAX_TEXT
        for piece, child in zip(pieces, [*node.children, None], strict=True):
            if piece and budget > 0:
                parts.append(piece[:budget])
                budget -= len(piece)
            if child is None or not _inline(child):
                continue  # a block (list, image, a field…): written on its own line
            inlined.add(id(child))
            child_text = _inline_text(child)
            if child_text and budget > 0:
                clickable = child.role == "link" or (bool(child.actions) and child.role != "static")
                parts.append((child.ref, shorten(child_text, 60)) if clickable else child_text)
                budget -= len(child_text)
        merged = _merge_spaces(parts)
        links = [p for p in merged if not isinstance(p, str)]
        if len(links) == 1 and not clean("".join(p for p in merged if isinstance(p, str))):
            return "", [], set()  # only a link (list item, table cell…): the link itself is written
        text = clean("".join(_plain(merged)))
        if budget <= 0:
            merged.append("…")
        return text, merged if text else [], inlined

    def _item(self, node: Node, depth: int, name: str, text: str, inline: list) -> Item:
        role = node.role
        parts: list[str | tuple[Ref, str]] = [role]
        if name:
            parts.append(f" « {shorten(name, MAX_LABEL)} »")
        if text and text != name:
            parts += [" : ", *inline]
        flags = []
        if node.has(FOCUSED):
            flags.append("focus")
        if role == "page tab" and node.has(SELECTED):
            flags.append("affiché")
        elif node.has(CHECKED) or node.has(PRESSED) or (node.has(SELECTED) and role == "radio button"):
            flags.append("coché")
        if node.has(EXPANDABLE):
            flags.append("ouvert" if node.has(EXPANDED) else "fermé" if node.has(COLLAPSED) else "")
        if role in INTERACTIVE and not node.has(ENABLED) and not node.has(SENSITIVE):
            flags.append("inactif")
        if node.has(EDITABLE) and role != "password text":
            flags.append("modifiable")
        if role == "password text":
            flags.append("contenu non lu")
        flags = [f for f in flags if f]
        if flags:
            parts.append(f" ({', '.join(flags)})")
        search = fold(f"{name} {text}")
        return Item(depth, node.ref, parts, search, name, role, any(node.actions))

    @staticmethod
    def _drop_echoes(parent: Item, children: list[Item]) -> list[Item]:
        """Labels repeating their parent or the element just before them (a radio button and
        its label, a button and its text), and later copies of an element without action."""
        kept: list[Item] = []
        seen: set[tuple[str, str]] = set()
        for item in children:
            label = item.name or clean(" ".join(_plain(item.parts[1:])))
            echo = (
                item.role in TEXTUAL and label and (label == parent.name or (kept and label == kept[-1].name))
            )
            if echo:
                continue
            key = (item.role, label)
            if item.depth == parent.depth + 1 and label and key in seen and not item.actionable:
                continue  # Writer's menus, listed a second time without action
            if item.depth == parent.depth + 1:
                seen.add(key)
            kept.append(item)
        return kept

    def _matches(self, text: str) -> bool:
        return bool(self.query) and all(w in fold(text) for w in self.query)


def _inline_text(node: Node) -> str:
    """What a word inside a paragraph shows (« 1ᵉʳ » for an abbreviation named « 1ᵉʳ siècle »)."""
    raw = INVISIBLE.sub("", node.text)
    if raw.strip(EMBEDDED + " "):
        pieces = raw.split(EMBEDDED)
        if len(pieces) - 1 == len(node.children):
            inner = [_inline_text(c) for c in node.children] + [""]
            raw = "".join(p + i for p, i in zip(pieces, inner, strict=True))
        return clean(raw.replace(EMBEDDED, " "))
    return clean(node.name) or _content_name(node)


def _content_name(node: Node, depth: int = 3) -> str:
    """The name of what an unnamed button holds (an image named « Enregistrer »…)."""
    for child in node.children:
        if child.shown:
            found = clean(child.name) or (_content_name(child, depth - 1) if depth > 1 else "")
            if found:
                return found
    return ""


def _inline(node: Node) -> bool:
    """Written inside its parent's text: an inline role holding no field nor button (VSCodium's
    editor sits under a « static »)."""
    if node.role not in INLINE_ROLES:
        return False
    return not any(c.shown and _holds_controls(c) for c in node.children)


def _holds_controls(node: Node) -> bool:
    if node.role in INTERACTIVE and node.role not in INLINE_ROLES:
        return True
    return any(c.shown and _holds_controls(c) for c in node.children)


def _field_lines(node: Node) -> list[str] | None:
    """The lines of a multi-line editable field, None for any other node."""
    raw = INVISIBLE.sub("", node.text)
    editable = EDITABLE_TEXT in node.interfaces or node.has(EDITABLE)
    if node.role not in FIELD_ROLES or not editable or "\n" not in raw.strip() or EMBEDDED in raw:
        return None
    return [shorten(line.rstrip(), MAX_FIELD_LINE) for line in raw.strip("\n").split("\n")]


def _has_visible_children(node: Node) -> bool:
    return any(c.shown for c in node.children)


def _plain(parts: list[str | tuple[Ref, str]]) -> list[str]:
    return [p if isinstance(p, str) else p[1] for p in parts]


def _merge_spaces(parts: list[str | tuple[Ref, str]]) -> list[str | tuple[Ref, str]]:
    merged: list[str | tuple[Ref, str]] = []
    for part in parts:
        if isinstance(part, str):
            part = re.sub(r"\s+", " ", part)
            if merged and isinstance(merged[-1], str):
                merged[-1] += part
                continue
        merged.append(part)
    if merged and isinstance(merged[0], str):
        merged[0] = merged[0].lstrip()
    return merged


class Numbers:
    """Element numbers of one window, kept from one reading to the next: after an action, the
    elements still there keep their number, new ones get the next free numbers."""

    def __init__(self) -> None:
        self.by_ref: dict[Ref, int] = {}
        self.refs: dict[int, Ref] = {}

    def number(self, ref: Ref) -> tuple[int, bool]:
        """(number, newly given)."""
        if ref in self.by_ref:
            return self.by_ref[ref], False
        n = max(self.refs, default=0) + 1
        self.by_ref[ref], self.refs[n] = n, ref
        return n, True

    def forget(self, ref: Ref) -> None:
        n = self.by_ref.pop(ref)
        del self.refs[n]


def render(
    root: Node,
    *,
    query: str = "",
    max_chars: int = 6000,
    hide_background_tabs: bool = True,
    numbers: Numbers | None = None,
    part: int = 1,
    controls_only: bool = False,
) -> Rendered:
    """Write the visible tree of a window; ``query`` keeps the lines containing all its words
    (with their containers, for context). ``numbers``: those of earlier readings of the window.
    A long window (a whole web page) is cut in parts of about ``max_chars``: ``part`` chooses.
    ``controls_only``: only what can be used (buttons, links, tabs, menus, fields' names), for
    a page whose content must not leave the computer."""
    numbers = numbers if numbers is not None else Numbers()
    builder = _Builder(hide_background_tabs, query, controls_only)
    items = builder.visit(root, 0, is_root=True)
    total = len(items)
    if builder.query:
        items = _with_ancestors(items, [builder._matches(it.search) for it in items])
    chunks = _chunks(items, max_chars)
    part = min(max(part, 1), len(chunks))
    lines: list[str] = []
    refs: dict[int, Ref] = {}
    for item in chunks[part - 1]:

        def number(ref: Ref) -> int:
            n, _ = numbers.number(ref)
            refs[n] = ref
            return n

        if item.content:
            lines.append("  " * min(item.depth, 12) + "| " + item.parts[0])
            continue
        own = number(item.ref)
        line_parts = [p if isinstance(p, str) else f"[{number(p[0])} {p[1]}]" for p in item.parts]
        lines.append("  " * min(item.depth, 12) + f"[{own}] " + "".join(line_parts))
    if len(chunks) > 1:
        follow = f"la suite avec part={part + 1}" if part < len(chunks) else "fin de la fenêtre"
        lines.append(f"(partie {part}/{len(chunks)} : {follow})")
    if controls_only:
        lines.append(
            "(Page lue seulement pour ses boutons, liens et champs, sans ses textes : ses données "
            "ne sont pas transmises. Ne pas en déduire ce qu'elle affiche.)"
        )
    if builder.hidden_tabs:
        lines.append(
            f"({builder.hidden_tabs} autre(s) onglet(s), titres non transmis : les chercher avec « query ».)"
        )
    return Rendered("\n".join(lines), refs, len(chunks[part - 1]), total, builder.hidden_tabs, len(chunks))


def _chunks(items: list[Item], max_chars: int) -> list[list[Item]]:
    """Items cut in parts of about ``max_chars`` (numbers not known yet: their size guessed)."""
    chunks: list[list[Item]] = [[]]
    size = 0
    for item in items:
        length = (
            2 * min(item.depth, 12)
            + 7
            + sum(len(p) if isinstance(p, str) else len(p[1]) + 7 for p in item.parts)
        )
        if size + length > max_chars and chunks[-1]:
            chunks.append([])
            size = 0
        chunks[-1].append(item)
        size += length + 1
    return chunks


def _with_ancestors(items: list[Item], matches: list[bool]) -> list[Item]:
    keep = set()
    for i, matched in enumerate(matches):
        if not matched:
            continue
        keep.add(i)
        depth = items[i].depth
        for j in range(i - 1, -1, -1):  # containers above it
            if items[j].depth < depth:
                keep.add(j)
                depth = items[j].depth
                if depth == 0:
                    break
    return [it for i, it in enumerate(items) if i in keep]


ELEMENT_LINE = re.compile(r"^\s*\[\d+\] ")
CONTENT_LINE = re.compile(r"^\s*\| ")  # a line of a multi-line field's text
MOSTLY_NEW = 0.6  # beyond this share of changed lines, the whole window is given again


def _unnumbered(line: str) -> str:
    """A line compared between readings: without numbers, nor the focus (it moves with each
    action and is not a change worth telling)."""
    line = re.sub(r"\[\d+ ", "[", ELEMENT_LINE.sub(lambda m: m.group(0).split("[")[0], line))
    return re.sub(r" \(focus\)$", "", line.replace("(focus, ", "("))


def changes(before: str, after: str, max_chars: int = 3000) -> str | None:
    """What changed between two readings of a window, the new lines with their numbers;
    "" when nothing changed, None when most of it did (a new page: read it whole)."""
    old = [line for line in before.splitlines() if ELEMENT_LINE.match(line) or CONTENT_LINE.match(line)]
    new = [line for line in after.splitlines() if ELEMENT_LINE.match(line) or CONTENT_LINE.match(line)]
    a, b = [_unnumbered(line) for line in old], [_unnumbered(line) for line in new]
    added: list[str] = []
    modified: list[str] = []
    removed: list[str] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "replace":
            paired = min(i2 - i1, j2 - j1)
            modified += new[j1 : j1 + paired]
            removed += a[i1 + paired : i2]
            added += new[j1 + paired : j2]
        elif tag == "delete":
            removed += a[i1:i2]
        elif tag == "insert":
            added += new[j1:j2]
    if not (added or modified or removed):
        return ""
    if len(added) + len(modified) > MOSTLY_NEW * len(new):
        return None
    parts = []
    budget = max_chars
    for title, lines in (("Modifié", modified), ("Apparu", added)):
        if not lines:
            continue
        shown = []
        for line in lines:
            if len(line) > budget:
                shown.append(f"… et {len(lines) - len(shown)} autre(s)")
                break
            shown.append(line)
            budget -= len(line) + 1
        parts.append(f"{title} :\n" + "\n".join(shown))
    if removed:
        listed = "\n".join(f"  − {line.strip()}" for line in removed[:5])
        more = f"\n  … et {len(removed) - 5} autre(s)" if len(removed) > 5 else ""
        parts.append(f"Disparu ({len(removed)}) :\n{listed}{more}")
    return "\n".join(parts)
