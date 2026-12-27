"""New versions: the latest GitHub release of Orapheo, compared with the running one.

Published by ``scripts/release.py``: a release ``vX.Y.Z`` carries the archives of every system
and its notes (``releases.py``). The tray looks for it every 12 hours (``[update] check``) and
asks the user before installing; the state (last look, version set aside, version already
announced) is kept in ``update.json`` beside the action journal.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from orapheo.appdirs import replace_file, state_dir
from orapheo.releases import is_newer, needs_system_step, notes_for, parse_version
from orapheo.version import build_info

log = logging.getLogger(__name__)

REPOSITORY = "oravard/orapheo"
LATEST_URL = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
CHECK_INTERVAL_S = 12 * 3600
TIMEOUT_S = 15.0
ARCHIVE_SUFFIX = {"linux": "-linux.tar.gz", "win32": "-windows.zip"}


class UpdateError(Exception):
    """GitHub not reached or its answer not understood (said to the user on a manual look)."""


@dataclass(frozen=True)
class Asset:
    name: str
    url: str  # browser_download_url
    size: int
    sha256: str = ""  # GitHub's digest of the file, when given


@dataclass(frozen=True)
class Release:
    version: str  # "0.2.0"
    page: str  # the release on github.com
    body: str  # its notes, every language
    archive: Asset | None  # for this system
    checksums: Asset | None  # SHA256SUMS

    def notes(self, language: str) -> str:
        return notes_for(self.body, language)

    @property
    def system_step(self) -> bool:
        return needs_system_step(self.body)


def _asset(entry: dict) -> Asset:
    digest = entry.get("digest") or ""
    return Asset(
        entry.get("name", ""),
        entry.get("browser_download_url", ""),
        int(entry.get("size") or 0),
        digest.removeprefix("sha256:") if digest.startswith("sha256:") else "",
    )


def parse_release(data: dict, platform: str = sys.platform) -> Release | None:
    """The answer of ``releases/latest``; None for a tag that is not a version number."""
    tag = str(data.get("tag_name") or "")
    if data.get("draft") or data.get("prerelease") or not parse_version(tag):
        return None
    assets = [_asset(entry) for entry in data.get("assets") or [] if isinstance(entry, dict)]
    suffix = ARCHIVE_SUFFIX.get(platform, ARCHIVE_SUFFIX["linux"])
    archive = next((asset for asset in assets if asset.name.endswith(suffix)), None)
    checksums = next((asset for asset in assets if asset.name == "SHA256SUMS"), None)
    return Release(
        tag.removeprefix("v"),
        str(data.get("html_url") or ""),
        str(data.get("body") or ""),
        archive,
        checksums,
    )


def fetch_latest(client=None) -> Release | None:
    """The latest release (None: none published yet). Raises UpdateError."""
    import httpx

    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"Orapheo/{build_info().version}",  # nothing about the user
        "X-GitHub-Api-Version": "2022-11-28",
    }
    try:
        if client is None:
            with httpx.Client(timeout=TIMEOUT_S, follow_redirects=True) as own:
                response = own.get(LATEST_URL, headers=headers)
        else:
            response = client.get(LATEST_URL, headers=headers)
    except httpx.HTTPError as exc:
        raise UpdateError(str(exc) or type(exc).__name__) from exc
    if response.status_code == 404:  # no release yet (pre-releases are not « latest »)
        return None
    if response.status_code != 200:
        raise UpdateError(f"GitHub : HTTP {response.status_code}")
    try:
        return parse_release(response.json())
    except (ValueError, TypeError, AttributeError) as exc:
        raise UpdateError(f"réponse de GitHub incomprise : {exc}") from exc


def newer(release: Release | None, current: str | None = None) -> Release | None:
    """``release`` when it is newer than the running version and has an archive for this system."""
    current = current or build_info().version
    if release is None or release.archive is None or not is_newer(release.version, current):
        return None
    return release


# --- what is remembered -------------------------------------------------------------------


@dataclass
class UpdateState:
    last_check: float = 0.0  # time of the last look that reached GitHub
    skipped: str = ""  # « Ignorer cette version »
    announced: str = ""  # the version already notified (once per version)
    latest: dict = field(default_factory=dict)  # the newer release found, shown after a restart
    installing: str = ""  # the version handed to the installer (update_install.py), until it starts

    def due(self, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        return not (0 <= now - self.last_check < CHECK_INTERVAL_S)  # a clock set back: look again


def state_path() -> Path:
    return state_dir() / "update.json"


def load_state(path: Path | None = None) -> UpdateState:
    path = path or state_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        known = UpdateState.__dataclass_fields__
        return UpdateState(**{key: value for key, value in data.items() if key in known})
    except FileNotFoundError:
        return UpdateState()
    except (OSError, ValueError, TypeError):
        log.warning("Update state unreadable, started again: %s", path)
        return UpdateState()


def save_state(state: UpdateState, path: Path | None = None) -> None:
    path = path or state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(state), ensure_ascii=False, indent=1), encoding="utf-8")
        replace_file(tmp, path)
    except OSError:
        log.exception("Update state not saved")


def release_to_dict(release: Release) -> dict:
    return asdict(release)


def release_from_dict(data: dict) -> Release | None:
    try:
        archive = Asset(**data["archive"]) if data.get("archive") else None
        checksums = Asset(**data["checksums"]) if data.get("checksums") else None
        return Release(data["version"], data["page"], data["body"], archive, checksums)
    except (KeyError, TypeError):
        return None


def automatic_checks_allowed() -> bool:
    """Not from the repository (``uv run``: updated by git), nor in the test suite, nor in a trial
    of the guide (scripts/try_wizard.py)."""
    away = "PYTEST_CURRENT_TEST" in os.environ or "ORAPHEO_WIZARD_TRIAL" in os.environ
    return not build_info().from_checkout and not away
