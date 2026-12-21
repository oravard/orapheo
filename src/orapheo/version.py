"""The version of the running assistant, for the settings window, the tray and ``--version``.

``__version__`` (``orapheo/__init__.py``) is the only place where the number is written;
``pyproject.toml`` reads it there. The commit comes from ``_build.py``, written by
``scripts/make_beta.py`` into the archives (ignored by git), or from git itself when the
assistant runs from the repository (``uv run``); an installation made with ``uv tool install``
from the sources has neither and shows the number alone.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from orapheo import __version__

PACKAGE = Path(__file__).resolve().parent


@dataclass(frozen=True)
class BuildInfo:
    version: str
    commit: str = ""  # short hash, "" when unknown
    date: str = ""  # date of the commit (YYYY-MM-DD)
    modified: bool = False  # files changed since the commit (repository only)
    from_checkout: bool = False  # running from a git repository (development)

    def label(self) -> str:
        """« 0.2.0 (7556568) », « 0.2.0 (dev 7556568*) » in the repository, « 0.2.0 » alone."""
        if not self.commit:
            return self.version
        commit = self.commit + ("*" if self.modified else "")
        return f"{self.version} ({'dev ' if self.from_checkout else ''}{commit})"


def _git(root: Path, *args: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), *args], capture_output=True, text=True, timeout=5, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def _from_checkout(package: Path) -> BuildInfo | None:
    root = package.parent.parent  # src/orapheo → the repository
    if not (root / ".git").exists() or not (root / "pyproject.toml").is_file():
        return None
    line = _git(root, "log", "-1", "--format=%h %cs")
    if not line:
        return None
    commit, _, date = line.partition(" ")
    status = _git(root, "status", "--porcelain", "--untracked-files=no", "--", "src")
    return BuildInfo(__version__, commit, date, modified=bool(status), from_checkout=True)


def _from_build_file() -> BuildInfo | None:
    try:
        from orapheo import _build  # type: ignore[attr-defined]  # written by make_beta.py
    except ImportError:
        return None
    return BuildInfo(__version__, getattr(_build, "COMMIT", ""), getattr(_build, "DATE", ""))


@cache
def build_info(package: Path = PACKAGE) -> BuildInfo:
    return _from_checkout(package) or _from_build_file() or BuildInfo(__version__)


def version_label() -> str:
    return build_info().label()
