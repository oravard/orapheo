"""Desktop integration (``orapheo setup``) and system checks.

Installs, for the current user only, the application launcher, its icon and the session
autostart entry, all pointing at the ``orapheo`` executable currently running (the
``uv tool install`` one, or a development virtual environment). Then checks what the
application needs from the system and explains how to fix what is missing.

Linux: ``.desktop`` entries and a PNG icon (XDG folders). Windows: shortcuts in the Start
menu and in the Startup folder, running ``pythonw.exe -m orapheo tray`` beside
``orapheo.exe`` (no console window), and an ``.ico`` icon.
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

from orapheo.config import Config
from orapheo.translations import tr

log = logging.getLogger(__name__)

APP_ID = "orapheo"
UDEV_RULE_NAME = "70-orapheo-uinput.rules"
UDEV_RULE = 'KERNEL=="uinput", SUBSYSTEM=="misc", MODE="0660", GROUP="input", OPTIONS+="static_node=uinput"\n'
UDEV_DIRS = (Path("/etc/udev/rules.d"), Path("/usr/lib/udev/rules.d"), Path("/lib/udev/rules.d"))
INPUT_GROUP_COMMAND = "sudo usermod -aG input $USER"
WINDOWS = os.name == "nt"
SHORTCUT = "Orapheo.lnk"
OLD_APP_ID = "aivoicecontrol"  # the name until 19 December 2026: its entries are removed
OLD_SHORTCUT = "AIVoiceControl.lnk"
DESCRIPTION = "Dictée vocale dans n'importe quelle application"


def _data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")


def _config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def launcher_path() -> Path:
    """The application's entry in the applications menu (Start menu on Windows)."""
    if WINDOWS:
        from orapheo.platform.windows.integration import start_menu_dir

        return start_menu_dir() / SHORTCUT
    return _data_home() / "applications" / f"{APP_ID}.desktop"


def autostart_path() -> Path:
    if WINDOWS:
        from orapheo.platform.windows.integration import startup_dir

        return startup_dir() / SHORTCUT
    return _config_home() / "autostart" / f"{APP_ID}.desktop"


def icon_path() -> Path:
    if WINDOWS:
        from orapheo.appdirs import data_dir

        return data_dir() / f"{APP_ID}.ico"
    return _data_home() / "icons/hicolor/256x256/apps" / f"{APP_ID}.png"


def old_paths() -> list[Path]:
    """Launcher, autostart entry and icon written under the old name (AIVoiceControl)."""
    if WINDOWS:
        from orapheo.platform.windows.integration import start_menu_dir, startup_dir

        return [
            start_menu_dir() / OLD_SHORTCUT,
            startup_dir() / OLD_SHORTCUT,
            icon_path().with_stem(OLD_APP_ID),
        ]
    return [
        _data_home() / "applications" / f"{OLD_APP_ID}.desktop",
        _config_home() / "autostart" / f"{OLD_APP_ID}.desktop",
        icon_path().with_stem(OLD_APP_ID),
    ]


def remove_old() -> list[Path]:
    """The entries of the old name removed (they start a program that no longer exists)."""
    removed = []
    for path in old_paths():
        try:
            path.unlink()
        except FileNotFoundError:
            continue
        except OSError as exc:
            log.warning("Could not remove %s: %s", path, exc)
            continue
        removed.append(path)
    return removed


def orapheo_executable() -> Path:
    """The ``orapheo`` launcher of the running installation."""
    beside = Path(sys.executable).parent / ("orapheo.exe" if WINDOWS else "orapheo")
    if beside.is_file():
        return beside
    found = shutil.which("orapheo")
    if found:
        return Path(found)
    raise FileNotFoundError("orapheo executable not found")


