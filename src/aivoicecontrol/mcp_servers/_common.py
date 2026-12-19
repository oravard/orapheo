"""Helpers shared by the built-in tool servers."""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
from typing import TYPE_CHECKING

from mcp.types import ToolAnnotations

from aivoicecontrol.config import DesktopConfig

if TYPE_CHECKING:
    from aivoicecontrol.desktop.applications import App

# Risk declared to the client (permissions): opening something changes nothing on disk.
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False)
OPENS = ToolAnnotations(read_only_hint=False, destructive_hint=False)
DESTRUCTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True)
# Creating something new (folder, copy) next to what exists, never overwriting: not risky
CREATES = ToolAnnotations(read_only_hint=False, destructive_hint=False)
# A line of a result about its circumstances, not its content (« Thunderbird est fermé… »):
# a scheduled watch (agent/tasks.py) leaves such lines out of its comparisons.
REMARK = "Remarque : "


def buttons_only(*titles: str) -> bool:
    """A window (a page) read only for its buttons, links and fields: a word of ``[desktop]
    buttons_only`` in its title (Pronote: pupils' data never sent to the model)."""
    from aivoicecontrol.userdirs import normalize

    folded = normalize(" ".join(titles))
    return any(normalize(w) in folded for w in desktop_settings().buttons_only if w.strip())


def desktop_settings() -> DesktopConfig:
    """The ``[desktop]`` settings, given by the application in the file ``AIVC_DESKTOP_FILE``
    (JSON, rewritten when they are changed by voice), else in ``AIVC_DESKTOP``."""
    raw = os.environ.get("AIVC_DESKTOP") or "{}"
    if path := os.environ.get("AIVC_DESKTOP_FILE"):
        try:
            with open(path, encoding="utf-8") as file:
                raw = file.read()
        except OSError:
            pass
    try:
        values = json.loads(raw)
        known = {f.name for f in dataclasses.fields(DesktopConfig)}
        return DesktopConfig(**{k: v for k, v in values.items() if k in known})
    except (ValueError, TypeError):
        return DesktopConfig()


def without_own_python(env: dict[str, str]) -> dict[str, str]:
    """``env`` without what points to the assistant's virtual environment, when it runs in one:
    its scripts folder in PATH, VIRTUAL_ENV (and uv's markers of ``uv run``)."""
    if sys.prefix == sys.base_prefix:
        return env
    scripts = os.path.normcase(os.path.dirname(sys.executable))
    if "PATH" in env:
        env["PATH"] = os.pathsep.join(
            p for p in env["PATH"].split(os.pathsep) if os.path.normcase(p.rstrip("/\\")) != scripts
        )
    if os.path.normcase(env.get("VIRTUAL_ENV", "")) == os.path.normcase(sys.prefix):
        env.pop("VIRTUAL_ENV")
    for name in ("UV_RUN_RECURSION_DEPTH",):
        env.pop(name, None)
    return env


def launch_env(app: App | None = None) -> dict[str, str]:
    """Environment of the programs the assistant starts: with window reading on, Chromium and
    Electron programs (Chrome, VS Code, Obsidian…) publish their content, which they otherwise
    only do with ``--force-renderer-accessibility``. ``app``: an application driven through its
    own tools in its window gets what lets its agents in (connectors.py). Never the
    assistant's own Python environment (``uv run``): LibreOffice's Nelson extension does not
    start with its ``bin`` first in PATH (16 December 2026)."""
    env = without_own_python(dict(os.environ))
    settings = desktop_settings()
    if settings.read_windows:
        env["ACCESSIBILITY_ENABLED"] = "1"
    if app is not None and settings.app_windows:
        from aivoicecontrol.connectors import launch_env as connector_env

        env.update(connector_env(app, settings))
    if app is not None:  # MailCraft with its channel, its card added (mailcraft.py)
        from aivoicecontrol import mailcraft

        env.update(mailcraft.launch_env(app))
    return env


def open_with_desktop(target: str) -> None:
    """Open a file, folder or URL, detached: with the application chosen in the settings for
    its kind (file manager, browser…), else the system default.

    The child's output is discarded: it must not reach the server's stdout (the protocol).
    """
    if sys.platform.startswith("linux"):
        from aivoicecontrol.mcp_servers.apps import open_chosen  # here: apps imports this module

        if open_chosen(target):
            return
        subprocess.Popen(
            ["xdg-open", target],
            env=launch_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    elif sys.platform == "win32":
        from aivoicecontrol.mcp_servers.apps import open_in_window

        if not open_in_window(target):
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
