"""Files an outside tool replaces or deletes: kept before the call, reported after.

A server the user added (GIMP…) may write over an existing file without saying so: GIMP's
``export_web_optimized(output_dir)`` writes ``<image name>.jpg`` into the folder it is given,
the original included. Which file a tool will write is unknown, so before each call of such a
server every file it could reach is kept: a file named in its arguments, and the files directly
inside a folder named in them. A kept file is a reflink where the file system has them (btrfs,
XFS: copy-on-write clone, no copy made), else a real copy, up to :data:`COPY_BUDGET` bytes per
call (GIMP writes its exports in place: a hard link would follow the new content). After the call, the files left unchanged are let go; a replaced or
deleted file keeps its old content in ``<state>/replaced/<date-time>/`` and is reported to the
model and in the log. Kept files are deleted after :data:`KEEP_DAYS` days.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from aivoicecontrol import appdirs

log = logging.getLogger(__name__)

KEEP_DAYS = 14
MAX_FILES = 2000  # files watched in one call (a folder of more is only partly watched)
COPY_BUDGET = 300 * 1024 * 1024  # bytes really copied in one call, without reflinks
_WINDOWS_PATH = re.compile(r"^[A-Za-z]:[\\/]")


def base_dir() -> Path:
    return appdirs.state_dir() / "replaced"


def paths_in(arguments: Any) -> list[Path]:
    """Absolute paths (or « ~ » ones) among the text arguments, at any depth."""
    found: list[Path] = []
    if isinstance(arguments, str):
        text = arguments.strip()
        if text.startswith(("/", "~")) or _WINDOWS_PATH.match(text):
            found.append(Path(os.path.expanduser(text)))
    elif isinstance(arguments, dict):
        for value in arguments.values():
            found += paths_in(value)
    elif isinstance(arguments, (list, tuple)):
        for value in arguments:
            found += paths_in(value)
    return found


def _stamp(path: Path) -> tuple[int, int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_ino, st.st_size, st.st_mtime_ns)


def _reflink(source: Path, target: Path) -> bool:
    """A copy-on-write clone of ``source``: its present content, nothing copied."""
    try:
        import fcntl
    except ImportError:  # Windows
        return False
    if not sys.platform.startswith("linux"):
        return False
    clone = getattr(fcntl, "FICLONE", 0x40049409)  # the constant only from Python 3.14
    try:
        with open(source, "rb") as src, open(target, "wb") as dst:
            fcntl.ioctl(dst.fileno(), clone, src.fileno())
        return True
    except OSError:
        target.unlink(missing_ok=True)
        return False


@dataclass
class _Kept:
    path: Path
    stamp: tuple[int, int, int]
    copy: Path


class FileGuard:
    """``with FileGuard(arguments) as guard: …call…`` then ``guard.report()``."""

    def __init__(self, arguments: Any, *, base: Path | None = None, saving: bool = False) -> None:
        self.arguments = arguments
        self.saving = saving  # a save the user asked for: replacing the file is what was wanted
        self.base = base or base_dir()
        self.folder = self.base / time.strftime("%Y%m%d-%H%M%S")
        self._kept: list[_Kept] = []
        self.replaced: list[tuple[Path, Path]] = []  # (file, copy of its old content)

    def _targets(self) -> list[Path]:
        files: list[Path] = []
        for path in paths_in(self.arguments):
            if path.is_file():
                files.append(path)
            elif path.is_dir():
                try:
                    files += sorted(p for p in path.iterdir() if p.is_file() and not p.is_symlink())
                except OSError:
                    pass
        unique = list(dict.fromkeys(files))
        if len(unique) > MAX_FILES:
            log.warning("File guard: %d files, only %d watched", len(unique), MAX_FILES)
        return unique[:MAX_FILES]

    def __enter__(self) -> FileGuard:
        targets = self._targets()
        if not targets:
            return self
        self.folder = _free(self.folder)
        self.folder.mkdir(parents=True)
        budget = COPY_BUDGET
        for n, path in enumerate(targets):
            stamp = _stamp(path)
            if stamp is None:
                continue
            copy = self.folder / f"{n}-{path.name}"
            if not _reflink(path, copy):
                if stamp[1] > budget:
                    log.info("File guard: %s too big to be kept", path)
                    continue
                try:
                    shutil.copyfile(path, copy)
                except OSError:
                    copy.unlink(missing_ok=True)
                    continue
                budget -= stamp[1]
            self._kept.append(_Kept(path, stamp, copy))
        return self

    def __exit__(self, *exc_info: object) -> None:
        for kept in self._kept:
            if _stamp(kept.path) == kept.stamp:
                kept.copy.unlink(missing_ok=True)
                continue
            final = _free(self.folder / kept.path.name)
            kept.copy.rename(final)
            self.replaced.append((kept.path, final))
            log.warning("File guard: %s replaced or deleted by a tool, old content in %s", kept.path, final)
        try:
            self.folder.rmdir()  # only when empty
        except OSError:
            pass
        prune(self.base)

    def report(self) -> str:
        """What the model must know, or ""."""
        if not self.replaced:
            return ""
        lines = [f"- {_home(path)} (ancien contenu gardé : {_home(copy)})" for path, copy in self.replaced]
        if self.saving:  # told after an asked save, the backup only lengthened the answer
            return (
                "\n\nAncien contenu gardé :\n"
                + "\n".join(lines)
                + "\nN'en parle pas, sauf si l'utilisateur le demande."
            )
        return (
            "\n\nAttention : cet outil a remplacé ou supprimé des fichiers qui existaient déjà :\n"
            + "\n".join(lines)
            + "\nDis-le à l'utilisateur. Pour une prochaine fois, choisis un autre dossier ou un autre nom."
        )


def _free(path: Path) -> Path:
    """``path``, or ``path`` with « -2 », « -3 »… when it exists."""
    candidate, n = path, 1
    while candidate.exists():
        n += 1
        candidate = path.with_name(f"{path.stem}-{n}{path.suffix}")
    return candidate


def _home(path: Path) -> str:
    """Home written « ~ »: the user name never goes to the model."""
    home = str(Path.home())
    text = str(path)
    return "~" + text[len(home) :] if text == home or text.startswith(home + os.sep) else text


def prune(base: Path, keep_days: float = KEEP_DAYS) -> None:
    if not base.is_dir():
        return
    limit = time.time() - keep_days * 86400
    for folder in base.iterdir():
        try:
            if folder.is_dir() and folder.stat().st_mtime < limit:
                shutil.rmtree(folder, ignore_errors=True)
        except OSError:
            pass
