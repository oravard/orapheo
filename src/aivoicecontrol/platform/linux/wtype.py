"""Text injection with wtype (Wayland virtual-keyboard protocol).

Supported by COSMIC and wlroots-based compositors (Sway, Hyprland…), not by KWin or Mutter.
Full Unicode: accents, « », non-breaking spaces, newlines.
"""

from __future__ import annotations

import shutil
import subprocess

from aivoicecontrol.platform.base import PlatformError, TextInjector


class WtypeInjector(TextInjector):
    def __init__(self, timeout_s: float = 30.0) -> None:
        self._exe = shutil.which("wtype")
        if self._exe is None:
            raise PlatformError("wtype is not installed (Fedora: sudo dnf install wtype)")
        self.timeout_s = timeout_s

    def type_text(self, text: str) -> None:
        if not text:
            return
        # "-" reads the text from stdin, so text starting with "-" is never taken for an option.
        self._run(["-"], text)

    def delete_backward(self, count: int) -> None:
        if count > 0:
            self._run(["-k", "BackSpace"] * count)

    def _run(self, args: list[str], stdin: str | None = None) -> None:
        result = subprocess.run(
            [self._exe, *args],
            input=stdin,
            text=True,
            capture_output=True,
            timeout=self.timeout_s,
            check=False,
        )
        if result.returncode != 0:
            raise PlatformError(f"wtype failed ({result.returncode}): {result.stderr.strip()}")
