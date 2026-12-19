"""Variables of the user's session set by the assistant, so that the programs the user starts
themselves get them too: the Craft applications' agents (connectors.py) reach a WordCraft
window opened from the menu or by a double click, not only one the assistant started; a
MailCraft window opened so has its control channel (mailcraft.py).

Nothing of the applications is changed: only the session's environment, through files or
entries of the assistant's own, removed when the option is turned off.

- Windows: the user's environment variables (``HKCU\\Environment``), at once for the programs
  started afterwards (Explorer is told of the change);
- Linux: ``~/.config/environment.d/`` (sessions started by systemd: GNOME, KDE) and
  ``~/.bashrc.d/`` when ``~/.bashrc`` reads it (COSMIC takes its environment from the login
  shell; Fedora's ``~/.bashrc`` reads that folder), from the next session on. The user's own
  files are never edited.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from orapheo import mailcraft

log = logging.getLogger(__name__)

ENVIRONMENT_D = "60-orapheo-craft.conf"
BASHRC_D = "orapheo-craft.sh"
# their names until 19 December 2026 (AIVoiceControl): removed, the new ones written instead
OLD_ENVIRONMENT_D = "60-aivoicecontrol-craft.conf"
OLD_BASHRC_D = "aivoicecontrol-craft.sh"
OWNER = "CRAFT_MCP_DIR"  # its value says the variables are the assistant's
FLAGS = "CRAFT_FLAGS"
HEADER = (
    "# Set by Orapheo (« Travailler dans la fenêtre » of a Craft application, MailCraft's "
    "tools added): removed with them."
)
# MailCraft's channel, removed on Windows only when the values are its own
MAILCRAFT = mailcraft.ENV


def apply(env: dict[str, str] | None, *, home: Path | None = None, config_home: Path | None = None) -> None:
    """Make the session's variables ``env`` (None: remove those set by the assistant)."""
    if os.environ.get("ORAPHEO_TESTS_NO_DESKTOP") and home is None:
        return  # the tests never touch the real session
    if os.name == "nt":
        _apply_windows(env)
    else:
        _apply_linux(env, home or Path.home(), config_home)


# --- Linux --------------------------------------------------------------------------------------


def _write(path: Path, text: str | None) -> None:
    if text is None:
        if path.exists():
            path.unlink()
            log.info("Session variables removed: %s", path)
        return
    try:
        if path.read_text(encoding="utf-8") == text:
            return
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    log.info("Session variables written: %s", path)


def _quoted(value: str) -> str:
    return "'" + value.replace("'", "'\\''") + "'"


def _apply_linux(env: dict[str, str] | None, home: Path, config_home: Path | None) -> None:
    config_home = config_home or Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    lines = sorted((env or {}).items())
    _write(config_home / "environment.d" / OLD_ENVIRONMENT_D, None)
    _write(home / ".bashrc.d" / OLD_BASHRC_D, None)
    _write(
        config_home / "environment.d" / ENVIRONMENT_D,
        "\n".join([HEADER, *(f"{k}={v}" for k, v in lines)]) + "\n" if env else None,
    )
    bashrc = home / ".bashrc"
    try:
        reads_folder = ".bashrc.d" in bashrc.read_text(encoding="utf-8", errors="replace")
    except OSError:
        reads_folder = False
    target = home / ".bashrc.d" / BASHRC_D
    if env and reads_folder:
        _write(target, "\n".join([HEADER, *(f"export {k}={_quoted(v)}" for k, v in lines)]) + "\n")
    else:
        _write(target, None)


# --- Windows ------------------------------------------------------------------------------------


def _apply_windows(env: dict[str, str] | None) -> None:
    import winreg

    changed = False
    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ | winreg.KEY_WRITE
    ) as key:

        def read(name: str) -> str | None:
            try:
                return str(winreg.QueryValueEx(key, name)[0])
            except OSError:
                return None

        def write(name: str, value: str | None) -> None:
            nonlocal changed
            if read(name) == value:
                return
            if value is None:
                winreg.DeleteValue(key, name)
            else:
                winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
            changed = True

        env = env or {}
        for name, value in env.items():
            write(name, value)
        if OWNER not in env and read(OWNER) is not None and read(OWNER) in _own_dirs():  # only ours
            write(OWNER, None)
            flags = [f for f in (read(FLAGS) or "").split(",") if f and f != "AI-MCP"]
            write(FLAGS, ",".join(flags) or None)
        if not any(name in env for name in MAILCRAFT) and all(read(k) == v for k, v in MAILCRAFT.items()):
            for name in MAILCRAFT:
                write(name, None)
    if changed:
        _broadcast()
        log.info("Session variables %s", "set" if env else "removed")


def _own_dirs() -> tuple[str, str]:
    """The assistant's folder for the Craft agents, and its place under the old name."""
    from orapheo import appdirs
    from orapheo.connectors import agents_dir

    new = agents_dir()
    old = appdirs.cache_dir(appdirs.OLD_APP) / new.relative_to(appdirs.cache_dir())
    return str(new), str(old)


def _broadcast() -> None:
    """Tell Explorer (and the other programs listening) that the environment changed: the
    programs started from now on get it, without a new session."""
    import ctypes
    from ctypes import wintypes

    result = wintypes.DWORD()
    ctypes.windll.user32.SendMessageTimeoutW(  # type: ignore[attr-defined]
        0xFFFF, 0x001A, 0, "Environment", 0x0002, 5000, ctypes.byref(result)
    )  # HWND_BROADCAST, WM_SETTINGCHANGE, SMTO_ABORTIFHUNG
