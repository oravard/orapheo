"""The dictation started by the guide: the service of Orapheo itself, without the commands nor the
hands-free listening, which the guide has not presented yet."""

from __future__ import annotations

import copy
import sys

from orapheo.config import Config
from orapheo.dictation.service import DictationService


def dictation_only(config: Config) -> Config:
    config = copy.deepcopy(config)
    config.hotkey.command_key = ""
    config.wake.enabled = False
    return config


class GuideService(DictationService):
    def _on_double_tap(self) -> None:
        """No streaming dictation here: the user looks for the key, taps it, taps it again."""
        self._on_cancel(False)


def open_text_editor() -> None:
    """A real application to dictate in. Raises when there is none. Not on the interface's thread."""
    from orapheo.desktop.recommended import ROLES_BY_KEY
    from orapheo.mcp_servers.apps import app_for, start_app

    app = app_for(ROLES_BY_KEY["text_editor"])
    if app is not None:
        start_app(app)
    elif sys.platform == "win32":
        import subprocess

        subprocess.Popen(["notepad.exe"])
    else:
        raise FileNotFoundError("text editor")