def desktop_entry(exe: Path, *, autostart: bool = False) -> str:
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Name=Orapheo",
        "GenericName=Dictée vocale",
        "Comment=Dictée vocale dans n'importe quelle application",
        f"Exec={exe} tray",
        f"Icon={APP_ID}",
        "Terminal=false",
        "Categories=Utility;Accessibility;",
        "Keywords=dictée;voix;dictation;voice;speech;",
        "StartupNotify=false",
    ]
    if autostart:
        lines.append("X-GNOME-Autostart-enabled=true")
    return "\n".join(lines) + "\n"


def write_icon(path: Path) -> None:
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtWidgets import QApplication

    if QApplication.instance() is None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")  # no window: drawing only
        # QApplication rather than QGuiApplication: usable by widgets created later on.
        app = QApplication([sys.argv[0]])  # noqa: F841 - must live while drawing
    from orapheo.ui.icons import TrayState, make_pixmap

    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix != ".ico":
        if not make_pixmap(TrayState.READY, 256).save(str(path), "PNG"):
            raise OSError(f"could not write {path}")
        return
    from orapheo.platform.windows.integration import ICON_SIZES, ico_bytes

    pngs = {}
    for size in ICON_SIZES:  # each size drawn for itself: sharp in menus and the taskbar
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        make_pixmap(TrayState.READY, size).save(buffer, "PNG")
        pngs[size] = bytes(buffer.data())
    path.write_bytes(ico_bytes(pngs))


def _install_windows(exe: Path, autostart: bool) -> list[Path]:
    from orapheo.platform.windows.integration import write_shortcut

    write_icon(icon_path())
    pythonw = exe.with_name("pythonw.exe")  # beside orapheo.exe: the tray without a console window
    paths = [launcher_path()] + ([autostart_path()] if autostart else [])
    for path in paths:
        write_shortcut(
            path,
            pythonw,
            "-m orapheo tray",
            icon=icon_path(),
            description=DESCRIPTION,
            workdir=Path.home(),
        )
    if not autostart:
        autostart_path().unlink(missing_ok=True)
    return [*paths, icon_path()]


