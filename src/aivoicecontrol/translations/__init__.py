"""Translation of what the user sees and hears: windows, menus, notifications, spoken sentences.

The text in the code is French; each other language has a gettext catalog here, ``<code>.po``
(« en.po »), read as it is (no compiled .mo: a translator edits the file and restarts the
assistant). ``messages.pot`` lists every text to translate, with the English one as a note
(scripts/i18n.py makes it; a new language starts as a copy of it, opened in Poedit for
instance).

In the code: ``tr("Texte")`` where the text is shown or said, ``N_("Texte")`` for a text kept
in a table made at import (translated where it is shown, with ``tr(label)``), ``ntr()`` for a
text depending on a number. Placeholders are named (« {name} ») and filled after the
translation: ``tr("Je lance {name}.").format(name=…)``. Not the usual ``_``: the code uses
``_`` for values it drops (« key, _, value = … »), which would hide it.

What the language model reads (prompts, tool descriptions and results) stays French: models
read it well, and the prompt asks them to answer in the user's language.
"""

from __future__ import annotations

import ast
import gettext
import logging
import re
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)

FOLDER = Path(__file__).parent
SOURCE_LANGUAGE = "fr"  # the code's own texts
FALLBACK = "en"  # a language without a catalog of its own (« de », « nl »)


class Catalog:
    """The translations of one ``.po`` file: msgid → msgstr (plurals: a tuple)."""

    def __init__(self, entries: dict[str, str | tuple[str, ...]], plural: Callable[[int], int]) -> None:
        self.entries = entries
        self.plural = plural

    def text(self, message: str) -> str:
        found = self.entries.get(message)
        if isinstance(found, str) and found:
            return found
        return message

    def plural_text(self, singular: str, plural: str, n: int) -> str:
        found = self.entries.get(singular)
        if isinstance(found, tuple):
            index = self.plural(n)
            if 0 <= index < len(found) and found[index]:
                return found[index]
        return singular if n == 1 else plural


def _unquote(text: str) -> str:
    return ast.literal_eval(text) if text.startswith('"') else ""


def parse_po(text: str) -> tuple[dict[str, str | tuple[str, ...]], dict[str, str]]:
    """(translations, header fields) of a .po file; fuzzy and obsolete entries left out."""
    entries: dict[str, str | tuple[str, ...]] = {}
    header: dict[str, str] = {}
    fields: dict[str, str] = {}
    flags = ""
    current = ""

    def flush() -> None:
        nonlocal fields, flags
        if "msgid" in fields and "fuzzy" not in flags:
            msgid = fields["msgid"]
            if "msgctxt" in fields:
                msgid = f"{fields['msgctxt']}\x04{msgid}"
            if "msgid_plural" in fields:
                forms = []
                i = 0
                while f"msgstr[{i}]" in fields:
                    forms.append(fields[f"msgstr[{i}]"])
                    i += 1
                entries[msgid] = tuple(forms)
            elif msgid == "":
                for line in fields.get("msgstr", "").splitlines():
                    key, _, value = line.partition(":")
                    header[key.strip().lower()] = value.strip()
            else:
                entries[msgid] = fields.get("msgstr", "")
        fields, flags = {}, ""

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            flush()
            current = ""
            continue
        if line.startswith("#~"):  # obsolete
            continue
        if line.startswith("#,"):
            if fields:
                flush()
            flags += line[2:]
            continue
        if line.startswith("#"):
            continue
        if line.startswith('"'):
            if current:
                fields[current] += _unquote(line)
            continue
        key, _, value = line.partition(" ")
        if (
            key in ("msgctxt", "msgid")
            and "msgid" in fields
            and ("msgstr" in fields or "msgstr[0]" in fields)
        ):
            flush()  # entries without a blank line between them
        current = key
        fields[key] = _unquote(value.strip())
    flush()
    return entries, header


def _plural_rule(header: dict[str, str]) -> Callable[[int], int]:
    forms = header.get("plural-forms", "")
    m = re.search(r"plural=([^;]+)", forms)
    if m:
        try:
            return gettext.c2py(m.group(1).strip())
        except (ValueError, SyntaxError):
            log.warning("Unreadable Plural-Forms: %s", forms)
    return lambda n: int(n != 1)


def load_catalog(path: Path) -> Catalog:
    entries, header = parse_po(path.read_text(encoding="utf-8"))
    return Catalog(entries, _plural_rule(header))


_catalog: Catalog | None = None
_language = SOURCE_LANGUAGE


def set_language(language: str) -> None:
    """Translate into ``language`` from now on (the application's, from its settings)."""
    global _catalog, _language
    _language = language
    if language == SOURCE_LANGUAGE:
        _catalog = None
        return
    path = FOLDER / f"{language}.po"
    if not path.exists():
        path = FOLDER / f"{FALLBACK}.po"
    try:
        _catalog = load_catalog(path)
    except (OSError, ValueError, SyntaxError):
        log.exception("Translations not read: %s", path)
        _catalog = None


def language() -> str:
    return _language


def tr(message: str) -> str:
    return _catalog.text(message) if _catalog is not None else message


def N_(message: str) -> str:
    """A text to translate, kept as it is here (translated where it is used, with ``tr``)."""
    return message


def ntr(singular: str, plural: str, n: int) -> str:
    if _catalog is not None:
        return _catalog.plural_text(singular, plural, n)
    return singular if n == 1 else plural


__all__ = ["N_", "language", "load_catalog", "ntr", "parse_po", "set_language", "tr"]
