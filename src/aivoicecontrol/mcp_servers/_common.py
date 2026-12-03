"""Helpers shared by the built-in tool servers."""

from __future__ import annotations

import os
import subprocess
import sys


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
