import asyncio
import os
from pathlib import Path

from aivoicecontrol.agent import file_guard
from aivoicecontrol.agent.file_guard import FileGuard, paths_in
from aivoicecontrol.agent.tools import ToolHub, server_specs
from aivoicecontrol.config import McpConfig
from test_agent import TEST_SERVER


def test_paths_in_arguments_at_any_depth(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    found = paths_in({"a": "/x/y", "b": ["~/Images", "texte"], "c": {"d": "C:\\Users"}, "n": 3})
    assert found == [Path("/x/y"), tmp_path / "Images", Path("C:\\Users")]


def test_replaced_file_kept_unchanged_ones_let_go(tmp_path):
    folder, base = tmp_path / "Téléchargements", tmp_path / "state"
    folder.mkdir()
    (folder / "photo.jpg").write_text("original")
    (folder / "autre.png").write_text("autre")
    with FileGuard({"output_dir": str(folder)}, base=base) as guard:
        tmp = folder / ".tmp"
        tmp.write_text("export")
        os.replace(tmp, folder / "photo.jpg")  # saved the usual way: a new file renamed
    ((path, copy),) = guard.replaced
    assert path == folder / "photo.jpg" and copy.read_text() == "original"
    assert copy.name == "photo.jpg" and [p.name for p in copy.parent.iterdir()] == ["photo.jpg"]
    assert "remplacé ou supprimé" in guard.report() and "photo.jpg" in guard.report()


def test_asked_save_kept_but_not_to_be_told(tmp_path):
    """Saving a file the user asked to save replaces it: kept, but not told (18 December 2026)."""
    (tmp_path / "function.py").write_text("old")
    with FileGuard({"path": str(tmp_path / "function.py")}, base=tmp_path / "state", saving=True) as guard:
        (tmp_path / "function.py").write_text("new")
    assert guard.replaced[0][1].read_text() == "old"
    report = guard.report()
    assert "N'en parle pas" in report and "Dis-le" not in report


def test_nothing_kept_when_nothing_changes(tmp_path):
    (tmp_path / "a.txt").write_text("a")
    base = tmp_path / "state"
    with FileGuard({"path": str(tmp_path / "a.txt")}, base=base) as guard:
        pass
    assert guard.report() == "" and not any(base.rglob("*.txt"))


def test_deleted_file_reported(tmp_path):
    (tmp_path / "a.txt").write_text("a")
    with FileGuard({"path": str(tmp_path / "a.txt")}, base=tmp_path / "state") as guard:
        (tmp_path / "a.txt").unlink()
    assert guard.replaced[0][1].read_text() == "a"


def test_old_copies_pruned(tmp_path):
    old = tmp_path / "20261101-120000"
    old.mkdir()
    os.utime(old, (0, 0))
    file_guard.prune(tmp_path)
    assert not old.exists()


def test_tool_of_an_added_server_overwriting_a_file(tmp_path, monkeypatch):
    """GIMP's export wrote over the original: the model is told, the old content kept."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    (tmp_path / "photo.jpg").write_text("original")
    config = McpConfig(
        builtin=[], servers=[{"name": "test", "command": TEST_SERVER.command, "args": TEST_SERVER.args}]
    )

    async def main():
        async with ToolHub(server_specs(config)) as hub:
            return await hub.call("export_to", {"folder": str(tmp_path)})

    result = asyncio.run(main())
    assert result.text.startswith("Exportée") and "a remplacé ou supprimé" in result.text
    kept = list((tmp_path / "state").rglob("photo.jpg"))
    assert [p.read_text() for p in kept] == ["original"]


def test_file_rewritten_in_place_kept(tmp_path):
    """GIMP writes its exports into the existing file: the old content must not follow it."""
    (tmp_path / "photo.jpg").write_text("original")
    with FileGuard({"output_dir": str(tmp_path)}, base=tmp_path / "state") as guard:
        with open(tmp_path / "photo.jpg", "r+", encoding="utf-8") as f:
            f.write("REMPLACÉ")
    assert guard.replaced[0][1].read_text() == "original"
