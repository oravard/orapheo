"""The keyboard layouts chosen in GNOME's settings, and the one in use.

GNOME Shell keeps them in its settings, the last used first (``mru-sources``, written about
30 ms after a change: GNOME 50, 24 December 2026). No program can choose the one in use: only
its shortcut does. With a layout per window (``per-window``, off by default), a change of window
is not written there.
"""

from __future__ import annotations

import logging
import re
import subprocess

log = logging.getLogger(__name__)

SCHEMA = "org.gnome.desktop.input-sources"
SHORTCUT = ("org.gnome.desktop.wm.keybindings", "switch-input-source")
TIMEOUT_S = 2.0
SOURCE = re.compile(r"\('([^']*)', '([^']*)'\)")  # ('xkb', 'fr+oss'), ('ibus', 'libpinyin')

Source = tuple[str, str]


def _gsettings(*args: str) -> str:
    try:
        done = subprocess.run(
            ["gsettings", *args], capture_output=True, text=True, timeout=TIMEOUT_S, check=False
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("GNOME's keyboard settings not read: %r", exc)
        return ""
    return done.stdout


def sources() -> tuple[list[Source], str]:
    """The input sources, the one in use first then by last use, and the XKB options. None:
    GNOME follows the system's layout."""
    values = {}
    for line in _gsettings("list-recursively", SCHEMA).splitlines():
        _, _, rest = line.partition(" ")
        key, _, value = rest.partition(" ")
        values[key] = value
    chosen = SOURCE.findall(values.get("sources", ""))
    used = [source for source in SOURCE.findall(values.get("mru-sources", "")) if source in chosen]
    options = ",".join(re.findall(r"'([^']*)'", values.get("xkb-options", "")))
    return list(dict.fromkeys([*used, *chosen])), options


def shortcut_is_super_space() -> bool:
    """GNOME's own choice, which the user may have changed."""
    return "'<Super>space'" in _gsettings("get", *SHORTCUT)
