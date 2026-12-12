"""Applications on Windows: those of the Start menu (Store apps included, with their French
names), launched through the shell, and the default application for a kind of content.

The list comes from PowerShell's ``Get-StartApps`` (about 0.5 s): kept a few minutes.
"""

from __future__ import annotations

import ctypes
import json
import re
import subprocess
import threading
import time
from ctypes import wintypes
from pathlib import Path, PureWindowsPath

from aivoicecontrol.desktop.applications import App
from aivoicecontrol.userdirs import normalize

CACHE_S = 300.0
# Start menu entries that are not applications: documentation, web links, uninstallers…
NOT_APPS = re.compile(r"\.(url|chm|html?|txt|pdf|rtf|lnk)$", re.IGNORECASE)
NOT_APP_NAMES = re.compile(r"^(uninstall|d[ée]sinstall|website|site web)", re.IGNORECASE)
OWN_NAME = "aivoicecontrol"

# The content each kind of generic request opens, as Windows names it
ASSOC_KEYS = {
    "x-scheme-handler/https": "https",
    "x-scheme-handler/mailto": "mailto",
    "application/vnd.oasis.opendocument.text": ".docx",  # what most documents are on Windows
    "application/vnd.oasis.opendocument.spreadsheet": ".xlsx",
    "application/vnd.oasis.opendocument.presentation": ".pptx",
    "text/plain": ".txt",
    "inode/directory": "Folder",
}
ASSOCF_INIT_IGNOREUNKNOWN = 0x400
ASSOCSTR_EXECUTABLE, ASSOCSTR_FRIENDLYAPPNAME, ASSOCSTR_APPID = 2, 4, 21

_lock = threading.Lock()
_cache: tuple[float, list[App]] | None = None


def _start_apps() -> list[dict]:
    proc = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
            "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
        stdin=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if proc.returncode or not proc.stdout.strip():
        return []
    data = json.loads(proc.stdout)
    return data if isinstance(data, list) else [data]


def parse(entries: list[dict]) -> list[App]:
    apps, seen = [], set()
    for entry in entries:
        name, app_id = (entry.get("Name") or "").strip(), (entry.get("AppID") or "").strip()
        if not name or not app_id or app_id in seen:
            continue
        if NOT_APPS.search(app_id) or NOT_APP_NAMES.match(name) or normalize(name) == OWN_NAME:
            continue
        seen.add(app_id)
        apps.append(App(app_id, Path(), name))
    return apps


def installed_apps() -> list[App]:
    global _cache
    with _lock:
        if _cache is None or time.monotonic() - _cache[0] > CACHE_S:
            try:
                _cache = time.monotonic(), parse(_start_apps())
            except (OSError, subprocess.SubprocessError, ValueError):
                return _cache[1] if _cache else []
        return _cache[1]


def launch_command(app: App) -> list[str]:
    """Any Start menu entry (a program, a Store app, a Windows tool) opens through the shell."""
    return ["explorer.exe", f"shell:AppsFolder\\{app.id}"]


def _assoc(key: str, what: int) -> str:
    shlwapi = ctypes.WinDLL("shlwapi")
    shlwapi.AssocQueryStringW.argtypes = [
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    size = wintypes.DWORD(1024)
    buffer = ctypes.create_unicode_buffer(size.value)
    if shlwapi.AssocQueryStringW(ASSOCF_INIT_IGNOREUNKNOWN, what, key, None, buffer, ctypes.byref(size)):
        return ""
    return buffer.value


def matching_app(apps: list[App], app_id: str, name: str, exe: str) -> App | None:
    """The Start menu entry of the application Windows names: by its id, its name, or its
    program (« …\\firefox.exe »)."""
    if app_id and (found := next((a for a in apps if a.id.lower() == app_id.lower()), None)):
        return found
    if name and (found := next((a for a in apps if normalize(a.name) == normalize(name)), None)):
        return found
    program = PureWindowsPath(exe).name.lower() if exe else ""
    if program:
        return next((a for a in apps if PureWindowsPath(a.id).name.lower() == program), None)
    return None


def default_app_id(mime: str) -> str | None:
    key = ASSOC_KEYS.get(mime)
    if key is None:
        return None
    app = matching_app(
        installed_apps(),
        _assoc(key, ASSOCSTR_APPID),
        _assoc(key, ASSOCSTR_FRIENDLYAPPNAME),
        _assoc(key, ASSOCSTR_EXECUTABLE),
    )
    return app.id if app else None


def detached_flags() -> int:
    """A program started apart from the assistant, without a console window."""
    return subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
