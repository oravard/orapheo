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
from collections.abc import Callable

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


INFO = "https://extensions.gnome.org/extension-info/"
INFO_TIMEOUT_S = 5.0
ASK_AGAIN_S = 30 * 86400.0  # an extension without a version for this GNOME: looked for again


class TrayError(Exception):
    """The extension could not be installed or turned on; the text is for the user."""


class NotForThisGnome(TrayError):
    """The extension has no version for this GNOME yet (each one names those it accepts)."""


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


def _state(uuid: str) -> int | None:
    """The extension's state (GNOME Shell's ExtensionState); None when not installed."""
    info = _shell("GetExtensionInfo", "s", uuid)[0]
    return int(info.get("state", ("d", 0))[1]) if info else None


def broken(uuid: str) -> bool:
    """Installed, but this GNOME does not run it: updated since, most often."""
    return _state(uuid) in (ERROR, OUT_OF_DATE)


def shell_version() -> str:
    """GNOME's version as extensions name it: « 50 » for 50.6, « 3.38 » before 40."""
    shell = "org.gnome.Shell.Extensions"
    path, properties = "/org/gnome/Shell/Extensions", "org.freedesktop.DBus.Properties"
    full = _call(shell, path, properties, "Get", "ss", (shell, "ShellVersion"), CALL_TIMEOUT_S)[0][1]
    parts = str(full).split(".")
    return ".".join(parts[:2]) if parts[0] == "3" else parts[0]


def _accepted_versions(uuid: str) -> set[str] | None:
    """The GNOME versions the extension has a release for. None: not known (no network…).
    Asked for all of them: with ``shell_version``, the site answers its latest release even
    when that one refuses this GNOME."""
    import httpx

    try:
        response = httpx.get(INFO, params={"uuid": uuid}, timeout=INFO_TIMEOUT_S, follow_redirects=True)
        return set(response.raise_for_status().json()["shell_version_map"])
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        log.info("Versions of %s not known: %r", uuid, exc)
        return None


def _not_for_this_gnome(version: str) -> NotForThisGnome:
    return NotForThisGnome(
        tr("l'extension n'a pas encore de version pour GNOME {version}").format(version=version)
    )


def installed_extension(*uuids: str) -> str | None:
    """The id of the extension (the tray's by default) when it is installed and only needs to be
    turned on."""
    for uuid in uuids or (UUID, UBUNTU_UUID):
        if _state(uuid) not in (None, ERROR, OUT_OF_DATE):
            return uuid
    return None


def turn_on(
    uuids: tuple[str, ...] = (UUID, UBUNTU_UUID),
    works: Callable[[], bool | None] | None = None,
    silent: str = "",
) -> bool:
    """Turn an extension on (the tray's by default), the first of ``uuids`` installed when none
    is there. False when the user said no in GNOME's window; NotForThisGnome when it has no
    version for this one; TrayError when it failed, with ``silent`` when ``works`` stays false.
    Blocks until the answer: never on the GUI thread."""
    works = works or tray_shown
    try:
        properties = "org.freedesktop.DBus.Properties"
        shell = "org.gnome.Shell.Extensions"
        allowed = _call(
            shell, "/org/gnome/Shell/Extensions", properties, "Get", "ss",
            (shell, "UserExtensionsEnabled"), CALL_TIMEOUT_S,
        )[0][1]  # fmt: skip
        if not allowed:  # the switch for all of them: the user's choice, left alone
            raise TrayError(tr("les extensions sont désactivées dans GNOME (application « Extensions »)"))
        if uuid := installed_extension(*uuids):
            done = bool(_shell("EnableExtension", "s", uuid)[0])
            if not done:
                raise TrayError(tr("GNOME n'a pas activé l'extension"))
        else:
            version = shell_version()
            accepted = _accepted_versions(uuids[0])
            if accepted is not None and version not in accepted:
                raise _not_for_this_gnome(version)
            if _shell("InstallRemoteExtension", "s", uuids[0], timeout=ANSWER_TIMEOUT_S)[0] == "cancelled":
                return False
            if _state(uuids[0]) == OUT_OF_DATE:
                raise _not_for_this_gnome(version)
    except TrayError:
        raise
    except Exception as exc:
        log.warning("GNOME extension not turned on: %r", exc)
        raise TrayError(_reason(exc)) from exc
    end = time.monotonic() + APPEAR_TIMEOUT_S
    while not works():
        if time.monotonic() > end:
            raise TrayError(silent or tr("l'extension est installée, mais l'icône n'apparaît pas encore"))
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


def _refused_path(offer: str = "no-tray-offer"):
    return state_dir() / offer


def refused(offer: str = "no-tray-offer") -> bool:
    """The user does not want to be asked; or no version for this GNOME was found lately."""
    path = _refused_path(offer)
    try:
        version = path.read_text(encoding="utf-8").strip()
        if not version:
            return True
        return version == shell_version() and time.time() - path.stat().st_mtime < ASK_AGAIN_S
    except FileNotFoundError:
        return False
    except Exception as exc:
        log.info("Offer not read: %r", exc)
        return True


def refuse(offer: str = "no-tray-offer", version: str = "") -> None:
    """``version``: only while GNOME stays at this one, and for a month."""
    path = _refused_path(offer)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(version, encoding="utf-8")
