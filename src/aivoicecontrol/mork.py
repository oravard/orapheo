"""Reader for Mork files, the database format of Thunderbird's folder indexes (``*.msf``).

Only what is needed to list a folder's messages (subject, sender, date, flags) without
Thunderbird's help and without any password: the index is kept up to date by Thunderbird
itself, also for messages it did not download.

The format, as Thunderbird writes it:

- ``// …`` comments;
- dictionaries ``< … >`` of values ``(id=value)``; a dictionary opening with ``<(a=c)>`` holds
  column names, the others atoms (cell values referred to as ``^id``);
- rows ``[id:scope (^column^atom)(^column=value) …]``, a leading ``-`` replacing all the row's
  cells;
- tables ``{id:scope {(k^kind:c)…} row-ids or rows… }``, ``-id`` or ``- [row]`` removing a row
  from it;
- transactions ``@$${N{@ … @$$}N}@`` appended at the end, later values replacing earlier ones;
  an aborted one ends with ``@$$}~~}@``, and one still being written has no end: both ignored.

Values are bytes: ``$XX`` is a byte in hexadecimal, ``\\`` escapes the next character, and a
``\\`` at the end of a line continues the value on the next one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

_GROUP = re.compile(r"@\$\$\{([0-9A-Fa-f]+)\{@(.*?)@\$\$\}(\1|~~)\}@", re.S)
_GROUP_START = re.compile(r"@\$\$\{[0-9A-Fa-f]+\{@")
_ID = re.compile(r"-?[0-9A-Fa-f]+(?::(?:\^[0-9A-Fa-f]+|[A-Za-z_][\w:]*))?")


class MorkError(ValueError):
    pass


@dataclass
class Table:
    kind: str = ""
    rows: list[tuple[str, str]] = field(default_factory=list)  # (scope, id) in order, no duplicates


class Mork:
    """A Mork file read into rows and tables. Keys: ``(scope, id)``, the scope being a column
    name (« ns:msg:db:row:scope:msgs:all ») and the id in upper-case hexadecimal."""

    def __init__(self, text: str) -> None:
        self.columns: dict[str, str] = {}
        self.atoms: dict[str, str] = {}
        self.rows: dict[tuple[str, str], dict[str, str]] = {}
        self.tables: dict[tuple[str, str], Table] = {}
        self._text = _flatten_groups(text)
        self._pos = 0
        self._parse()

    @classmethod
    def read(cls, path: Path) -> Mork:
        return cls(path.read_bytes().decode("latin-1"))  # bytes kept as they are, decoded later

    def table_rows(self, kind: str) -> list[dict[str, str]]:
        """Cells of the rows of the tables of this kind (« ns:msg:db:table:kind:msgs »)."""
        return [self.rows.get(key, {}) for t in self.tables.values() if t.kind == kind for key in t.rows]

    # --- parsing -------------------------------------------------------------------------

    def _parse(self) -> None:
        text = self._text
        while True:
            self._skip()
            if self._pos >= len(text):
                return
            char = text[self._pos]
            self._pos += 1
            if char == "<":
                self._dict()
            elif char == "[":
                self._row("")
            elif char == "{":
                self._table()
            # anything else (stray characters of a damaged file): skipped

    def _skip(self) -> None:
        """Blanks and comments."""
        text, n = self._text, len(self._text)
        while self._pos < n:
            char = text[self._pos]
            if char in " \t\r\n":
                self._pos += 1
            elif text.startswith("//", self._pos):
                end = text.find("\n", self._pos)
                self._pos = n if end < 0 else end + 1
            else:
                return

    def _dict(self) -> None:
        columns = False
        text = self._text
        while True:
            self._skip()
            if self._pos >= len(text):
                return
            char = text[self._pos]
            self._pos += 1
            if char == ">":
                return
            if char == "<":  # metadictionary: its scope
                end = text.find(">", self._pos)
                if end < 0:
                    raise MorkError("dictionnaire non fermé")
                columns = "(a=c)" in text[self._pos : end].replace(" ", "")
                self._pos = end + 1
            elif char == "(":
                cell = self._cell_text()
                key, sep, value = cell.partition("=")
                if sep:
                    (self.columns if columns else self.atoms)[key.strip().upper()] = _value(value)

    def _cell_text(self) -> str:
        """Up to the closing parenthesis (not included), escapes kept for :func:`_value`."""
        text, start = self._text, self._pos
        i = start
        while i < len(text):
            char = text[i]
            if char == "\\":
                i += 2
                continue
            if char == ")":
                self._pos = i + 1
                return text[start:i]
            i += 1
        raise MorkError("cellule non fermée")

    def _header(self, default_scope: str) -> tuple[bool, str, str] | None:
        """``-id:scope`` → (cut, scope, id)."""
        self._skip()
        match = _ID.match(self._text, self._pos)
        if not match:
            return None
        self._pos = match.end()
        token = match.group()
        cut = token.startswith("-")
        ident, _, scope = token.lstrip("-").partition(":")
        return cut, self._column(scope) if scope else default_scope, ident.upper()

    def _column(self, ref: str) -> str:
        """« ^80 » or a literal name → the column's name."""
        if ref.startswith("^"):
            return self.columns.get(ref[1:].upper(), ref)
        return ref

    def _row(self, default_scope: str) -> tuple[str, str] | None:
        header = self._header(default_scope)
        if header is None:  # malformed: skip it
            self._pos = self._text.find("]", self._pos) + 1 or len(self._text)
            return None
        cut, scope, ident = header
        key = (scope, ident)
        cells = self.rows.setdefault(key, {})
        if cut:
            cells.clear()
        text = self._text
        while True:
            self._skip()
            if self._pos >= len(text):
                return key
            char = text[self._pos]
            self._pos += 1
            if char == "]":
                return key
            if char == "[":  # meta-row: not needed
                self._pos = text.find("]", self._pos) + 1 or len(text)
            elif char == "(":
                self._row_cell(cells, self._cell_text())

    def _row_cell(self, cells: dict[str, str], cell: str) -> None:
        if cell.startswith("^"):
            match = re.match(r"\^([0-9A-Fa-f]+)", cell)
            if not match:
                return
            column, rest = self._column(match.group()), cell[match.end() :]
        else:
            column, sep, rest = cell.partition("=")
            if not sep:
                return
            rest = "=" + rest
        if rest.startswith("^"):
            cells[column] = self.atoms.get(rest[1:].strip().upper(), "")
        elif rest.startswith("="):
            cells[column] = _value(rest[1:])

    def _table(self) -> None:
        header = self._header("")
        text = self._text
        if header is None:
            self._pos = _closing(text, self._pos)
            return
        cut, scope, ident = header
        table = self.tables.setdefault((scope, ident), Table())
        if cut:
            table.rows.clear()
        members = set(table.rows)
        removing = False  # a lone « - »: the next row is taken out of the table
        while True:
            self._skip()
            if self._pos >= len(text):
                return
            char = text[self._pos]
            if char == "}":
                self._pos += 1
                return
            if char == "{":  # meta-table: its kind
                end = _closing(text, self._pos + 1)
                kind = re.search(r"\(k\^([0-9A-Fa-f]+):c\)", text[self._pos : end])
                if kind:
                    table.kind = self.columns.get(kind.group(1).upper(), table.kind)
                self._pos = end
            elif char == "-" and not _ID.match(text, self._pos):
                self._pos += 1
                removing = True
            elif char == "[":
                self._pos += 1
                key = self._row(scope)
                if key is not None and removing:
                    if key in members:
                        members.discard(key)
                        table.rows.remove(key)
                elif key is not None and key not in members:
                    members.add(key)
                    table.rows.append(key)
                removing = False
            elif (ref := self._header(scope)) is not None:
                removed, row_scope, row_id = ref
                removed, removing = removed or removing, False
                key = (row_scope, row_id)
                if removed and key in members:
                    members.discard(key)
                    table.rows.remove(key)
                elif not removed and key not in members:
                    members.add(key)
                    table.rows.append(key)
            else:
                self._pos += 1  # stray character


