"""The user's standard folders (XDG user dirs: Documents, Téléchargements…) and path helpers.

Paths shown to the language model are written with ``~``: the user name is never sent.
"""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path

# XDG key -> other names the model or the user may use for that folder
ALIASES = {
    "DESKTOP": ["desktop", "bureau"],
    "DOWNLOAD": ["downloads", "download", "telechargements", "telechargement"],
    "DOCUMENTS": ["documents", "docs"],
    "PICTURES": ["pictures", "images", "photos"],
    "VIDEOS": ["videos", "video"],
    "MUSIC": ["music", "musique"],
    "TEMPLATES": ["templates", "modeles"],
    "PUBLICSHARE": ["public"],
}


def normalize(text: str) -> str:
    """Lowercase, without accents: « Téléchargements » and "telechargements" compare equal."""
    decomposed = unicodedata.normalize("NFD", text.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def user_dirs(home: Path | None = None) -> dict[str, str]:
    """XDG key (DOCUMENTS, DOWNLOAD…) -> folder name relative to the home folder, existing ones only."""
    home = home or Path.home()
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "user-dirs.dirs"
    try:
        text = config.read_text(encoding="utf-8")
    except OSError:
        return {}
    found: dict[str, str] = {}
    for key, value in re.findall(r'^XDG_(\w+)_DIR="\$HOME/([^"]+)"', text, re.MULTILINE):
        value = value.rstrip("/")
        if value and value not in found.values() and (home / value).is_dir():
            found[key] = value
    return found


def display_path(path: Path, home: Path | None = None) -> str:
    """``~/Documents/x.pdf`` rather than ``/home/<user>/Documents/x.pdf``."""
    home = home or Path.home()
    try:
        rel = path.relative_to(home)
    except ValueError:
        return str(path)
    return "~" if rel == Path(".") else f"~/{rel}"


def resolve_user_path(text: str, home: Path | None = None) -> Path:
    """Turn a path given by the model into a real path.

    Accepts ``~/…``, paths relative to the home folder, absolute paths, and tolerates case,
    missing accents and English names of the standard folders ("Downloads/x.pdf"). Returns
    the best guess (possibly non-existent).
    """
    home = home or Path.home()
    text = text.strip().strip("\"'")
    if text in ("", "~"):
        return home
    if text.startswith("~/"):
        text = text[2:]
    path = Path(text)
    if not path.is_absolute():
        path = home / path
    if path.exists():
        return path
    # Walk down from the deepest existing parent, matching names loosely.
    parts = path.parts
    current = Path(parts[0])
    for i, part in enumerate(parts[1:], start=1):
        candidate = current / part
        if not candidate.exists():
            candidate = _loose_child(current, part, home) or candidate
        if not candidate.exists():
            return candidate.joinpath(*parts[i + 1 :])
        current = candidate
    return current


def _loose_child(folder: Path, name: str, home: Path) -> Path | None:
    wanted = normalize(name)
    if folder == home:
        for key, value in user_dirs(home).items():
            if wanted in ALIASES.get(key, []) or wanted == normalize(value):
                return home / value
    try:
        for child in folder.iterdir():
            if normalize(child.name) == wanted:
                return child
    except OSError:
        pass
    return None
