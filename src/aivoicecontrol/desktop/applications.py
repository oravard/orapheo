"""Applications installed on this desktop, from their freedesktop launchers (``.desktop`` files,
Flatpak included), and the system's default application for a kind of content. Windows: the
Start menu's (platform/windows/apps.py)."""

from __future__ import annotations

import configparser
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class App:
    id: str
    path: Path
    name: str
    generic: str = ""
    keywords: list[str] = field(default_factory=list)
    categories: list[str] = field(default_factory=list)
    mimes: list[str] = field(default_factory=list)  # the types its launcher says it opens


def _application_dirs() -> list[Path]:
    data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    data_dirs = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    return [data_home / "applications", *(Path(d) / "applications" for d in data_dirs.split(":") if d)]


def _localized(entry: configparser.SectionProxy, key: str) -> str:
    return entry.get(f"{key}[fr_FR]") or entry.get(f"{key}[fr]") or entry.get(key) or ""


def current_desktops() -> set[str]:
    return {d.lower() for d in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":") if d}


def _shown_here(entry: configparser.SectionProxy, desktops: set[str]) -> bool:
    only = {d.lower() for d in entry.get("OnlyShowIn", "").split(";") if d}
    never = {d.lower() for d in entry.get("NotShowIn", "").split(";") if d}
    return (not only or bool(only & desktops)) and not (never & desktops)


def installed_apps(dirs: list[Path] | None = None) -> list[App]:
    """Applications visible on this desktop; a launcher in an earlier directory hides one with the same id."""
    if os.name == "nt" and dirs is None:
        from aivoicecontrol.platform.windows.apps import installed_apps as start_menu

        return start_menu()
    desktops = current_desktops()
    apps: dict[str, App] = {}
    for base in dirs or _application_dirs():
        for path in sorted(base.rglob("*.desktop")) if base.is_dir() else []:
            app_id = str(path.relative_to(base)).replace("/", "-")
            if app_id in apps:
                continue
            parser = configparser.ConfigParser(interpolation=None, strict=False)
            try:
                parser.read(path, encoding="utf-8")
                entry = parser["Desktop Entry"]
            except (configparser.Error, KeyError, UnicodeDecodeError, OSError):
                continue
            hidden = any(entry.get(k, "").lower() == "true" for k in ("NoDisplay", "Hidden"))
            hidden = hidden or not _shown_here(entry, desktops)
            if hidden or entry.get("Type") != "Application" or not entry.get("Name"):
                apps.setdefault(app_id, App(app_id, path, ""))  # still hides lower ones
                continue
            keywords = [k for k in _localized(entry, "Keywords").split(";") if k]
            categories = [c for c in entry.get("Categories", "").split(";") if c]
            mimes = [m for m in entry.get("MimeType", "").split(";") if m]
            name, generic = _localized(entry, "Name"), _localized(entry, "GenericName")
            apps[app_id] = App(app_id, path, name, generic, keywords, categories, mimes)
    return [a for a in apps.values() if a.name]


def default_app_id(mime: str) -> str | None:
    if os.name == "nt":
        from aivoicecontrol.platform.windows.apps import default_app_id as windows_default

        return windows_default(mime)
    try:
        out = subprocess.run(
            ["xdg-mime", "query", "default", mime], capture_output=True, text=True, timeout=5
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None