def _closing(text: str, pos: int) -> int:
    """Position after the ``}`` closing the ``{`` just before ``pos``."""
    depth = 1
    while pos < len(text):
        char = text[pos]
        if char == "\\":
            pos += 2
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return pos + 1
        pos += 1
    return pos


def _flatten_groups(text: str) -> str:
    """Committed transactions in place, aborted ones and one being written dropped."""
    text = _GROUP.sub(lambda m: "" if m.group(3) == "~~" else m.group(2), text)
    unfinished = _GROUP_START.search(text)
    return text[: unfinished.start()] if unfinished else text


def _value(raw: str) -> str:
    """Escapes decoded; the bytes read as UTF-8 (Latin-1 if they are not)."""
    out = bytearray()
    i, n = 0, len(raw)
    while i < n:
        char = raw[i]
        if char == "\\" and i + 1 < n:
            if raw[i + 1] in "\r\n":  # line continuation
                i += 2
                while i < n and raw[i] in "\r\n \t":
                    i += 1
                continue
            out += raw[i + 1].encode("latin-1")
            i += 2
        elif char == "$" and i + 2 < n + 0 and re.fullmatch(r"[0-9A-Fa-f]{2}", raw[i + 1 : i + 3]):
            out.append(int(raw[i + 1 : i + 3], 16))
            i += 3
        else:
            out += char.encode("latin-1", errors="replace")
            i += 1
    try:
        return out.decode("utf-8")
    except UnicodeDecodeError:
        return out.decode("latin-1")
