"""Files on Windows: usual folders, hidden files and junctions, the Recycle Bin, windows."""

import ctypes
import os
import subprocess
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from orapheo.mcp_servers import files
from orapheo.userdirs import is_hidden, user_dirs

windows_only = pytest.mark.skipif(os.name != "nt", reason="Windows shell")


def test_dot_names_are_hidden(tmp_path):
    (tmp_path / ".config").mkdir()
    (tmp_path / "Documents").mkdir()
    assert is_hidden(tmp_path / ".config") and not is_hidden(tmp_path / "Documents")
    with os.scandir(tmp_path) as entries:
        assert {e.name: is_hidden(e) for e in entries} == {".config": True, "Documents": False}


def hide(path: Path) -> None:
    FILE_ATTRIBUTE_HIDDEN = 0x2
    assert ctypes.windll.kernel32.SetFileAttributesW(str(path), FILE_ATTRIBUTE_HIDDEN)


@windows_only
def test_usual_folders_are_windows_own(monkeypatch, tmp_path):
    home = Path.home()
    folders = user_dirs(home)  # no user-dirs.dirs (XDG_CONFIG_HOME is a test folder)
    assert "DOCUMENTS" in folders and (home / folders["DOCUMENTS"]).is_dir()
    assert all(not Path(rel).is_absolute() for rel in folders.values())
    assert is_hidden(home / "AppData")  # marked hidden, no dot


@windows_only
def test_search_skips_hidden_folders_and_junctions(tmp_path):
    (tmp_path / "visible").mkdir()
    (tmp_path / "visible" / "rapport.txt").write_text("x", encoding="utf-8")
    (tmp_path / "secret").mkdir()
    (tmp_path / "secret" / "rapport-caché.txt").write_text("x", encoding="utf-8")
    hide(tmp_path / "secret")
    subprocess.run(["cmd", "/c", "mklink", "/J", str(tmp_path / "lien"), str(tmp_path / "visible")],
                   check=True, capture_output=True)  # fmt: skip
    found, cut = files.search(tmp_path, name="rapport")
    assert not cut and [f.path for f in found] == [tmp_path / "visible" / "rapport.txt"]


@windows_only
def test_hidden_files_are_neither_changed_nor_copied(tmp_path, monkeypatch):
    monkeypatch.setattr(files.Path, "home", lambda: tmp_path)
    (tmp_path / "AppData").mkdir()
    (tmp_path / "AppData" / "clé.txt").write_text("x", encoding="utf-8")
    hide(tmp_path / "AppData")
    with pytest.raises(ToolError, match="caché, non modifiable"):
        files.modifiable(tmp_path / "AppData" / "clé.txt", tmp_path)
    with pytest.raises(ToolError, match="caché, non copiable"):
        files.readable_source(tmp_path / "AppData" / "clé.txt", tmp_path)


@windows_only
def test_trash_on_windows(monkeypatch, tmp_path):
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    target = tmp_path / "orapheo-test-corbeille.txt"
    target.write_text("à jeter", encoding="utf-8")
    assert (
        files.trash_path("~/orapheo-test-corbeille.txt")
        == "Mis à la corbeille : ~/orapheo-test-corbeille.txt"
    )
    assert not target.exists()


@windows_only
def test_window_list_on_windows(monkeypatch):
    from orapheo.desktop import wayland

    monkeypatch.delenv(wayland.NO_DESKTOP_ENV)

    windows = wayland.list_windows()  # none over ssh (no desktop), the session's otherwise
    assert all(w.id.isdigit() for w in windows)
    assert sum(w.active for w in windows) <= 1