def install(exe: Path, *, autostart: bool = True) -> list[Path]:
    """Install launcher, icon and (optionally) autostart entry. Returns the files written."""
    remove_old()
    if WINDOWS:
        return _install_windows(exe, autostart)
    written = []
    for path, content in ((launcher_path(), desktop_entry(exe)),) + (
        ((autostart_path(), desktop_entry(exe, autostart=True)),) if autostart else ()
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        written.append(path)
    if not autostart:
        autostart_path().unlink(missing_ok=True)
    write_icon(icon_path())
    written.append(icon_path())
    return written


def uninstall() -> list[Path]:
    """Remove what :func:`install` wrote. Returns the files removed."""
    removed = remove_old()
    for path in (launcher_path(), autostart_path(), icon_path()):
        if path.exists():
            path.unlink()
            removed.append(path)
    return removed


# --- system checks ------------------------------------------------------------------------


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""
    fix: str = ""  # how to fix it, when not ok (or a recommendation when ok)
    required: bool = True


def udev_rules_granting_uinput(dirs: tuple[Path, ...] = UDEV_DIRS) -> list[Path]:
    found = []
    for d in dirs:
        try:
            files = sorted(d.glob("*.rules"))
        except OSError:
            continue
        for f in files:
            try:
                if "uinput" in f.read_text(encoding="utf-8", errors="replace"):
                    found.append(f)
            except OSError:
                continue
    return found


def udev_commands() -> list[str]:
    return [
        f"echo '{UDEV_RULE.strip()}' | sudo tee /etc/udev/rules.d/{UDEV_RULE_NAME}",
        "sudo udevadm control --reload && sudo udevadm trigger --name-match=uinput",
    ]


def udev_fix() -> str:
    return tr("Installer la règle udev d'Orapheo :") + "".join(f"\n  {line}" for line in udev_commands())


def keyboard_commands() -> list[str]:
    """What the user must run in a terminal for the dictation's key to be read and its text to be
    typed; empty: nothing. The group's one works once the session is opened again."""
    if not sys.platform.startswith("linux"):
        return []
    from orapheo.platform.linux.evdev_hotkey import list_keyboards

    typing = os.access("/dev/uinput", os.W_OK)
    commands = []
    if not list_keyboards() or (not typing and "input" not in _groups()):
        commands.append(INPUT_GROUP_COMMAND)
    return commands if typing else commands + udev_commands()


def check_system(config: Config) -> list[Check]:
    checks: list[Check] = []
    if sys.platform.startswith("linux"):
        checks += _linux_checks(config)
    elif WINDOWS:
        checks.append(_vc_runtime_check())
    checks.append(_microphone_check(config))
    if config.stt.engine == "local":
        checks.append(_gpu_check(config))
    checks.append(_llm_key_check(config))
    checks += _connector_checks(config)
    return checks


def _connector_checks(config: Config) -> list[Check]:
    """Applications driven through their own tools (connectors.py), when installed."""
    from orapheo.connectors import CONNECTORS, status
    from orapheo.desktop.applications import installed_apps

    try:
        apps = installed_apps()
    except Exception as exc:  # the menu of applications unreadable: nothing to say
        log.debug("Applications not listed: %s", exc)
        return []
    checks = []
    for connector in CONNECTORS:
        if (found := status(connector, config, apps)) is None:
            continue
        ok, text = found
        fix = "" if ok else tr("Réglages › Bureau › Applications utilisées")
        checks.append(
            Check(tr("Outils de {name}").format(name=connector.name), ok, text, fix, required=False)
        )
    return checks + _catalog_checks(config, apps)


def _catalog_checks(config: Config, apps: list) -> list[Check]:
    """Servers of other programs we tried (catalog.py), when their application is installed."""
    from orapheo.agent.trust import REFUSED, WHERE, TrustStore
    from orapheo.catalog import CATALOG, installed, plugin_state, shown, spec_of, user_servers

    trust = TrustStore()
    checks = []
    for server in CATALOG:
        if server.key in user_servers(config) or installed(server, apps) is None:
            continue
        spec = spec_of(server)
        why = trust.blocked(spec)
        name = tr("Outils de {name}").format(name=server.name)
        where = tr(WHERE)
        if server.key not in config.mcp.catalog:
            if why != REFUSED:
                text = tr("{name} est installé : son serveur d'outils peut être ajouté ({origin})").format(
                    name=server.name, origin=shown(server.origin)
                )
                checks.append(Check(name, False, text, f"{where} › {tr('Ajouter…')}", required=False))
            continue
        ready, plugin = plugin_state(server)
        if why:
            text = tr("en attente de votre accord : {why}").format(why=tr(why))
            checks.append(Check(name, False, text, where, required=False))
        elif not ready:
            checks.append(
                Check(name, False, plugin, f"{where} › {shown(server.install_label)}", required=False)
            )
        else:
            text = tr("{name} piloté par ses outils ({plugin}) ; {ready}").format(
                name=server.name, plugin=plugin, ready=shown(server.ready)
            )
            checks.append(Check(name, True, text, "", required=False))
    return checks


def _vc_runtime_check() -> Check:
    from orapheo.platform.windows.integration import (
        VC_RUNTIME_FIX,
        vc_runtime_problem,
        vc_runtime_version,
    )

    name = tr("Runtime Visual C++ (détection de la voix)")
    if problem := vc_runtime_problem():
        return Check(name, False, problem, VC_RUNTIME_FIX)
    return Check(name, True, ".".join(str(n) for n in vc_runtime_version() or ()))


def startup_problem() -> str | None:
    """What prevents the service from starting at all, with its fix (Windows: an old Visual C++
    runtime makes onnxruntime crash the whole program at import)."""
    if not WINDOWS:
        return None
    from orapheo.platform.windows.integration import VC_RUNTIME_FIX, vc_runtime_problem

    problem = vc_runtime_problem()
    return (
        tr("Orapheo ne peut pas démarrer : {problem}.").format(problem=problem) + f"\n{VC_RUNTIME_FIX}"
        if problem
        else None
    )


def _llm_key_check(config: Config) -> Check:
    from orapheo.config import LLM_API_KEY_ENV, resolve_llm_api_key

    name = tr("Clé API du LLM (commandes vocales)")
    fix = tr(
        "Saisir la clé dans la fenêtre de configuration (onglet « Commandes vocales »), ou indiquer son"
        " fichier dans [llm] api_key_file, ou la variable {name}"
    ).format(name=LLM_API_KEY_ENV)
    try:
        key = resolve_llm_api_key(config.llm)
    except OSError as exc:
        return Check(name, False, str(exc), fix, required=False)
    if not key:
        return Check(
            name, False, tr("aucune clé : les commandes vocales ne fonctionneront pas"), fix, required=False
        )
    return Check(name, True, config.llm.api_base_url)


def _linux_checks(config: Config) -> list[Check]:
    from orapheo.platform.linux.evdev_hotkey import list_keyboards
    from orapheo.platform.linux.layouts import detect_layout
    from orapheo.platform.linux.xkb import LayoutName

    group_fix = (
        tr("Ajouter l'utilisateur au groupe input, puis fermer et rouvrir la session :") + "\n"
        f"  {INPUT_GROUP_COMMAND}"
    )
    checks = []
    keyboards = list_keyboards()
    checks.append(
        Check(
            tr("Lecture du clavier (raccourci)"),
            bool(keyboards),
            ", ".join(name for _, name in keyboards) or tr("aucun clavier lisible dans /dev/input"),
            group_fix,
        )
    )

    writable = os.access("/dev/uinput", os.W_OK)
    rules = udev_rules_granting_uinput()
    ours = [r for r in rules if r.name == UDEV_RULE_NAME]
    if not writable:
        fix = (group_fix + "\n" if "input" not in _groups() else "") + udev_fix()
        checks.append(
            Check(tr("Clavier virtuel /dev/uinput (saisie)"), False, tr("pas d'accès en écriture"), fix)
        )
    elif rules and not ours:
        others = ", ".join(str(r) for r in rules)
        checks.append(
            Check(
                tr("Clavier virtuel /dev/uinput (saisie)"),
                True,
                tr("accès accordé par une règle d'un autre logiciel ({rules})").format(rules=others),
                tr("Pour ne plus en dépendre si ce logiciel est désinstallé.") + "\n" + udev_fix(),
            )
        )
    else:
        checks.append(Check(tr("Clavier virtuel /dev/uinput (saisie)"), True))

    if config.injection.xkb_layout:
        name = LayoutName(config.injection.xkb_layout, config.injection.xkb_variant or "")
        layout = tr("{layout} (configurée)").format(layout=name)
    else:
        layout = tr("{layout} (détectée)").format(layout=detect_layout())
    checks.append(Check(tr("Disposition du clavier"), True, layout))
    wtype = shutil.which("wtype")
    checks.append(
        Check(
            tr("wtype (saisie de secours)"),
            wtype is not None,
            wtype or tr("absent"),
            "" if wtype else tr("Facultatif : sudo dnf install wtype (caractères absents de la disposition)"),
            required=False,
        )
    )
    for check in (_tray_check(), _windows_check()):
        if check is not None:
            checks.append(check)
    return checks


def _tray_check() -> Check | None:
    """The desktop shows tray icons (GNOME needs an extension); None outside a session."""
    from orapheo.platform.linux import gnome_tray

    if not os.environ.get("XDG_CURRENT_DESKTOP") or (shown := gnome_tray.tray_shown()) is None:
        return None
    name = tr("Zone de notification (icône)")
    if shown:
        return Check(name, True, required=False)
    if gnome_tray.is_gnome():
        fix = tr("Lancer Orapheo : il propose d'installer l'extension AppIndicator.")
        fix += "\n" + gnome_tray.by_hand()
        return Check(name, False, tr("GNOME n'affiche pas les icônes sans extension"), fix, required=False)
    fix = tr("Lancer de nouveau Orapheo ouvre sa configuration, où se trouve aussi « Quitter Orapheo ».")
    return Check(name, False, tr("ce bureau n'en affiche pas"), fix, required=False)


def _windows_check() -> Check | None:
    """GNOME gives its open windows (through an extension); None on another desktop."""
    from orapheo.platform.linux import gnome_tray, gnome_windows

    if not gnome_tray.is_gnome() or (known := gnome_windows.known()) is None:
        return None
    name = tr("Fenêtres ouvertes")
    if known:
        return Check(name, True, required=False)
    fix = tr("Lancer Orapheo : il propose d'installer l'extension Window Calls.")
    fix += "\n" + gnome_windows.by_hand()
    return Check(name, False, tr("partiellement, par l'accessibilité"), fix, required=False)


def _groups() -> set[str]:
    import grp

    return {grp.getgrgid(g).gr_name for g in os.getgroups()}


def session_to_reopen() -> bool:
    """The user was put in the ``input`` group during this session: the keyboard can only be read
    once it is closed and opened again."""
    if not sys.platform.startswith("linux"):
        return False
    import getpass
    import grp

    try:
        return getpass.getuser() in grp.getgrnam("input").gr_mem and "input" not in _groups()
    except (KeyError, OSError):
        return False


def _microphone_check(config: Config) -> Check:
    try:
        import sounddevice as sd

        if config.audio.input_device:
            matches = [
                d["name"]
                for d in sd.query_devices()
                if d["max_input_channels"] > 0 and config.audio.input_device.lower() in d["name"].lower()
            ]
            if not matches:
                return Check(
                    tr("Micro"),
                    False,
                    tr("aucun micro ne correspond à {name}").format(name=repr(config.audio.input_device)),
                    tr("Choisir un micro dans la fenêtre de configuration (orapheo devices pour la liste)"),
                )  # fmt: skip
            return Check(tr("Micro"), True, matches[0])
        default = sd.query_devices(kind="input")
        return Check(tr("Micro"), True, tr("{name} (par défaut)").format(name=default["name"]))
    except Exception as exc:
        fix = (
            tr(
                "Vérifier le branchement du micro, et dans Paramètres > Confidentialité et sécurité > "
                "Microphone,"
                " l'accès au micro des applications de bureau (par SSH, aucun micro n'est visible)"
            )
            if WINDOWS
            else tr("Vérifier PipeWire / PulseAudio et le branchement du micro")
        )
        return Check(tr("Micro"), False, str(exc), fix)


def _gpu_check(config: Config) -> Check:
    try:
        from orapheo.stt import cuda_libs

        cuda_libs.preload_nvidia_libs()
        import ctranslate2

        count = ctranslate2.get_cuda_device_count()
        missing = cuda_libs.missing_cuda_libs() if count else []
    except Exception as exc:
        count, missing, error = 0, [], str(exc)
    else:
        error = ""
    if missing:
        return Check(
            tr("GPU (transcription locale)"),
            False,
            tr("{count} GPU CUDA, mais introuvable(s) : {missing} : transcription sur le processeur").format(
                count=count, missing=", ".join(missing)
            ),
            tr("Réinstaller avec l'option cuda : uv tool install --reinstall '.[cuda,tts]'"),
            required=False,
        )
    if count:
        return Check(tr("GPU (transcription locale)"), True, f"{count} GPU CUDA", required=False)
    return Check(
        tr("GPU (transcription locale)"),
        False,
        error or tr("aucun GPU CUDA : transcription sur le processeur, nettement plus lente"),
        tr("Installer avec l'option cuda (uv tool install '.[cuda]'), ou choisir le moteur cloud"),
        required=False,
    )
