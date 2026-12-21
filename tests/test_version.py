import subprocess
import sys
from pathlib import Path

import pytest

from orapheo import __version__, version
from orapheo.version import BuildInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import make_beta  # noqa: E402


@pytest.mark.parametrize(
    ("info", "label"),
    [
        (BuildInfo("0.2.0"), "0.2.0"),
        (BuildInfo("0.2.0", "7556568", "2026-12-21"), "0.2.0 (7556568)"),
        (BuildInfo("0.2.0", "7556568", from_checkout=True), "0.2.0 (dev 7556568)"),
        (BuildInfo("0.2.0", "7556568", modified=True, from_checkout=True), "0.2.0 (dev 7556568*)"),
    ],
)
def test_label(info, label):
    assert info.label() == label


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def test_from_checkout(tmp_path):
    package = tmp_path / "src" / "orapheo"
    package.mkdir(parents=True)
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    (package / "a.py").write_text("x = 1\n")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "-c", "user.name=t", "-c", "user.email=t@example.com", "add", ".")
    _git(tmp_path, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "first")
    info = version._from_checkout(package)
    assert info is not None and info.from_checkout and not info.modified
    assert info.version == __version__ and len(info.commit) >= 7 and len(info.date) == 10
    (package / "a.py").write_text("x = 2\n")
    assert version._from_checkout(package).modified
    (package / "a.py").write_text("x = 1\n")
    (tmp_path / "notes.txt").write_text("outside src, untracked\n")
    assert not version._from_checkout(package).modified


def test_installed_without_git(tmp_path):
    assert version._from_checkout(tmp_path / "site-packages" / "orapheo") is None


def test_build_file_written_by_make_beta(tmp_path, monkeypatch):
    (tmp_path / "orapheo_build_probe.py").write_text(make_beta.build_module("abc1234", "2026-12-21"))
    monkeypatch.syspath_prepend(str(tmp_path))
    probe = __import__("orapheo_build_probe")
    assert (probe.COMMIT, probe.DATE) == ("abc1234", "2026-12-21")


def test_one_place_for_the_number():
    """pyproject.toml reads the number in __init__.py; make_beta.py reads it there too."""
    assert 'dynamic = ["version"]' in (ROOT / "pyproject.toml").read_text()
    assert make_beta.read_version(ROOT / "src/orapheo/__init__.py") == __version__


def test_running_tree_label():
    assert version.version_label().startswith(__version__)
