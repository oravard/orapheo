"""The user's standard folders (XDG user dirs: Documents, Téléchargements…) and path helpers.

Paths shown to the language model are written with ``~``: the user name is never sent.
"""

from __future__ import annotations

import contextlib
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


# Typographic dashes and spaces, as models write them (« lettre‑mairie.doc » with U+2011)
PLAIN_CHARS = str.maketrans(
    {
        **dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-"),
        **dict.fromkeys("\u00a0\u2007\u202f", " "),
    }
)


def normalize(text: str) -> str:
    """Lowercase, without accents, plain dashes and spaces: « Téléchargements » and
    "telechargements" compare equal, so do « lettre‑mairie » and "lettre-mairie"."""
    decomposed = unicodedata.normalize("NFD", text.casefold().translate(PLAIN_CHARS))
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def user_dirs(home: Path | None = None) -> dict[str, str]:
    """XDG key (DOCUMENTS, DOWNLOAD…) -> folder name relative to the home folder, existing ones
    only. Windows: its Known Folders (« OneDrive/Documents » when OneDrive keeps them), unless
    an XDG ``user-dirs.dirs`` is there (tests)."""
    home = home or Path.home()
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "user-dirs.dirs"
    try:
        text = config.read_text(encoding="utf-8")
    except OSError:
        if os.name == "nt":
            from aivoicecontrol.platform.windows.shell import usual_folders

            return usual_folders(home)
        return {}
    found: dict[str, str] = {}
    for key, value in re.findall(r'^XDG_(\w+)_DIR="\$HOME/([^"]+)"', text, re.MULTILINE):
        value = value.rstrip("/")
        if value and value not in found.values() and (home / value).is_dir():
            found[key] = value
    return found


def is_hidden(entry: os.DirEntry | Path) -> bool:
    """A hidden file or folder: its name starts with a dot; on Windows also one marked hidden
    or system (AppData, the « Application Data » junctions…)."""
    if entry.name.startswith("."):
        return True
    if os.name != "nt":
        return False
    from aivoicecontrol.platform.windows.shell import is_hidden as marked

    if isinstance(entry, os.DirEntry):
        try:
            return marked(entry.path, entry.stat(follow_symlinks=False).st_file_attributes)
        except OSError:
            return False
    return marked(entry)


def display_path(path: Path, home: Path | None = None) -> str:
    """``~/Documents/x.pdf`` rather than ``/home/<user>/Documents/x.pdf``; written with ``/``
    on Windows too (``C:/Program Files``), which it accepts."""
    home = home or Path.home()
    try:
        rel = path.relative_to(home)
    except ValueError:
        return path.as_posix()
    return "~" if rel == Path(".") else f"~/{rel.as_posix()}"


def mask_private(text: str, home: Path | None = None) -> str:
    """Hide the user and machine names in text taken from the screen (a terminal's title:
    ``ravard@machine:~/projet``): the home folder becomes ``~``, the names « utilisateur »
    and « ordinateur »."""
    import getpass
    import socket

    home = home or Path.home()
    text = text.replace(str(home), "~").replace(home.as_posix(), "~")  # Windows: « \ » or « / »
    names = []
    with contextlib.suppress(KeyError, OSError):
        names.append((getpass.getuser(), "utilisateur"))
    try:
        host = socket.gethostname()
        names += [(host, "ordinateur"), (host.split(".")[0], "ordinateur")]
    except OSError:
        pass
    names.append((home.name, "utilisateur"))
    for name, replacement in names:
        if len(name) >= 3:  # a very short name would hide ordinary words
            text = re.sub(rf"(?<![\w-]){re.escape(name)}(?![\w-])", replacement, text, flags=re.IGNORECASE)
    return text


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
        return _true_case(path)
    # Walk down from the deepest existing parent, matching names loosely.
    parts = path.parts
    current = Path(parts[0])
    for i, part in enumerate(parts[1:], start=1):
        candidate = current / part
        if not candidate.exists():
            candidate = _loose_child(current, part, home) or _split_child(current, part, home) or candidate
        if not candidate.exists():
            return _true_case(current).joinpath(candidate.name, *parts[i + 1 :])
        current = candidate
    return _true_case(current)


def _true_case(path: Path) -> Path:
    """Windows finds « documents/a.pdf » when it is « Documents/a.pdf »: the path as written
    on the disk, so that what is shown (and compared) is the real name. Elsewhere unchanged."""
    if os.name != "nt" or not path.exists():
        return path
    return Path(os.path.realpath(path))


def _split_child(folder: Path, name: str, home: Path) -> Path | None:
    """A path whose separators were lost in transcription: « slash » heard as a dot
    (« workspace.surveo.target ») or dropped (« WorkspaceSurveoTarget »). Only a split leading
    to existing folders is kept; names with dots (« config.toml ») are tried whole first."""
    if "." in name.strip("."):
        prefix = "." if name.startswith(".") else ""  # hidden folder: « .config.aivoicecontrol »
        tokens, glue = name.lstrip(".").split("."), "."
        tokens[0] = prefix + tokens[0]
    else:
        tokens, glue = re.findall(r"[^\W\d_]?[^\W_A-ZÀ-Þ]*\d*", name), ""
        tokens = [t for t in tokens if t]
        if "".join(tokens) != name:
            return None
    if len(tokens) < 2:
        return None
    current, i = folder, 0
    while i < len(tokens):
        for j in range(len(tokens), i, -1):  # longest name first: « config.toml » stays whole
            part = glue.join(tokens[i:j])
            child = current / part if (current / part).exists() else _loose_child(current, part, home)
            if child is not None and (j == len(tokens) or child.is_dir()):
                current, i = child, j
                break
        else:
            return None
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
