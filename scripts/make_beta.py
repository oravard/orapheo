"""Build the archives given to beta testers, from a commit.

    uv run python scripts/make_beta.py                    # HEAD, Windows and Linux
    uv run python scripts/make_beta.py --platform windows --commit d829c07
    uv run python scripts/make_beta.py --worktree         # uncommitted files, for a trial

Each archive holds one folder ``Orapheo-<version>-<commit>`` with the installer of its
system (``packaging/<system>/``), its notice, ``VERSION.txt`` and ``orapheo/``: the
sources and ``constraints.txt``, the versions of ``uv.lock`` (``uv tool install`` does not read
the lock file, the installers pass it as constraints). No key and no settings: each tester
enters their own key in the settings window.

Windows: a .zip; the PowerShell script and the notice in UTF-8 with a byte order mark
(Windows PowerShell 5.1 reads a script without it in the ANSI code page), every text file with
CRLF line ends. Linux: a .tar.gz, install.sh executable.
"""

from __future__ import annotations

import argparse
import io
import re
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_PATHS = ("pyproject.toml", "uv.lock", "README.md", "README.fr.md", "LICENSE", ".python-version", "src")
PLATFORMS = ("windows", "linux")
DEFAULT_OUT = Path.home() / "orapheo-export"
SKIPPED_PARTS = {"__pycache__", ".pytest_cache", ".ruff_cache"}


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout.strip()


def _wanted(relative: str) -> bool:
    parts = Path(relative).parts
    return not SKIPPED_PARTS.intersection(parts) and not relative.endswith((".pyc", ".pyo"))


def export_tree(dest: Path, ref: str | None, paths: tuple[str, ...]) -> None:
    """``paths`` of the commit ``ref`` (None: the working tree, files git does not ignore)."""
    dest.mkdir(parents=True, exist_ok=True)
    if ref is None:
        listed = _git("ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *paths)
        for relative in filter(None, listed.split("\0")):
            source = ROOT / relative
            if not source.is_file() or not _wanted(relative):
                continue  # deleted but still in the index
            target = dest / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read_bytes())
            target.chmod(source.stat().st_mode & 0o777)
        return
    data = subprocess.run(
        ["git", "archive", "--format=tar", ref, "--", *paths], cwd=ROOT, check=True, capture_output=True
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        members = [m for m in tar.getmembers() if _wanted(m.name)]
        tar.extractall(dest, members=members, filter="data")


def write_constraints(app: Path) -> None:
    """The locked versions of every package, for every system and option (markers kept)."""
    result = subprocess.run(
        ["uv", "export", "--frozen", "--no-dev", "--all-extras", "--no-emit-project", "--no-hashes",
         "--no-header", "--format", "requirements-txt", "--output-file", "constraints.txt"],
        cwd=app, capture_output=True, text=True,
    )  # fmt: skip
    if result.returncode != 0:
        sys.exit(f"uv export a échoué :\n{result.stderr}")


def read_version(init: Path) -> str:
    """``__version__`` of ``orapheo/__init__.py``, the only place where the number is written."""
    match = re.search(r'^__version__ = "([^"]+)"', init.read_text(encoding="utf-8"), re.MULTILINE)
    if not match:
        sys.exit(f"__version__ introuvable dans {init}")
    return match.group(1)


def build_module(commit: str, date: str) -> str:
    """``orapheo/_build.py``: the commit shown beside the version (settings window, tray)."""
    return f'"""Written by scripts/make_beta.py."""\n\nCOMMIT = {commit!r}\nDATE = {date!r}\n'


def windows_text(text: str, *, bom: bool) -> bytes:
    """CRLF line ends, UTF-8 (with a byte order mark when asked)."""
    data = text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8")
    return b"\xef\xbb\xbf" + data if bom else data


def prepare_packaging(folder: Path, platform: str, version_line: str) -> None:
    """The installer files of ``platform`` (already exported in ``folder``), made ready."""
    for path in folder.iterdir():
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        if path.name.startswith(("LISEZMOI", "README")):
            text = text.replace("{version}", version_line)
        if platform == "windows":
            if path.suffix == ".cmd" and not text.isascii():
                sys.exit(f"{path.name} : un fichier .cmd doit rester en ASCII (page de code de la console)")
            path.write_bytes(windows_text(text, bom=path.suffix in (".ps1", ".txt")))
        else:
            path.write_text(text, encoding="utf-8")
    line = version_line + "\n"
    (folder / "VERSION.txt").write_bytes(
        windows_text(line, bom=False) if platform == "windows" else line.encode()
    )


def _zip(folder: Path, archive: Path) -> None:
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        z.write(folder, folder.name)
        for path in sorted(folder.rglob("*")):
            z.write(path, path.relative_to(folder.parent).as_posix())


def _tar(folder: Path, archive: Path) -> None:
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(folder, folder.name)


def build(platform: str, ref: str | None, out: Path) -> Path:
    if ref is None:
        commit, date = _git("rev-parse", "--short", "HEAD") + "+modifs", "non commité"
    else:
        commit = _git("rev-parse", "--short", ref)
        date = _git("log", "-1", "--format=%cs", ref)
    with tempfile.TemporaryDirectory() as tmp:
        staging = Path(tmp)
        export_tree(staging / "repo", ref, (*APP_PATHS, f"packaging/{platform}"))
        version = read_version(staging / "repo/src/orapheo/__init__.py")
        name = f"Orapheo-{version}-{commit}"
        folder = staging / name
        (staging / "repo/packaging" / platform).rename(folder)
        app = folder / "orapheo"
        app.mkdir()
        for relative in APP_PATHS:
            if (staging / "repo" / relative).exists():
                (staging / "repo" / relative).rename(app / relative)
        write_constraints(app)
        (app / "src/orapheo/_build.py").write_text(
            build_module(commit, date if ref is not None else ""), encoding="utf-8"
        )
        prepare_packaging(folder, platform, f"{version} (commit {commit}, {date})")
        out.mkdir(parents=True, exist_ok=True)
        if platform == "windows":
            archive = out / f"{name}-windows.zip"
            _zip(folder, archive)
        else:
            archive = out / f"{name}-linux.tar.gz"
            _tar(folder, archive)
    return archive


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Archives des bêta-testeurs.")
    parser.add_argument("--commit", default="HEAD", help="commit à archiver (défaut : HEAD)")
    parser.add_argument("--worktree", action="store_true", help="les fichiers actuels, même non commités")
    parser.add_argument("--platform", choices=(*PLATFORMS, "all"), default="all")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help=f"dossier de sortie ({DEFAULT_OUT})")
    args = parser.parse_args(argv)
    ref = None if args.worktree else args.commit
    if ref is not None and _git("status", "--porcelain", "--", *APP_PATHS, "packaging"):
        print(f"Attention : des modifications non commitées ne sont pas dans l'archive ({ref}).")
    for platform in PLATFORMS if args.platform == "all" else (args.platform,):
        print(build(platform, ref, args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
