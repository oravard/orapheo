"""Publish a version of Orapheo: number, commit, tag, archives and GitHub release.

    uv run python scripts/release.py minor            # 0.1.0 → 0.2.0 (also: patch, major)
    uv run python scripts/release.py patch --dry-run  # checks and summary, nothing changed

A release is a deliberate act, after the voice tests: the assistants of the users look for the
latest release on GitHub and offer to install it.

1. Without ``release-notes/<version>.md``, a draft is written (the commits since the previous
   release, as a reminder) and the script stops: write the notes, in French and in English,
   for the users (what changes for them, not how), remove the draft line, then run it again.
2. Checks: branch ``main``, nothing left uncommitted, not behind GitHub, tag still free, notes
   complete, ``gh`` connected; then the tests (``--skip-tests`` to skip them).
3. ``__version__`` raised, commit « Release X.Y.Z » (number and notes), tag ``vX.Y.Z``,
   archives of ``make_beta.py`` built from the tag, with ``SHA256SUMS``.
4. After confirmation (``--yes`` to skip the question): push of ``main`` and of the tag, then
   GitHub release « Orapheo X.Y.Z » with the notes and the archives. Declined, or a failure
   before the push: the commit and the tag are undone.

``--system-step``: the installation needs the system part of the installer (new system package,
udev rule…): the assistants then tell the user to run the installer instead of updating.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import make_beta  # noqa: E402

from orapheo.releases import (  # noqa: E402
    DRAFT_MARK,
    SECTIONS,
    SYSTEM_STEP_MARK,
    bump,
    parse_version,
    split_notes,
)

INIT = ROOT / "src/orapheo/__init__.py"
NOTES = ROOT / "release-notes"
OUT = make_beta.DEFAULT_OUT
REPOSITORY = "oravard/orapheo"


class Stop(Exception):
    """A check failed: the message says why, nothing was changed."""


def git(*args: str, check: bool = True) -> str:
    result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
    if check and result.returncode != 0:
        raise Stop(f"git {' '.join(args)} : {result.stderr.strip()}")
    return result.stdout.strip()


def previous_tag(tags: list[str]) -> str | None:
    """The highest ``vX.Y.Z`` tag (the beta tags such as ``v0.1.0-11019ae`` are not releases)."""
    releases = [tag for tag in tags if tag.startswith("v") and parse_version(tag)]
    return max(releases, key=lambda tag: parse_version(tag), default=None)


def set_version(text: str, version: str) -> str:
    new, count = re.subn(r'^__version__ = "[^"]+"', f'__version__ = "{version}"', text, flags=re.MULTILINE)
    if count != 1:
        raise Stop("__version__ introuvable dans src/orapheo/__init__.py")
    return new


def draft(version: str, since: str | None, subjects: list[str]) -> str:
    listed = "\n".join(f"     - {subject}" for subject in subjects) or "     (aucun)"
    return (
        f"{DRAFT_MARK} notes de la version {version}, à écrire pour les utilisateurs (ce qui change"
        f" pour eux), en français puis en anglais ; supprimer ce commentaire ensuite.\n"
        f"     Commits depuis {since or 'le début'} :\n{listed}\n-->\n\n"
        "## Français\n\n- \n\n## English\n\n- \n"
    )


def check_notes(text: str) -> None:
    if DRAFT_MARK in text:
        raise Stop("les notes sont encore un brouillon (commentaire « draft » à supprimer)")
    sections = split_notes(text)
    for language, title in SECTIONS.items():
        if len(sections.get(language, "").strip(" -\n")) < 3:
            raise Stop(f"section « ## {title} » absente ou vide dans les notes")


def sha256sums(paths: list[Path]) -> str:
    return "".join(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n" for path in paths)


def checks(tag: str) -> None:
    if git("rev-parse", "--abbrev-ref", "HEAD") != "main":
        raise Stop("pas sur la branche main")
    if git("status", "--porcelain", "--untracked-files=no"):
        raise Stop("des modifications ne sont pas commitées")
    git("fetch", "--quiet", "--tags", "origin")
    if git("rev-list", "--count", "HEAD..origin/main") != "0":
        raise Stop("main est en retard sur GitHub (git pull d'abord)")
    if git("tag", "--list", tag):
        raise Stop(f"le tag {tag} existe déjà")
    if subprocess.run(["gh", "auth", "status"], capture_output=True).returncode != 0:
        raise Stop("gh n'est pas connecté à GitHub (gh auth login)")


def run_tests() -> None:
    print("Tests…")
    if subprocess.run(["uv", "run", "pytest", "-q", "-x"], cwd=ROOT).returncode != 0:
        raise Stop("des tests échouent")


def confirm(question: str) -> bool:
    try:
        return input(f"{question} [o/N] ").strip().lower() in ("o", "oui", "y", "yes")
    except EOFError:
        return False


def release(part: str, *, dry_run: bool, yes: bool, skip_tests: bool, system_step: bool) -> int:
    current = make_beta.read_version(INIT)
    version = bump(current, part)
    tag = f"v{version}"
    since = previous_tag(git("tag", "--list").split())
    subjects = git("log", "--format=%s", f"{since}..HEAD" if since else "HEAD").splitlines()
    notes_file = NOTES / f"{version}.md"
    print(f"Version {current} → {version} ; {len(subjects)} commit(s) depuis {since or 'le début'}.")

    if not notes_file.exists():
        if dry_run:
            print(f"Notes à écrire : {notes_file.relative_to(ROOT)} (pas de brouillon en --dry-run).")
            return 1
        NOTES.mkdir(exist_ok=True)
        notes_file.write_text(draft(version, since, subjects), encoding="utf-8")
        print(f"Brouillon écrit : {notes_file.relative_to(ROOT)}. Rédiger les notes, puis relancer.")
        return 1
    notes = notes_file.read_text(encoding="utf-8")
    if system_step and SYSTEM_STEP_MARK not in notes:
        notes = notes.rstrip("\n") + f"\n\n{SYSTEM_STEP_MARK}\n"
        notes_file.write_text(notes, encoding="utf-8")
    check_notes(notes)
    changed = git("diff", "--name-only", since, "HEAD", "--", "packaging") if since else ""
    if changed and SYSTEM_STEP_MARK not in notes:
        print(f"Attention : l'installateur a changé depuis {since} ({', '.join(changed.split())}).")
        print("  S'il faut repasser par sa partie système (paquets, sudo) : relancer avec --system-step.")

    # The notes file is new: committed with the number, it must not block the check.
    checks(tag)
    if dry_run:
        print(f"--dry-run : rien n'a été modifié. Notes :\n\n{notes}")
        return 0
    if not skip_tests:
        run_tests()

    INIT.write_text(set_version(INIT.read_text(encoding="utf-8"), version), encoding="utf-8")
    git("add", str(INIT), str(notes_file))
    git("commit", "--quiet", "-m", f"Release {version}")
    git("tag", "-a", tag, "-m", f"Orapheo {version}")
    out = OUT / f"release-{version}"
    try:
        archives = [make_beta.build(platform, tag, out) for platform in make_beta.PLATFORMS]
        (out / "SHA256SUMS").write_text(sha256sums(archives), encoding="utf-8")
        print("\n".join(str(path) for path in archives))
        print(f"\nCommit et tag {tag} prêts ; à publier sur github.com/{REPOSITORY}.")
        if not (yes or confirm("Publier (push de main et du tag, puis release GitHub) ?")):
            raise Stop("publication refusée")
        git("push", "--atomic", "origin", "main", tag)
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)
        git("tag", "-d", tag, check=False)
        git("reset", "--quiet", "HEAD~1", check=False)  # not --hard: it would delete the notes file
        git("checkout", "--", str(INIT), check=False)
        print(f"Commit et tag {tag} défaits (notes gardées).")
        raise
    command = [
        "gh", "release", "create", tag, "--repo", REPOSITORY, "--verify-tag", "--latest",
        "--title", f"Orapheo {version}", "--notes-file", str(notes_file),
        *map(str, archives), str(out / "SHA256SUMS"),
    ]  # fmt: skip
    if subprocess.run(command, cwd=ROOT).returncode != 0:
        print("La release GitHub n'a pas pu être créée (main et le tag sont poussés). À relancer :")
        print("  " + " ".join(command))
        return 1
    print(f"Publié : https://github.com/{REPOSITORY}/releases/tag/{tag}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Publier une version d'Orapheo.")
    parser.add_argument("part", choices=("patch", "minor", "major"), help="partie du numéro à augmenter")
    parser.add_argument("--dry-run", action="store_true", help="vérifications et résumé seulement")
    parser.add_argument("--yes", action="store_true", help="publier sans poser la question")
    parser.add_argument("--skip-tests", action="store_true", help="ne pas lancer les tests")
    parser.add_argument(
        "--system-step",
        action="store_true",
        help="l'installation demande la partie système de l'installateur",
    )
    args = parser.parse_args(argv)
    try:
        return release(
            args.part,
            dry_run=args.dry_run,
            yes=args.yes,
            skip_tests=args.skip_tests,
            system_step=args.system_step,
        )
    except Stop as stop:
        print(f"Arrêt : {stop}.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
