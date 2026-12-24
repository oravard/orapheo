"""GNOME shows no tray icon by itself: the extension that adds them, found and turned on.

Qt publishes the icon with the StatusNotifierItem protocol (KDE, COSMIC, Ubuntu's GNOME…). It
needs a « watcher » on the session bus; plain GNOME (Fedora, Debian) has none. The extension
« AppIndicator and KStatusNotifierItem Support » adds it. GNOME Shell itself downloads and
installs it on request (``org.gnome.Shell.Extensions``), after asking the user in its own
window, and starts it without logging out. The icon then appears by itself: Qt watches for the
watcher.
"""

from __future__ import annotations

import logging
import os
import shutil
import time

from orapheo.appdirs import state_dir
from orapheo.translations import tr

log = logging.getLogger(__name__)

WATCHER = "org.kde.StatusNotifierWatcher"
UUID = "appindicatorsupport@rgcjonas.gmail.com"
UBUNTU_UUID = "ubuntu-appindicators@ubuntu.com"  # the same one, delivered with Ubuntu
PAGE = "https://extensions.gnome.org/extension/615/appindicator-support/"
PACKAGE = "gnome-shell-extension-appindicator"  # Fedora, Debian and Ubuntu
CALL_TIMEOUT_S = 2.0
ANSWER_TIMEOUT_S = 600.0  # GNOME asks the user, then downloads
APPEAR_TIMEOUT_S = 5.0  # from the extension's start to its watcher
# States of an extension (GNOME Shell's ExtensionState) that turning it on does not repair
ERROR, OUT_OF_DATE = 3, 4


class TrayError(Exception):
    """The extension could not be installed or turned on; the text is for the user."""


def is_gnome() -> bool:
    return "gnome" in os.environ.get("XDG_CURRENT_DESKTOP", "").lower().split(":")


def _call(bus_name: str, path: str, interface: str, method: str, signature: str, body: tuple, timeout: float):
    """One call on the session bus. OSError or a jeepney error when it fails."""
    from jeepney import DBusAddress, new_method_call
    from jeepney.io.blocking import open_dbus_connection
    from jeepney.wrappers import unwrap_msg

    address = DBusAddress(path, bus_name=bus_name, interface=interface)
    with open_dbus_connection(bus="SESSION") as connection:
        message = new_method_call(address, method, signature or None, body)
        return unwrap_msg(connection.send_and_get_reply(message, timeout=timeout))


def _shell(method: str, signature: str, *body, timeout: float = CALL_TIMEOUT_S):
    interface = "org.gnome.Shell.Extensions"
    return _call(interface, "/org/gnome/Shell/Extensions", interface, method, signature, body, timeout)


def tray_shown() -> bool | None:
    """Something shows the tray icons on this desktop. None: the session bus does not answer."""
    bus = "org.freedesktop.DBus"
    try:
        return bool(
            _call(bus, "/org/freedesktop/DBus", bus, "NameHasOwner", "s", (WATCHER,), CALL_TIMEOUT_S)[0]
        )
    except Exception as exc:
        log.debug("Tray not looked for: %s", exc)
        return None


def installed_extension() -> str | None:
    """The extension's id when it is installed and only needs to be turned on."""
    for uuid in (UUID, UBUNTU_UUID):
        info = _shell("GetExtensionInfo", "s", uuid)[0]
        if info and int(info.get("state", ("d", 0))[1]) not in (ERROR, OUT_OF_DATE):
            return uuid
    return None


def turn_on() -> bool:
    """Turn the extension on, installed first when it is missing. False when the user said no in
    GNOME's window; TrayError when it failed. Blocks until the answer: never on the GUI thread."""
    try:
        properties = "org.freedesktop.DBus.Properties"
        shell = "org.gnome.Shell.Extensions"
        allowed = _call(
            shell, "/org/gnome/Shell/Extensions", properties, "Get", "ss",
            (shell, "UserExtensionsEnabled"), CALL_TIMEOUT_S,
        )[0][1]  # fmt: skip
        if not allowed:  # the switch for all of them: the user's choice, left alone
            raise TrayError(tr("les extensions sont désactivées dans GNOME (application « Extensions »)"))
        if uuid := installed_extension():
            done = bool(_shell("EnableExtension", "s", uuid)[0])
            if not done:
                raise TrayError(tr("GNOME n'a pas activé l'extension"))
        elif _shell("InstallRemoteExtension", "s", UUID, timeout=ANSWER_TIMEOUT_S)[0] == "cancelled":
            return False
    except TrayError:
        raise
    except Exception as exc:
        log.warning("GNOME extension not turned on: %r", exc)
        raise TrayError(_reason(exc)) from exc
    end = time.monotonic() + APPEAR_TIMEOUT_S
    while not tray_shown():
        if time.monotonic() > end:
            raise TrayError(tr("l'extension est installée, mais l'icône n'apparaît pas encore"))
        time.sleep(0.2)
    return True


def _reason(exc: Exception) -> str:
    """The text of a D-Bus error (its name and data otherwise)."""
    data = getattr(exc, "data", None)
    if isinstance(data, tuple) and data and isinstance(data[0], str):
        return data[0]
    return str(exc) or type(exc).__name__


def package_command() -> str:
    """The command installing the distribution's package, or '' where it is not known."""
    for manager in ("dnf", "apt"):
        if shutil.which(manager):
            return f"sudo {manager} install {PACKAGE}"
    return ""


def by_hand() -> str:
    """How to get the extension without GNOME's download."""
    if command := package_command():
        return tr(
            "Autre moyen : {command}, puis fermer et rouvrir la session ; Orapheo proposera de l'activer."
        ).format(command=command)
    return tr("Autre moyen : l'installer depuis {page}").format(page=PAGE)


# --- « Ne plus demander » -------------------------------------------------------------------


def _refused_path():
    return state_dir() / "no-tray-offer"


def refused() -> bool:
    return _refused_path().exists()


def refuse() -> None:
    path = _refused_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
