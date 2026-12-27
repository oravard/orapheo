"""The application's own folders (configuration, state, data, cache, runtime).

platformdirs, without an author folder on Windows (``%LOCALAPPDATA%\\orapheo``, not
``…\\orapheo\\orapheo``). The XDG variables are followed wherever they are set,
on Windows too: one way to move the folders (tests, a portable setup). ``ORAPHEO_HOME`` moves
Orapheo's alone, all under one folder: the desktop's settings (the keyboard layout, the default
applications) are still read where they are (scripts/try_wizard.py).
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path

import platformdirs

APP = "orapheo"
OLD_APP = "aivoicecontrol"  # the application's name until 19 December 2026 (AIVoiceControl)

log = logging.getLogger(__name__)


HOME_ENV = "ORAPHEO_HOME"


def _folder(variable: str, default, app: str = APP) -> Path:
    if (home := os.environ.get(HOME_ENV)) and variable != "XDG_RUNTIME_DIR":  # one instance per session
        return Path(home) / variable.split("_")[1].lower() / app  # « config », « state »…
    if value := os.environ.get(variable):
        return Path(value) / app
    return Path(default(app, appauthor=False))


def config_dir(app: str = APP) -> Path:
    """config.toml, macros, quick commands, keys. Roaming on Windows (``%APPDATA%``)."""
    return _folder(
        "XDG_CONFIG_HOME", lambda *a, **k: platformdirs.user_config_path(*a, **k, roaming=True), app
    )


def state_dir(app: str = APP) -> Path:
    """Action journal, scheduled tasks, dictation traces."""
    return _folder("XDG_STATE_HOME", platformdirs.user_state_path, app)


def data_dir(app: str = APP) -> Path:
    """The voice model of the user (wake name)."""
    return _folder("XDG_DATA_HOME", platformdirs.user_data_path, app)


def cache_dir(app: str = APP) -> Path:
    return _folder("XDG_CACHE_HOME", platformdirs.user_cache_path, app)


def runtime_dir() -> Path:
    """Control channel, single-instance lock."""
    return _folder("XDG_RUNTIME_DIR", platformdirs.user_runtime_path)


def _old_and_new() -> list[tuple[Path, Path]]:
    """Each folder of the old name and its new place, one pair per distinct folder (on
    Windows state and data are the same folder, the cache inside it)."""
    pairs: list[tuple[Path, Path]] = []
    for folder in (config_dir, state_dir, data_dir, cache_dir):
        pair = (folder(OLD_APP), folder())
        if pair not in pairs:
            pairs.append(pair)
    return pairs


def migrate() -> list[tuple[Path, Path]]:
    """The folders of AIVoiceControl moved to Orapheo's (the first start after the renaming;
    the runtime folder is rebuilt at each start). A folder whose new place already exists is
    left as it is. The paths of the old folders written in ``config.toml`` (key files) are
    rewritten each time: an installer may have moved the configuration folder itself.
    Returns the folders moved."""
    moved = []
    for old, new in _old_and_new():
        if not old.is_dir() or new.exists():
            continue
        try:
            new.parent.mkdir(parents=True, exist_ok=True)
            old.rename(new)
        except OSError as exc:  # Windows: a file still open by the old version
            log.warning("Could not move %s to %s: %s", old, new, exc)
            continue
        log.warning("Folder of AIVoiceControl moved: %s -> %s", old, new)
        moved.append((old, new))
    _rewrite_config_paths()
    return moved


def _rewrite_config_paths() -> None:
    path = config_dir() / "config.toml"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return
    new_text = text
    home = str(Path.home())
    for old, new in _old_and_new():
        spellings = [(str(old), str(new))]
        if os.sep == "\\":  # TOML basic strings double the backslashes
            spellings.append((str(old).replace("\\", "\\\\"), str(new).replace("\\", "\\\\")))
        if str(old).startswith(home + os.sep):
            spellings.append(("~" + str(old)[len(home) :], "~" + str(new)[len(home) :]))
        for before, after in spellings:
            new_text = new_text.replace(before, after)
    if new_text != text:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(new_text, encoding="utf-8")
        replace_file(tmp, path)
        log.warning("Paths of the old folders rewritten in %s", path)


REPLACE_TRIES = 20
REPLACE_WAIT_S = 0.05


def replace_file(tmp: Path, path: Path) -> None:
    """``tmp`` put in place of ``path`` at once (a file written whole first). On Windows the
    replacement is refused while another program has the file open a moment (antivirus,
    search indexer, a window following the file: a macro deletion failed 6 times out of 20):
    tried again for up to a second."""
    for attempt in range(REPLACE_TRIES):
        try:
            tmp.replace(path)
            return
        except PermissionError:
            if os.name != "nt" or attempt == REPLACE_TRIES - 1:
                raise
            time.sleep(REPLACE_WAIT_S)
