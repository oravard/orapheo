"""Desktop integration (``aivc setup``) and system checks.

Installs, for the current user only, the application launcher, its icon and the session
autostart entry, all pointing at the ``aivc`` executable currently running (the
``uv tool install`` one, or a development virtual environment). Then checks what the
application needs from the system and explains how to fix what is missing.
"""

from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

from aivoicecontrol.config import Config

APP_ID = "aivoicecontrol"
UDEV_RULE_NAME = "70-aivoicecontrol-uinput.rules"
UDEV_RULE = 'KERNEL=="uinput", SUBSYSTEM=="misc", MODE="0660", GROUP="input", OPTIONS+="static_node=uinput"\n'
UDEV_DIRS = (Path("/etc/udev/rules.d"), Path("/usr/lib/udev/rules.d"), Path("/lib/udev/rules.d"))


def _data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")


def _config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def desktop_file_path() -> Path:
    return _data_home() / "applications" / f"{APP_ID}.desktop"


def autostart_file_path() -> Path:
    return _config_home() / "autostart" / f"{APP_ID}.desktop"


def icon_path() -> Path:
    return _data_home() / "icons/hicolor/256x256/apps" / f"{APP_ID}.png"


def aivc_executable() -> Path:
    """The ``aivc`` launcher of the running installation."""
    beside = Path(sys.executable).parent / "aivc"
    if beside.is_file():
        return beside
    found = shutil.which("aivc")
    if found:
        return Path(found)
    raise FileNotFoundError("aivc executable not found")


def desktop_entry(exe: Path, *, autostart: bool = False) -> str:
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Name=AIVoiceControl",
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
    from PySide6.QtWidgets import QApplication

    if QApplication.instance() is None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")  # no window: drawing only
        # QApplication rather than QGuiApplication: usable by widgets created later on.
        app = QApplication([sys.argv[0]])  # noqa: F841 - must live while drawing
    from aivoicecontrol.ui.icons import TrayState, make_pixmap

    path.parent.mkdir(parents=True, exist_ok=True)
    if not make_pixmap(TrayState.READY, 256).save(str(path), "PNG"):
        raise OSError(f"could not write {path}")


