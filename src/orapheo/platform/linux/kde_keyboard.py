"""The keyboard layout chosen in KDE's settings, and the one in use when there are several.

KDE writes them in ``kxkbrc``; which one is in use is asked on the session bus
(``org.kde.keyboard``, which does not tell the variants: « Français (variante) »). Read as KWin
does (Plasma 6.8, 24 December 2026): ``Use`` is ignored, the variants count only with layouts of
their own, at most four layouts are kept.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

TIMEOUT_S = 0.5
MOST_LAYOUTS = 4  # XKB's own limit
KEY_FLAGS = re.compile(r"\[\$\w+\]$")  # « LayoutList[$i] »: locked by an administrator


def _files() -> list[Path]:
    """The least important first, as KDE's programs read them (administrator, then user)."""
    folders = [f for f in (os.environ.get("XDG_CONFIG_DIRS") or "/etc/xdg").split(":") if f]
    own = os.environ.get("XDG_CONFIG_HOME") or "~/.config"
    return [Path(f).expanduser() / "kxkbrc" for f in (*reversed(folders), own)]


def _layout_group(text: str) -> dict[str, str]:
    """The keys of the ``[Layout]`` group."""
    values, group = {}, ""
    for line in map(str.strip, text.splitlines()):
        if line.startswith("["):
            group = line
        elif group == "[Layout]" and "=" in line and not line.startswith("#"):
            key, _, value = line.partition("=")
            values[KEY_FLAGS.sub("", key.strip())] = value.strip()
    return values


def chosen_layouts() -> tuple[list[tuple[str, str]], str]:
    """(layout, variant) pairs and XKB options. No pair: KDE follows the session's layout."""
    values: dict[str, str] = {}
    for path in _files():
        try:
            values.update(_layout_group(path.read_text(encoding="utf-8")))
        except (OSError, UnicodeDecodeError):
            continue
    layouts = [name.strip() for name in values.get("LayoutList", "").split(",")]
    variants = [name.strip() for name in values.get("VariantList", "").split(",")]
    variants += [""] * (len(layouts) - len(variants))
    pairs = [(layout, variant) for layout, variant in zip(layouts, variants, strict=False) if layout]
    return pairs[:MOST_LAYOUTS], values.get("Options", "")


def _ask(method: str, signature: str | None = None, body: tuple = ()) -> Any:
    from jeepney import DBusAddress, new_method_call
    from jeepney.io.blocking import open_dbus_connection
    from jeepney.wrappers import unwrap_msg

    layouts = DBusAddress("/Layouts", bus_name="org.kde.keyboard", interface="org.kde.KeyboardLayouts")
    try:
        with open_dbus_connection(bus="SESSION") as connection:
            message = new_method_call(layouts, method, signature, body)
            return unwrap_msg(connection.send_and_get_reply(message, timeout=TIMEOUT_S))[0]
    except Exception as exc:  # no session bus, nobody answers
        log.debug("KDE's keyboard layouts: no answer to %s: %r", method, exc)
        return None


def layout_in_use() -> int:
    """Position of the layout in use among the chosen ones; the first when KDE does not say."""
    return int(_ask("getLayout") or 0)


def use_layout(index: int) -> bool:
    """Go to another of the chosen layouts."""
    return bool(_ask("setLayout", "u", (index,)))
