"""Where the browsers save what they download, when the user chose another folder than the
desktop's (« D:\\ »): this one setting read in their profiles, nothing else of them."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

CHROMIUM_WINDOWS = (
    "Google/Chrome/User Data", "Microsoft/Edge/User Data", "BraveSoftware/Brave-Browser/User Data",
    "Vivaldi/User Data", "Chromium/User Data",
)  # fmt: skip
CHROMIUM_LINUX = (
    "google-chrome", "microsoft-edge", "BraveSoftware/Brave-Browser", "vivaldi", "chromium",
)  # fmt: skip
FIREFOX_PREF = re.compile(r'^user_pref\("browser\.download\.(dir|folderList)", (.+)\);$', re.MULTILINE)
CHOSEN = 2  # Firefox's « folderList »: the folder of « browser.download.dir »


def _profiles() -> tuple[list[Path], list[Path]]:
    """(Chromium browsers' data folders, Firefox's profiles folders)."""
    home = Path.home()
    if sys.platform == "win32":
        local = Path(os.environ.get("LOCALAPPDATA") or home / "AppData/Local")
        roaming = Path(os.environ.get("APPDATA") or home / "AppData/Roaming")
        return [local / d for d in CHROMIUM_WINDOWS], [roaming / "Mozilla/Firefox/Profiles"]
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    return [config / d for d in CHROMIUM_LINUX], [home / ".mozilla/firefox", config / "mozilla/firefox"]


def _chromium_folder(preferences: Path) -> str:
    chosen = json.loads(preferences.read_text(encoding="utf-8")).get("download", {})
    return str(chosen.get("default_directory") or "")


def _firefox_folder(prefs: Path) -> str:
    found = dict(FIREFOX_PREF.findall(prefs.read_text(encoding="utf-8", errors="replace")))
    if found.get("folderList") != str(CHOSEN):
        return ""
    return str(json.loads(found.get("dir", '""')))


def download_folders() -> list[Path]:
    """The folders chosen in the browsers' settings, those that exist."""
    chromium, firefox = _profiles()
    files = [(p, _chromium_folder) for d in chromium for p in d.glob("*/Preferences")]
    files += [(p, _firefox_folder) for d in firefox for p in d.glob("*/prefs.js")]
    found: list[Path] = []
    for path, read in files:
        try:
            folder = read(path)
            if folder and Path(folder).is_dir() and Path(folder) not in found:
                found.append(Path(folder))
        except (OSError, ValueError, AttributeError):  # being written, or another format
            continue
    return found
