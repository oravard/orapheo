import subprocess
import sys
from pathlib import Path

import pytest

from orapheo import releases
from orapheo.releases import SYSTEM_STEP_MARK

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import release  # noqa: E402

NOTES = """## Français

- La version est affichée dans les réglages.

## English

- The version is shown in the settings.
"""


@pytest.mark.parametrize(
    ("text", "parsed"),
    [("0.2.1", (0, 2, 1)), ("v1.10.0", (1, 10, 0)), ("v0.1.0-11019ae", None), ("0.2", None), ("", None)],
)
def test_parse_version(text, parsed):
    assert releases.parse_version(text) == parsed


def test_bump():
    assert releases.bump("0.1.9", "patch") == "0.1.10"
    assert releases.bump("0.1.9", "minor") == "0.2.0"
    assert releases.bump("0.1.9", "major") == "1.0.0"


def test_is_newer():
    assert releases.is_newer("0.10.0", "0.9.3")
    assert not releases.is_newer("0.1.0", "0.1.0")
    assert not releases.is_newer("v0.1.0-11019ae", "0.0.1")


def test_notes_by_language():
    body = NOTES + f"\n{SYSTEM_STEP_MARK}\n"
    assert releases.notes_for(body, "fr") == "- La version est affichée dans les réglages."
    assert releases.notes_for(body, "en") == "- The version is shown in the settings."
    assert releases.notes_for(body, "nl") == "- The version is shown in the settings."
    assert releases.notes_for("Just text", "fr") == "Just text"
    assert releases.needs_system_step(body) and not releases.needs_system_step(NOTES)


def test_previous_tag_skips_beta_tags():
    assert release.previous_tag(["v0.1.0", "v0.1.0-11019ae", "v0.10.0", "v0.9.0", "x"]) == "v0.10.0"
    assert release.previous_tag(["v0.1.0-11019ae"]) is None


def test_set_version():
    text = '"""Doc."""\n\n__version__ = "0.1.0"\n'
    assert release.set_version(text, "0.2.0") == '"""Doc."""\n\n__version__ = "0.2.0"\n'
    with pytest.raises(release.Stop):
        release.set_version("x = 1\n", "0.2.0")


def test_draft_is_refused_until_written():
    text = release.draft("0.2.0", "v0.1.0", ["Show the version"])
    assert "Show the version" in text
    with pytest.raises(release.Stop, match="brouillon"):
        release.check_notes(text)
    with pytest.raises(release.Stop, match="English"):
        release.check_notes("## Français\n\n- Quelque chose.\n\n## English\n\n- \n")
    release.check_notes(NOTES)


def test_sha256sums(tmp_path):
    archive = tmp_path / "Orapheo-0.2.0-abc-linux.tar.gz"
    archive.write_bytes(b"abc")
    assert release.sha256sums([archive]) == (
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad  Orapheo-0.2.0-abc-linux.tar.gz\n"
    )


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=root, check=True, capture_output=True, text=True,
    ).stdout  # fmt: skip


def test_declined_release_undone(tmp_path, monkeypatch):
    """Publication declined: commit and tag undone, number back, notes kept."""
    remote, work = tmp_path / "remote.git", tmp_path / "work"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    _git(tmp_path, "clone", "-q", str(remote), str(work))
    init = work / "src/orapheo/__init__.py"
    init.parent.mkdir(parents=True)
    init.write_text('__version__ = "0.1.0"\n')
    _git(work, "checkout", "-q", "-b", "main")
    _git(work, "add", ".")
    _git(work, "commit", "-qm", "first")
    _git(work, "push", "-q", "origin", "main")
    (work / "release-notes").mkdir()
    (work / "release-notes/0.2.0.md").write_text(NOTES)

    monkeypatch.setattr(release, "ROOT", work)
    monkeypatch.setattr(release, "INIT", init)
    monkeypatch.setattr(release, "NOTES", work / "release-notes")
    monkeypatch.setattr(release, "OUT", tmp_path / "out")
    monkeypatch.setattr(release, "checks", lambda tag: None)
    monkeypatch.setattr(release.make_beta, "read_version", lambda path: "0.1.0")
    monkeypatch.setattr(release.make_beta, "build", lambda platform, ref, out: _archive(out, platform))
    monkeypatch.setattr(release, "confirm", lambda question: False)

    with pytest.raises(release.Stop, match="refusée"):
        release.release("minor", dry_run=False, yes=False, skip_tests=True, system_step=False)
    assert _git(work, "log", "--format=%s").split("\n")[0] == "first"
    assert _git(work, "tag", "--list") == ""
    assert init.read_text() == '__version__ = "0.1.0"\n'
    assert (work / "release-notes/0.2.0.md").read_text() == NOTES


def _archive(out: Path, platform: str) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"Orapheo-{platform}.tar.gz"
    path.write_bytes(platform.encode())
    return path


def test_missing_notes_writes_a_draft(tmp_path, monkeypatch):
    monkeypatch.setattr(release, "NOTES", tmp_path / "release-notes")
    monkeypatch.setattr(release, "ROOT", tmp_path)
    monkeypatch.setattr(release.make_beta, "read_version", lambda path: "0.1.0")
    monkeypatch.setattr(
        release, "git", lambda *args, check=True: "v0.1.0" if args[0] == "tag" else "Commit A"
    )
    assert release.release("patch", dry_run=False, yes=False, skip_tests=True, system_step=False) == 1
    text = (tmp_path / "release-notes/0.1.1.md").read_text()
    assert "Commit A" in text and "## Français" in text and "## English" in text
