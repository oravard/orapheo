"""Versions and release notes, shared by ``scripts/release.py`` and the update check.

A release is ``vX.Y.Z`` on GitHub: its text is the notes file ``release-notes/X.Y.Z.md``, one
section per language (``## Français``, ``## English``); a line ``<!-- orapheo:system-step -->``
says the installation needs the system part of the installer (packages, sudo), which an
automatic update cannot do.
"""

from __future__ import annotations

import re

SECTIONS = {"fr": "Français", "en": "English"}
SYSTEM_STEP_MARK = "<!-- orapheo:system-step -->"
DRAFT_MARK = "<!-- draft:"
_VERSION = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")
_HEADING = re.compile(r"^##\s+(.+?)\s*$", re.MULTILINE)


def parse_version(text: str) -> tuple[int, int, int] | None:
    """``"0.2.1"`` or ``"v0.2.1"`` → ``(0, 2, 1)``; anything else (``v0.1.0-11019ae``) → None."""
    match = _VERSION.fullmatch(text.strip())
    return (int(match[1]), int(match[2]), int(match[3])) if match else None


def bump(version: str, part: str) -> str:
    major, minor, patch = parse_version(version) or (0, 0, 0)
    if part == "major":
        return f"{major + 1}.0.0"
    if part == "minor":
        return f"{major}.{minor + 1}.0"
    if part == "patch":
        return f"{major}.{minor}.{patch + 1}"
    raise ValueError(part)


def is_newer(candidate: str, current: str) -> bool:
    new, old = parse_version(candidate), parse_version(current)
    return new is not None and old is not None and new > old


def split_notes(body: str) -> dict[str, str]:
    """The text of each language section of a release (``{"fr": …, "en": …}``), markers left out."""
    body = body.replace(SYSTEM_STEP_MARK, "")
    found: dict[str, str] = {}
    headings = list(_HEADING.finditer(body))
    for index, heading in enumerate(headings):
        end = headings[index + 1].start() if index + 1 < len(headings) else len(body)
        for language, title in SECTIONS.items():
            if heading[1].casefold() == title.casefold():
                found[language] = body[heading.end() : end].strip()
    return found


def notes_for(body: str, language: str) -> str:
    """The section in ``language``, else the English one, else the whole text."""
    sections = split_notes(body)
    return sections.get(language) or sections.get("en") or body.replace(SYSTEM_STEP_MARK, "").strip()


def needs_system_step(body: str) -> bool:
    return SYSTEM_STEP_MARK in body
