"""Try the guide of the first launch as on a computer where nothing was ever installed.

    uv run python scripts/try_wizard.py             # a new environment, then the guide
    uv run python scripts/try_wizard.py --first     # a first launch again, nothing downloaded again
    uv run python scripts/try_wizard.py --again     # the next launch: goes on where the last one stopped
    uv run python scripts/try_wizard.py --no-voice  # without the local voice installed
    uv run python scripts/try_wizard.py --no-gpu    # as on a computer without an NVIDIA card
    uv run python scripts/try_wizard.py --remove    # delete it

Everything is in one folder (``~/orapheo-essai-guide``): a Python environment made by uv, the
settings, the keys, the models. The user's own Orapheo, its settings and its models are neither
read nor changed, but only one Orapheo runs at a time: it must be quit first. What is started is
Orapheo itself, as from the applications menu: it opens its guide the first time, then goes on in
the notification area, until « Quitter ».
The Python packages come from uv's cache when they are there (``--no-cache``: downloaded again
too, 1 to 2 GB); the models are always downloaded (up to 2 GB).
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FOLDER = Path.home() / "orapheo-essai-guide"
MARK = "made-by-try_wizard"  # only a folder made here is ever deleted
WINDOWS = os.name == "nt"


def environment(folder: Path) -> dict[str, str]:
    """The current environment, with every folder of Orapheo and of the models moved; not those
    of the desktop, where the keyboard layout and the default applications are read."""
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("ORAPHEO_", "AIVC_", "HF_", "HUGGINGFACE_")) and name != "VIRTUAL_ENV"
    }
    env["ORAPHEO_HOME"] = str(folder)
    env["HF_HOME"] = str(folder / "models")
    env["ORAPHEO_WIZARD_TRIAL"] = "1"
    return env


def remove(folder: Path) -> None:
    if not folder.exists():
        return
    if not (folder / MARK).is_file():
        sys.exit(f"{folder} n'a pas été créé par ce script : je n'y touche pas.")
    shutil.rmtree(folder)
    print(f"Supprimé : {folder}")


def has_nvidia() -> bool:
    """An NVIDIA card with its driver, as the installers see it."""
    return Path("/proc/driver/nvidia/version").exists() or shutil.which("nvidia-smi") is not None


def build(folder: Path, *, voice: bool, gpu: bool, cache: bool) -> None:
    folder.mkdir(parents=True)
    (folder / MARK).write_text("scripts/try_wizard.py\n", encoding="utf-8")
    python = folder / "python"
    options = [] if cache else ["--no-cache"]
    subprocess.run(["uv", "venv", "--quiet", "--python", "3.12", str(python)], check=True)
    # the versions of the lock file, as the installer does
    constraints = folder / "constraints.txt"
    subprocess.run(
        ["uv", "export", "--quiet", "--frozen", "--no-dev", "--all-extras", "--no-emit-project",
         "--no-hashes", "--no-header", "--output-file", str(constraints)],
        cwd=ROOT, check=True, stdout=subprocess.DEVNULL,
    )  # fmt: skip
    # built from the working tree, changes not committed included; not editable: a real installation
    extras = [name for name, wanted in (("cuda", gpu), ("tts", voice)) if wanted]
    what = f"orapheo[{','.join(extras)}] @ {ROOT.as_uri()}" if extras else f"orapheo @ {ROOT.as_uri()}"
    subprocess.run(
        ["uv", "pip", "install", *options, "--python", str(python), "--constraints", str(constraints),
         "--reinstall-package", "orapheo", what],
        cwd=ROOT, check=True,
    )  # fmt: skip


def update(folder: Path) -> None:
    """Orapheo as it is now in the working tree; its packages and the models are kept."""
    subprocess.run(
        ["uv", "pip", "install", "--quiet", "--python", str(folder / "python"), "--no-deps",
         "--reinstall-package", "orapheo", f"orapheo @ {ROOT.as_uri()}"],
        cwd=ROOT, check=True,
    )  # fmt: skip


def forget(folder: Path) -> None:
    """The settings and the state of the trial deleted: as if Orapheo had never been started."""
    for name in ("config", "state", "data", "cache"):
        shutil.rmtree(folder / name, ignore_errors=True)


def another_runs() -> bool:
    """An Orapheo holds the lock of the session (looked at, then given back)."""
    from orapheo import instance

    if not instance.acquire_instance_lock():
        return True
    os.close(instance._held.pop())
    return False


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--folder", type=Path, default=FOLDER)
    parser.add_argument("--again", action="store_true", help="keep what the last trial downloaded")
    parser.add_argument("--first", action="store_true", help="the same, its settings and state deleted")
    parser.add_argument("--no-voice", action="store_true", help="the local voice is not installed")
    parser.add_argument("--no-gpu", action="store_true", help="the graphics card's libraries left out")
    parser.add_argument("--no-cache", action="store_true", help="download the Python packages again")
    parser.add_argument("--remove", action="store_true", help="delete the trial's folder")
    parser.add_argument("--install-only", action="store_true", help="do not open the guide")
    args = parser.parse_args()
    folder = args.folder.expanduser().resolve()
    if args.remove:
        remove(folder)
        return 0
    if not args.install_only and another_runs():
        sys.exit("Un Orapheo est lancé : quittez-le d'abord (icône › Quitter), puis relancez l'essai.")
    if (args.again or args.first) and (folder / MARK).is_file():
        update(folder)
        if args.first:
            forget(folder)
    else:
        remove(folder)
        print(f"Nouvel environnement dans {folder}…")
        build(folder, voice=not args.no_voice, gpu=has_nvidia() and not args.no_gpu, cache=not args.no_cache)
    if args.install_only:
        return 0
    print("Après le guide, l'Orapheo de l'essai continue : icône › Quitter pour finir.")
    program = folder / "python" / ("Scripts/orapheo.exe" if WINDOWS else "bin/orapheo")
    code = subprocess.run([str(program), "-v", "tray"], env=environment(folder), cwd=folder).returncode
    print("\nLancement suivant (reprise du guide) : uv run python scripts/try_wizard.py --again")
    print("Un premier lancement à nouveau : uv run python scripts/try_wizard.py --first")
    print("Tout supprimer : uv run python scripts/try_wizard.py --remove")
    return code


if __name__ == "__main__":
    sys.exit(main())
