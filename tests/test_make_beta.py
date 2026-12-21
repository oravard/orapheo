"""scripts/make_beta.py: the archives given to beta testers."""

import importlib.util
import shutil
import tarfile
import zipfile
from pathlib import Path

import pytest

from orapheo import __version__

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(
    not (ROOT / ".git").exists() or shutil.which("git") is None or shutil.which("uv") is None,
    reason="needs the git repository and uv (not in the copy on the Windows test machine)",
)


def _make_beta():
    spec = importlib.util.spec_from_file_location("make_beta", ROOT / "scripts" / "make_beta.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_windows_archive_is_ready_for_windows(tmp_path):
    archive = _make_beta().build("windows", None, tmp_path)
    assert archive.name.endswith("-windows.zip")
    with zipfile.ZipFile(archive) as z:
        names = z.namelist()
        top = names[0].split("/")[0]
        assert all(n.startswith(top + "/") for n in names)
        assert not [n for n in names if "__pycache__" in n or n.endswith(".pyc")]
        for name in ("Installer.cmd", "Desinstaller.cmd", "install.ps1", "LISEZMOI.txt", "VERSION.txt",
                     "orapheo/pyproject.toml", "orapheo/uv.lock",
                     "orapheo/src/orapheo/__main__.py"):  # fmt: skip
            assert f"{top}/{name}" in names
        script = z.read(f"{top}/install.ps1")
        notice = z.read(f"{top}/LISEZMOI.txt")
        launcher = z.read(f"{top}/Installer.cmd")
        constraints = z.read(f"{top}/orapheo/constraints.txt").decode()
    # Windows PowerShell 5.1 reads a script without byte order mark in the ANSI code page
    assert script.startswith(b"\xef\xbb\xbf") and notice.startswith(b"\xef\xbb\xbf")
    for data in (script, notice, launcher):
        assert data.count(b"\n") == data.count(b"\r\n") > 0
    assert launcher.isascii()
    text = notice.decode("utf-8-sig")
    assert "{version}" not in text and f"Orapheo {__version__} " in text.splitlines()[0]
    # the locked versions, for every system: « uv tool install » does not read uv.lock
    assert "comtypes==" in constraints and "sys_platform == 'win32'" in constraints
    assert "torch==" in constraints and "mcp==" in constraints


def test_the_linux_archive_keeps_its_installer_executable(tmp_path):
    archive = _make_beta().build("linux", None, tmp_path)
    with tarfile.open(archive) as tar:
        members = {m.name.split("/", 1)[1]: m for m in tar.getmembers() if "/" in m.name}
        assert members["install.sh"].mode & 0o111
        assert "orapheo/constraints.txt" in members
        script = tar.extractfile(members["install.sh"]).read()
    assert b"\r\n" not in script and b"--constraints constraints.txt" in script