def install(exe: Path, *, autostart: bool = True) -> list[Path]:
    """Install launcher, icon and (optionally) autostart entry. Returns the files written."""
    written = []
    for path, content in ((desktop_file_path(), desktop_entry(exe)),) + (
        ((autostart_file_path(), desktop_entry(exe, autostart=True)),) if autostart else ()
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        written.append(path)
    if not autostart:
        autostart_file_path().unlink(missing_ok=True)
    write_icon(icon_path())
    written.append(icon_path())
    return written


def uninstall() -> list[Path]:
    """Remove what :func:`install` wrote. Returns the files removed."""
    removed = []
    for path in (desktop_file_path(), autostart_file_path(), icon_path()):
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


def udev_fix() -> str:
    return (
        "Installer la règle udev d'AIVoiceControl :\n"
        f"  echo '{UDEV_RULE.strip()}' | sudo tee /etc/udev/rules.d/{UDEV_RULE_NAME}\n"
        "  sudo udevadm control --reload && sudo udevadm trigger --name-match=uinput"
    )


def check_system(config: Config) -> list[Check]:
    checks: list[Check] = []
    if sys.platform.startswith("linux"):
        checks += _linux_checks(config)
    checks.append(_microphone_check(config))
    if config.stt.engine == "local":
        checks.append(_gpu_check(config))
    checks.append(_llm_key_check(config))
    return checks


def _llm_key_check(config: Config) -> Check:
    from aivoicecontrol.config import LLM_API_KEY_ENV, resolve_llm_api_key

    name = "Clé API du LLM (commandes vocales)"
    fix = f"Indiquer le fichier de la clé dans [llm] api_key_file, ou la variable {LLM_API_KEY_ENV}"
    try:
        key = resolve_llm_api_key(config.llm)
    except OSError as exc:
        return Check(name, False, str(exc), fix, required=False)
    if not key:
        return Check(
            name, False, "aucune clé : les commandes vocales ne fonctionneront pas", fix, required=False
        )
    return Check(name, True, config.llm.api_base_url)


def _linux_checks(config: Config) -> list[Check]:
    from aivoicecontrol.platform.linux.evdev_hotkey import list_keyboards
    from aivoicecontrol.platform.linux.xkb import LayoutName, detect_layout

    group_fix = (
        "Ajouter l'utilisateur au groupe input, puis fermer et rouvrir la session :\n"
        "  sudo usermod -aG input $USER"
    )
    checks = []
    keyboards = list_keyboards()
    checks.append(
        Check(
            "Lecture du clavier (raccourci)",
            bool(keyboards),
            ", ".join(name for _, name in keyboards) or "aucun clavier lisible dans /dev/input",
            group_fix,
        )
    )

    writable = os.access("/dev/uinput", os.W_OK)
    rules = udev_rules_granting_uinput()
    ours = [r for r in rules if r.name == UDEV_RULE_NAME]
    if not writable:
        fix = (group_fix + "\n" if "input" not in _groups() else "") + udev_fix()
        checks.append(Check("Clavier virtuel /dev/uinput (saisie)", False, "pas d'accès en écriture", fix))
    elif rules and not ours:
        others = ", ".join(str(r) for r in rules)
        checks.append(
            Check(
                "Clavier virtuel /dev/uinput (saisie)",
                True,
                f"accès accordé par une règle d'un autre logiciel ({others})",
                "Pour ne plus en dépendre si ce logiciel est désinstallé.\n" + udev_fix(),
            )
        )
    else:
        checks.append(Check("Clavier virtuel /dev/uinput (saisie)", True))

    if config.injection.xkb_layout:
        name = LayoutName(config.injection.xkb_layout, config.injection.xkb_variant or "")
        layout = f"{name} (configurée)"
    else:
        layout = f"{detect_layout()} (détectée)"
    checks.append(Check("Disposition du clavier", True, layout))
    wtype = shutil.which("wtype")
    checks.append(
        Check(
            "wtype (saisie de secours)",
            wtype is not None,
            wtype or "absent",
            "" if wtype else "Facultatif : sudo dnf install wtype (caractères absents de la disposition)",
            required=False,
        )
    )
    return checks


def _groups() -> set[str]:
    import grp

    return {grp.getgrgid(g).gr_name for g in os.getgroups()}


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
                    "Micro", False, f"aucun micro ne correspond à {config.audio.input_device!r}",
                    "Choisir un micro dans la fenêtre de configuration (aivc devices pour la liste)",
                )  # fmt: skip
            return Check("Micro", True, matches[0])
        default = sd.query_devices(kind="input")
        return Check("Micro", True, f"{default['name']} (par défaut)")
    except Exception as exc:
        return Check("Micro", False, str(exc), "Vérifier PipeWire / PulseAudio et le branchement du micro")


def _gpu_check(config: Config) -> Check:
    try:
        from aivoicecontrol.stt import cuda_libs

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
            "GPU (transcription locale)",
            False,
            f"{count} GPU CUDA, mais {', '.join(missing)} introuvable{'s' if len(missing) > 1 else ''} :"
            " transcription sur le processeur",
            "Réinstaller avec l'option cuda : uv tool install --reinstall '.[cuda,tts]'",
            required=False,
        )
    if count:
        return Check("GPU (transcription locale)", True, f"{count} GPU CUDA", required=False)
    return Check(
        "GPU (transcription locale)",
        False,
        error or "aucun GPU CUDA : transcription sur le processeur, nettement plus lente",
        "Installer avec l'option cuda (uv tool install '.[cuda]'), ou choisir le moteur cloud",
        required=False,
    )
