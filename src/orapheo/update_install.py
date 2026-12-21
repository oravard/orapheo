"""Installing a new version found by ``update.py`` (Linux), once the user agreed.

1. The archive of the release is downloaded, checked against its SHA-256 (GitHub's digest of
   the file, else the release's ``SHA256SUMS``) and extracted in the cache.
2. Once the assistant is free (``ui/update.py``), a small script is started on its own and the
   assistant quits. The script waits for it to end, puts the installed version aside (a rename
   on the same disk: instant, whatever its size), installs the new one as ``install.sh`` does
   (``uv tool install`` with ``constraints.txt`` and the options of the current installation,
   read in uv's receipt), then starts the assistant again with the same command line.
3. The new version writes ``update-ok`` once it runs (``confirm_started``); without it within
   two minutes, or when the installation fails, the script puts the previous version back,
   starts it, and leaves ``update-failed`` with the reason, said to the user at the start.

Not done (the window opens the release's page instead, ``install_problem``): on Windows (files
in use cannot be replaced), from the repository, with ``-v`` or from a terminal (the trace would
be lost), for a version that needs the system part of the installer, without uv's installation.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tomllib
from collections.abc import Callable
from pathlib import Path

from orapheo.appdirs import cache_dir, data_dir, state_dir
from orapheo.translations import N_, tr
from orapheo.update import TIMEOUT_S, Release, UpdateError
from orapheo.version import build_info

log = logging.getLogger(__name__)

# A trial of the rollback on a real computer: the assistant started with this variable naming its
# own version stops at once, as a broken version would (the previous one, started again by the
# script with the same environment, is not concerned).
TRIAL_FAILURE_ENV = "ORAPHEO_UPDATE_TRIAL_FAIL"


def trial_failure() -> bool:
    return os.environ.get(TRIAL_FAILURE_ENV, "") == build_info().version


TOOL_NAME = "orapheo"
PYTHON = "3.12"  # as install.sh
START_TIMEOUT_S = 120  # the new version must say it runs within this time
OK_FILE = "update-ok"
FAILED_FILE = "update-failed"


# --- may it be done here? -------------------------------------------------------------------


def _uv() -> str | None:
    found = shutil.which("uv")
    if found:
        return found
    local = Path.home() / ".local/bin/uv"  # install.sh's place, not always in the menu's PATH
    return str(local) if local.is_file() else None


def tool_dir(uv: str) -> Path | None:
    """uv's folder of the installed assistant, when it was installed by ``uv tool install``."""
    try:
        result = subprocess.run([uv, "tool", "dir"], capture_output=True, text=True, timeout=10, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    folder = Path(result.stdout.strip()) / TOOL_NAME
    return folder if (folder / "uv-receipt.toml").is_file() else None


def extras(receipt: Path) -> list[str]:
    """The options installed (``cuda``, ``tts``), from uv's receipt."""
    try:
        data = tomllib.loads(receipt.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    for requirement in data.get("tool", {}).get("requirements", []):
        if isinstance(requirement, dict) and requirement.get("name") == TOOL_NAME:
            return [
                str(extra)
                for extra in requirement.get("extras", [])
                if re.fullmatch(r"[a-z0-9_-]+", str(extra))
            ]
    return []


def verbose() -> bool:
    return logging.getLogger().getEffectiveLevel() <= logging.INFO


def from_terminal() -> bool:
    stream = sys.stderr
    try:
        return stream is not None and stream.isatty()
    except (ValueError, OSError):
        return False


def install_problem(release: Release) -> str:
    """Why the assistant cannot install ``release`` by itself ("" when it can)."""
    if sys.platform != "linux":
        return tr("Sur cet ordinateur, l'installation se fait encore par l'archive de la version.")
    if build_info().from_checkout:
        return tr("L'assistant tourne depuis le dépôt : le mettre à jour avec git pull.")
    if verbose() or from_terminal():
        return tr(
            "L'assistant a été lancé depuis un terminal (ou avec -v) : le relancer depuis le menu, "
            "ou installer la version par son archive."
        )
    if release.system_step:
        return tr("Cette version demande de relancer l'installateur (paquets du système).")
    if release.archive is None:
        return tr("Pas d'archive pour ce système dans cette version.")
    uv = _uv()
    if uv is None or tool_dir(uv) is None:
        return tr(
            "L'assistant n'a pas été installé par son installateur (uv) : "
            "installer la version par son archive."
        )
    return ""


# --- download -------------------------------------------------------------------------------


def _expected_sha256(release: Release, client) -> str:
    archive = release.archive
    assert archive is not None
    if archive.sha256:
        return archive.sha256.lower()
    if release.checksums is None:
        raise UpdateError(tr("archive sans empreinte : non vérifiable"))
    response = client.get(release.checksums.url)
    if response.status_code != 200:
        raise UpdateError(f"SHA256SUMS : HTTP {response.status_code}")
    for line in response.text.splitlines():
        digest, _, name = line.strip().partition("  ")
        if name == archive.name and re.fullmatch(r"[0-9a-fA-F]{64}", digest):
            return digest.lower()
    raise UpdateError(tr("archive absente de SHA256SUMS : non vérifiable"))


def download(
    release: Release,
    folder: Path,
    progress: Callable[[int, int], None] = lambda done, total: None,
    client=None,
) -> Path:
    """The archive of ``release`` in ``folder``, its SHA-256 checked. Raises UpdateError."""
    import httpx

    archive = release.archive
    if archive is None or not re.fullmatch(r"[A-Za-z0-9._+-]+", archive.name):
        raise UpdateError(tr("archive de la version introuvable"))
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / archive.name
    own = client is None
    client = client or httpx.Client(timeout=TIMEOUT_S, follow_redirects=True)
    try:
        expected = _expected_sha256(release, client)
        digest = hashlib.sha256()
        done = 0
        with client.stream("GET", archive.url) as response, path.open("wb") as out:
            if response.status_code != 200:
                raise UpdateError(f"{archive.name} : HTTP {response.status_code}")
            total = int(response.headers.get("Content-Length") or archive.size or 0)
            for chunk in response.iter_bytes():
                out.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                progress(done, total)
    except httpx.HTTPError as exc:
        path.unlink(missing_ok=True)
        raise UpdateError(str(exc) or type(exc).__name__) from exc
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    finally:
        if own:
            client.close()
    if digest.hexdigest() != expected:
        path.unlink(missing_ok=True)
        raise UpdateError(tr("empreinte de l'archive fausse : téléchargement abîmé ou modifié"))
    return path


def extract(archive: Path, folder: Path, version: str) -> Path:
    """The sources of the archive (``Orapheo-…/orapheo``: pyproject.toml, constraints.txt), checked
    to be ``version``."""
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    try:
        with tarfile.open(archive) as tar:
            tar.extractall(folder, filter="data")
    except (tarfile.TarError, OSError) as exc:
        raise UpdateError(tr("archive illisible : {error}").format(error=exc)) from exc
    sources = [path.parent for path in folder.glob("*/orapheo/pyproject.toml")]
    if len(sources) != 1 or not (sources[0] / "constraints.txt").is_file():
        raise UpdateError(tr("archive inattendue (sources introuvables)"))
    init = sources[0] / "src/orapheo/__init__.py"
    found = re.search(r'^__version__ = "([^"]+)"', init.read_text(encoding="utf-8"), re.MULTILINE)
    if not found or found[1] != version:
        raise UpdateError(tr("l'archive n'est pas la version {version}").format(version=version))
    return sources[0]


def prepare(
    release: Release, progress: Callable[[int, int], None] = lambda done, total: None, client=None
) -> Path:
    """Download, check and extract: the sources ready to install."""
    folder = updates_dir() / release.version
    archive = download(release, folder, progress, client)
    return extract(archive, folder / "src", release.version)


def updates_dir() -> Path:
    return cache_dir() / "updates"


def clean_downloads(keep: str = "") -> None:
    """The archives of earlier updates (kept until the next start, for the script)."""
    folder = updates_dir()
    if not folder.is_dir():
        return
    for path in folder.iterdir():
        if path.name != keep:
            shutil.rmtree(path, ignore_errors=True)


# --- hand over ------------------------------------------------------------------------------

SCRIPT = r"""#!/bin/bash
# Written by Orapheo (update_install.py): installs version {version} once the assistant has quit.
set -u
OLD_PID={pid}
TOOL={tool}
BACKUP={backup}
SRC={src}
UV={uv}
EXTRAS={extras}
VERSION={version_quoted}
OK={ok}
FAILED={failed}
START_LOG={start_log}
mkdir -p {log_dir}
exec >>{log} 2>&1 </dev/null
cd {workdir} 2>/dev/null || cd ~
: >"$START_LOG"
echo "== $(date '+%F %T') : installation de Orapheo $VERSION"

# The output of the assistant started (kept: what it says before stopping tells why)
launch() {{
    echo "== $(date '+%F %T') : $*" >>"$START_LOG"
    setsid "$@" >>"$START_LOG" 2>&1 </dev/null &
    NEW_PID=$!
}}
stopped() {{
    wait "$NEW_PID"
    echo "arrêt au démarrage (code $?), fin de sa sortie :"
    tail -n 30 "$START_LOG" | sed 's/^/    /'
    rollback start-exit
}}
rollback() {{
    echo "échec ($1) : version précédente remise"
    rm -rf "$TOOL"
    mv "$BACKUP" "$TOOL"
    printf '%s\n%s\n' "$VERSION" "$1" >"$FAILED"
    launch {command}
    exit 1
}}

for _ in $(seq 1 120); do kill -0 "$OLD_PID" 2>/dev/null || break; sleep 0.5; done
if kill -0 "$OLD_PID" 2>/dev/null; then kill "$OLD_PID"; sleep 3; fi
rm -rf "$BACKUP" "$OK" "$FAILED"
mkdir -p "$(dirname "$BACKUP")"
mv "$TOOL" "$BACKUP" || {{ echo "installation actuelle non déplacée"; launch {command}; exit 1; }}
[[ -d "$SRC" ]] || rollback sources
# In a subshell: the assistant is started again from its own folder, not from the sources (deleted
# at the next start, and a command given from its folder would not be found)
(cd "$SRC" && "$UV" tool install --force --managed-python --python {python} --constraints constraints.txt \
    ".[$EXTRAS]") || rollback install
launch {command}
for _ in $(seq 1 {wait_half_seconds}); do
    if [[ -f "$OK" ]] && [[ "$(head -n1 "$OK")" == "$VERSION" ]]; then
        rm -rf "$BACKUP"
        echo "Orapheo $VERSION démarré"
        exit 0
    fi
    kill -0 "$NEW_PID" 2>/dev/null || stopped
    sleep 0.5
done
kill "$NEW_PID" 2>/dev/null
sleep 3
rollback start-timeout
"""


def script(
    *,
    version: str,
    pid: int,
    tool: Path,
    src: Path,
    uv: str,
    extras: list[str],
    command: list[str],
    workdir: str | None = None,
) -> str:
    q = shlex.quote
    folder = state_dir()
    return SCRIPT.format(
        version=re.sub(r"[^0-9.]", "", version),
        version_quoted=q(version),
        pid=int(pid),
        tool=q(str(tool)),
        backup=q(str(data_dir() / "previous-install")),  # same disk as uv's folder: a rename
        src=q(str(src)),
        uv=q(uv),
        extras=q(",".join(extras)),
        ok=q(str(folder / OK_FILE)),
        failed=q(str(folder / FAILED_FILE)),
        log=q(str(folder / "update.log")),
        start_log=q(str(folder / "update-start.log")),
        log_dir=q(str(folder)),
        command=" ".join(q(part) for part in command),
        workdir=q(workdir or os.getcwd()),  # the assistant's own
        python=q(PYTHON),
        wait_half_seconds=START_TIMEOUT_S * 2,
        timeout=START_TIMEOUT_S,
    )


def relaunch_command() -> list[str]:
    """The command line of the running assistant (``…/bin/orapheo tray``), to start it again."""
    program = sys.argv[0]
    # « ./orapheo », « .local/bin/orapheo » from its folder; else a name found in PATH
    program = os.path.abspath(program) if os.sep in program else shutil.which(program) or program
    return [program, *sys.argv[1:]]


def hand_over(release: Release, src: Path) -> None:
    """Start the installing script, on its own (it outlives the assistant, which must quit now)."""
    uv = _uv()
    tool = tool_dir(uv) if uv else None
    if uv is None or tool is None:
        raise UpdateError(tr("installation par uv introuvable"))
    text = script(
        version=release.version,
        pid=os.getpid(),
        tool=tool,
        src=src,
        uv=uv,
        extras=extras(tool / "uv-receipt.toml"),
        command=relaunch_command(),
    )
    path = updates_dir() / release.version / "install-update.sh"
    path.write_text(text, encoding="utf-8")
    path.chmod(0o700)
    state_dir().mkdir(parents=True, exist_ok=True)
    data_dir().mkdir(parents=True, exist_ok=True)
    subprocess.Popen(
        ["/bin/bash", str(path)],
        start_new_session=True,  # not stopped with the assistant
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )


# --- after the restart ----------------------------------------------------------------------


def confirm_started(version: str) -> None:
    """Tell the installing script that this version runs (it then forgets the previous one)."""
    try:
        state_dir().mkdir(parents=True, exist_ok=True)
        (state_dir() / OK_FILE).write_text(version + "\n", encoding="utf-8")
    except OSError:
        log.exception("Update start not confirmed")


FAILURES = {  # the script's reasons, said to the user
    "install": N_("installation impossible"),
    "sources": N_("sources absentes"),
    "start-exit": N_("arrêt au démarrage"),
    "start-timeout": N_("pas de démarrage en deux minutes"),
}


def take_failure() -> tuple[str, str] | None:
    """(version, reason in the user's language) of an update that failed and was undone, said once."""
    path = state_dir() / FAILED_FILE
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        path.unlink()
    except OSError:
        return None
    if not lines:
        return None
    reason = lines[1] if len(lines) > 1 else ""
    return lines[0], tr(FAILURES[reason]) if reason in FAILURES else reason
