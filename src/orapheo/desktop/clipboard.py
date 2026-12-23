"""Clipboard and primary selection under Wayland, through wl-clipboard (``wl-paste``, ``wl-copy``).

Read and written without the focus, through the compositor's data-control protocol (COSMIC,
KDE, wlroots compositors). The primary selection is the text last selected anywhere (pasted with
the middle button): it stays after the selection is gone, so it may be old.

A password manager marks the passwords it copies (``x-kde-passwordManagerHint: secret``,
KeePassXC, KDE): they are never read.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import unquote, urlparse

SECRET_HINT = "x-kde-passwordManagerHint"
TEXT_TYPES = ("text/plain;charset=utf-8", "UTF8_STRING", "text/plain", "TEXT", "STRING")
URI_LIST = "text/uri-list"
TIMEOUT_S = 3.0  # the program holding the clipboard answers the paste itself: it may hang
INSTALL = "sudo dnf install wl-clipboard"

Kind = Literal["empty", "text", "files", "image", "secret", "other"]


class ClipboardUnavailable(RuntimeError):
    """wl-clipboard missing, or no Wayland compositor answering."""


@dataclass
class Content:
    kind: Kind
    text: str = ""
    files: list[str] = field(default_factory=list)
    types: list[str] = field(default_factory=list)


WINDOWS = os.name == "nt"  # the Windows clipboard itself (platform/windows/clipboard.py)


def available() -> bool:
    return WINDOWS or shutil.which("wl-paste") is not None


def _paste(*args: str) -> bytes | None:
    """wl-paste's output; None when nothing is copied (or not in that type)."""
    try:
        result = subprocess.run(
            ["wl-paste", "--no-newline", *args],
            capture_output=True,
            timeout=TIMEOUT_S,
            stdin=subprocess.DEVNULL,
        )
    except FileNotFoundError as exc:
        raise ClipboardUnavailable(f"wl-clipboard n'est pas installé ({INSTALL})") from exc
    except subprocess.TimeoutExpired as exc:
        raise ClipboardUnavailable("le programme qui détient le presse-papiers ne répond pas") from exc
    if result.returncode == 0:
        return result.stdout
    error = result.stderr.decode(errors="replace").strip()
    if any(s in error for s in ("Nothing is copied", "No selection", "not available as requested type")):
        return None
    raise ClipboardUnavailable(error or f"wl-paste : code {result.returncode}")


def types(primary: bool = False) -> list[str]:
    out = _paste("--list-types", *(["--primary"] if primary else []))
    return [] if out is None else [t for t in out.decode(errors="replace").splitlines() if t.strip()]


def read(primary: bool = False) -> Content:
    """What the clipboard (or the primary selection) holds: text only is read; files are given
    by their paths, an image or anything else by its type only. Windows has no primary
    selection: empty."""
    if WINDOWS:
        return _read_windows(primary)
    offered = types(primary)
    extra = ["--primary"] if primary else []
    if not offered:
        return Content("empty")
    if SECRET_HINT in offered:
        hint = _paste("--type", SECRET_HINT, *extra)
        if hint is None or hint.strip() == b"secret":  # unreadable hint: taken as a secret
            return Content("secret", types=offered)
    if URI_LIST in offered:
        files = _files(_paste("--type", URI_LIST, *extra))
        if files:
            return Content("files", files=files, types=offered)
    for mime in TEXT_TYPES:
        if mime in offered:
            data = _paste("--type", mime, *extra)
            if data is None:
                continue
            encoding = "latin-1" if mime == "STRING" else "utf-8"
            text = data.decode(encoding, errors="replace")
            return Content("text", text=text, types=offered) if text.strip() else Content("empty")
    if any(t.startswith("image/") for t in offered):
        return Content("image", types=offered)
    return Content("other", types=offered)


def _files(data: bytes | None) -> list[str]:
    """Local paths of a URI list (files copied in a file manager); empty if any is not a file."""
    if not data:
        return []
    uris = [
        u.strip() for u in data.decode(errors="replace").splitlines() if u.strip() and not u.startswith("#")
    ]
    paths = []
    for uri in uris:
        parsed = urlparse(uri)
        if parsed.scheme != "file":
            return []
        paths.append(unquote(parsed.path))
    return paths


def _read_windows(primary: bool) -> Content:
    from orapheo.platform.base import PlatformError
    from orapheo.platform.windows.clipboard import read_clipboard

    if primary:
        return Content("empty")
    try:
        kind, text, files, names = read_clipboard()
    except (PlatformError, OSError) as exc:
        raise ClipboardUnavailable(str(exc)) from exc
    return Content(kind, text=text, files=files, types=names)


def copy(text: str) -> None:
    """Put text in the clipboard. wl-copy stays in the background to serve it: its output is not
    captured (reading it would wait for that process to end)."""
    if WINDOWS:
        return _windows("copy_text", text)
    try:
        result = subprocess.run(
            ["wl-copy", "--type", "text/plain;charset=utf-8"],
            input=text.encode(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=TIMEOUT_S,
        )
    except FileNotFoundError as exc:
        raise ClipboardUnavailable(f"wl-clipboard n'est pas installé ({INSTALL})") from exc
    except subprocess.TimeoutExpired as exc:
        raise ClipboardUnavailable("wl-copy ne répond pas") from exc
    if result.returncode != 0:
        raise ClipboardUnavailable(f"wl-copy : code {result.returncode}")


def _windows(action: str, *args) -> None:
    from orapheo.platform.base import PlatformError
    from orapheo.platform.windows import clipboard

    try:
        getattr(clipboard, action)(*args)
    except (PlatformError, OSError) as exc:
        raise ClipboardUnavailable(str(exc)) from exc


def copy_files(paths: list) -> None:
    """Put files in the clipboard as a file manager does (a list of their addresses; of their
    paths on Windows): pasted in a web page, they come as files (Gmail attaches them)."""
    from pathlib import Path

    if WINDOWS:
        return _windows("copy_files", [str(Path(p).resolve()) for p in paths])
    uris = "".join(Path(p).resolve().as_uri() + "\r\n" for p in paths)
    _copy(uris.encode(), URI_LIST)


def restore(saved: Content) -> bool:
    """Give the clipboard back what ``read`` found in it: text, files, or nothing. False for
    what cannot be put back (an image, a password, another format): left as it is now."""
    try:
        if saved.kind == "text":
            copy(saved.text)
        elif saved.kind == "files":
            copy_files(saved.files)
        elif saved.kind == "empty" and WINDOWS:
            _windows("clear")
        elif saved.kind == "empty":
            subprocess.run(
                ["wl-copy", "--clear"],
                timeout=TIMEOUT_S,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            return False
    except (ClipboardUnavailable, OSError, subprocess.TimeoutExpired):
        return False
    return True


def _copy(data: bytes, mime: str) -> None:
    try:
        result = subprocess.run(
            ["wl-copy", "--type", mime],
            input=data,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=TIMEOUT_S,
        )
    except FileNotFoundError as exc:
        raise ClipboardUnavailable(f"wl-clipboard n'est pas installé ({INSTALL})") from exc
    except subprocess.TimeoutExpired as exc:
        raise ClipboardUnavailable("wl-copy ne répond pas") from exc
    if result.returncode != 0:
        raise ClipboardUnavailable(f"wl-copy : code {result.returncode}")
