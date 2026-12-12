"""The application's own folders (configuration, state, data, cache, runtime).

platformdirs, without an author folder on Windows (``%LOCALAPPDATA%\\aivoicecontrol``, not
``…\\aivoicecontrol\\aivoicecontrol``). The XDG variables are followed wherever they are set,
on Windows too: one way to move the folders (tests, a portable setup).
"""

from __future__ import annotations

import os
from pathlib import Path

import platformdirs

APP = "aivoicecontrol"


def _folder(variable: str, default) -> Path:
    if value := os.environ.get(variable):
        return Path(value) / APP
    return Path(default(APP, appauthor=False))


def config_dir() -> Path:
    """config.toml, macros, quick commands, keys. Roaming on Windows (``%APPDATA%``)."""
    return _folder("XDG_CONFIG_HOME", lambda *a, **k: platformdirs.user_config_path(*a, **k, roaming=True))


def state_dir() -> Path:
    """Action journal, scheduled tasks, dictation traces."""
    return _folder("XDG_STATE_HOME", platformdirs.user_state_path)


def data_dir() -> Path:
    """The voice model of the user (wake name)."""
    return _folder("XDG_DATA_HOME", platformdirs.user_data_path)


def cache_dir() -> Path:
    return _folder("XDG_CACHE_HOME", platformdirs.user_cache_path)


def runtime_dir() -> Path:
    """Control channel, single-instance lock."""
    return _folder("XDG_RUNTIME_DIR", platformdirs.user_runtime_path)
