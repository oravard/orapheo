"""Helpers shared by the built-in tool servers."""

from __future__ import annotations

import os
import subprocess
import sys

from mcp.types import ToolAnnotations

# Risk declared to the client (permissions): opening something changes nothing on disk.
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False)
OPENS = ToolAnnotations(read_only_hint=False, destructive_hint=False)
DESTRUCTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True)


def open_with_desktop(target: str) -> None:
    """Open a file, folder or URL with the user's default application, detached.

    The child's output is discarded: it must not reach the server's stdout (the protocol).
    """
    if sys.platform.startswith("linux"):
        subprocess.Popen(
            ["xdg-open", target],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    elif sys.platform == "win32":
        os.startfile(target)  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["open", target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def human_size(n: float) -> str:
    """« 1,5 Go »: French decimal comma, binary units."""
    for unit in ("o", "Ko", "Mo", "Go", "To"):
        if n < 1024 or unit == "To":
            return f"{n:.0f} {unit}" if unit == "o" else f"{n:.1f} {unit}".replace(".", ",")
        n /= 1024
    return ""
