"""LibreOffice's own tool server: the Nelson MCP extension, installed in the user's profile.

Nelson (github.com/quazardous/nelson-mcp, MPL-2.0) runs inside LibreOffice and serves its
tools at ``http://localhost:8766/mcp`` while LibreOffice runs (probed on 15 December 2026,
version 0.15.2). Without a token it accepts any program of the session: the assistant writes
one in LibreOffice's profile, and reads it from there (also when the user installed Nelson and
set a token themselves).

Installing (the user's go, « Applications pilotées »): the version we tried is downloaded from its
releases on GitHub, checked against its SHA-256, added by LibreOffice's ``unopkg``, then its
settings written in the profile's ``registrymodifications.xcu``: the token, and the name its
tracked changes are signed with (« Assistant vocal », not the user's). Both need LibreOffice
closed: ``unopkg`` refuses a profile in use, and LibreOffice writes that file over when it quits.
Nothing of the user's settings is changed but these two, and only when not set already.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape, unescape

from orapheo import appdirs
from orapheo.translations import tr

log = logging.getLogger(__name__)

VERSION = "0.15.2"
OXT = f"nelson-{VERSION}.oxt"
DOWNLOAD = f"https://github.com/quazardous/nelson-mcp/releases/download/v{VERSION}/{OXT}"
SHA256 = "7120cb7262f669dbaa0ab57b5fa6a8dcefe63bdabacbb2f6089527eaa71d16df"
DEFAULT_PORT = 8766
AUTHOR = "Assistant vocal"  # signs the assistant's tracked changes
HTTP = "/org.nelson.http.http/http"
WRITER = "/org.nelson.writer.writer/writer"
FLATPAK = "org.libreoffice.LibreOffice"
PROCESSES = {"soffice.bin", "soffice.exe", "soffice", "oosplash", "oosplash.exe"}  # oosplash: starting
DOWNLOAD_TIMEOUT_S = 60
UNOPKG_TIMEOUT_S = 120
CLOSED_FIRST = (
    "LibreOffice est ouvert : quittez-le (toutes ses fenêtres, et son démarrage rapide s'il est "
    "dans la barre des tâches), puis recommencez. L'extension s'installe et son jeton s'écrit "
    "LibreOffice fermé."
)


def profile_candidates(home: Path | None = None) -> list[Path]:
    """Where LibreOffice keeps the user's profile (``…/4/user``), by the way it is installed."""
    home = home or Path.home()
    if sys.platform == "win32":
        return [Path(os.environ.get("APPDATA", home / "AppData" / "Roaming")) / "LibreOffice" / "4" / "user"]
    if sys.platform == "darwin":
        return [home / "Library" / "Application Support" / "LibreOffice" / "4" / "user"]
    config = Path(os.environ.get("XDG_CONFIG_HOME", home / ".config"))
    return [
        config / "libreoffice" / "4" / "user",
        home / ".var" / "app" / FLATPAK / "config" / "libreoffice" / "4" / "user",
    ]


def profile(home: Path | None = None) -> Path | None:
    """The user's LibreOffice profile, once LibreOffice was started (it writes its settings
    file at the first start); None before."""
    return next((p for p in profile_candidates(home) if (p / "registrymodifications.xcu").is_file()), None)


def installed_version(user: Path) -> str | None:
    """The version of Nelson installed in this profile, or None."""
    cache = user / "uno_packages" / "cache"
    try:
        registered = (
            cache
            / "registry"
            / "com.sun.star.comp.deployment.bundle.PackageRegistryBackend"
            / "backenddb.xml"
        ).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for oxt in sorted((cache / "uno_packages").glob("*/nelson-*.oxt")):
        if oxt.name in registered:  # removed by the extension manager: no longer listed
            return oxt.name.removeprefix("nelson-").removesuffix(".oxt")
    return None


def _item(path: str, prop: str) -> re.Pattern[str]:
    return re.compile(
        rf'<item oor:path="{re.escape(path)}"><prop oor:name="{re.escape(prop)}"[^>]*>'
        r"(?:<value[^>]*>(.*?)</value>|<value[^>]*/>)?</prop></item>\s*",
        re.DOTALL,
    )


def setting(user: Path, path: str, prop: str) -> str | None:
    """A value of the profile's settings, as LibreOffice wrote it; None when not set."""
    try:
        text = (user / "registrymodifications.xcu").read_text(encoding="utf-8")
    except OSError:
        return None
    found = _item(path, prop).findall(text)
    return unescape(found[-1]) if found else None  # the last one counts


def write_settings(user: Path, values: dict[tuple[str, str], str]) -> None:
    """Settings written in the profile (LibreOffice closed), each replacing its former value;
    the former file kept in the assistant's state folder."""
    xcu = user / "registrymodifications.xcu"
    text = xcu.read_text(encoding="utf-8")
    if "</oor:items>" not in text:
        raise RuntimeError(f"fichier de réglages de LibreOffice illisible : {xcu}")
    kept = appdirs.state_dir() / "libreoffice" / "registrymodifications.xcu"
    kept.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(xcu, kept)
    for (path, prop), value in values.items():
        text = _item(path, prop).sub("", text)
        item = (
            f'<item oor:path="{path}"><prop oor:name="{prop}" oor:op="fuse">'
            f"<value>{escape(value)}</value></prop></item>\n"
        )
        text = text.replace("</oor:items>", item + "</oor:items>")
    tmp = xcu.with_name(xcu.name + ".orapheo-tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, xcu)


@dataclass
class State:
    profile: Path | None
    version: str | None  # of the extension installed
    token: str
    port: int

    @property
    def url(self) -> str:
        return f"http://localhost:{self.port}/mcp"


def state(home: Path | None = None) -> State:
    user = profile(home)
    if user is None:
        return State(None, None, "", DEFAULT_PORT)
    port = setting(user, HTTP, "port") or ""
    return State(
        user,
        installed_version(user),
        setting(user, HTTP, "auth_token") or "",
        int(port) if port.isdigit() else DEFAULT_PORT,
    )


def running() -> bool:
    """LibreOffice runs (any window, or its quick starter)."""
    import psutil

    for process in psutil.process_iter(["name"]):
        if (process.info.get("name") or "").lower() in PROCESSES:
            return True
    return False


def open_kinds(text: str) -> set[str]:
    """The kinds of the documents open (« writer », « calc », « impress »…), from what Nelson's
    doc_list_open answers."""
    documents = json.loads(text).get("documents") or []
    return {str(d["doc_type"]) for d in documents if isinstance(d, dict) and d.get("doc_type")}


def unopkg(user: Path) -> list[str]:
    """LibreOffice's extension installer, for the LibreOffice owning this profile."""
    if FLATPAK in user.parts:
        if shutil.which("flatpak") is None:
            raise RuntimeError("flatpak introuvable (LibreOffice installé en Flatpak)")
        return ["flatpak", "run", "--command=unopkg", FLATPAK]
    if found := shutil.which("unopkg"):
        return [found]
    places = []
    if soffice := shutil.which("soffice"):
        places.append(Path(os.path.realpath(soffice)).parent)
    if sys.platform == "win32":
        for base in (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)")):
            if base:
                places.append(Path(base) / "LibreOffice" / "program")
    for place in places:
        for name in ("unopkg.com", "unopkg.exe", "unopkg"):
            if (place / name).is_file():
                return [str(place / name)]
    raise RuntimeError("unopkg, l'installateur d'extensions de LibreOffice, est introuvable")


def profile_arg(user: Path) -> list[str]:
    """The profile ``unopkg`` installs in: the one read here, never another by default (but in
    Flatpak, whose own paths are not ours)."""
    return [] if FLATPAK in user.parts else [f"-env:UserInstallation={user.parent.as_uri()}"]


def fetch(folder: Path | None = None) -> Path:
    """The extension's file, downloaded once (the version tried, checked)."""
    folder = folder or appdirs.cache_dir() / "connectors"
    path = folder / OXT
    if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == SHA256:
        return path
    import httpx

    try:
        response = httpx.get(DOWNLOAD, follow_redirects=True, timeout=DOWNLOAD_TIMEOUT_S)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise RuntimeError(f"téléchargement impossible ({DOWNLOAD}) : {exc}") from exc
    if hashlib.sha256(response.content).hexdigest() != SHA256:
        raise RuntimeError(f"le fichier téléchargé n'est pas celui essayé ({DOWNLOAD}) : rien d'installé")
    folder.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    tmp.write_bytes(response.content)
    os.replace(tmp, path)
    return path


def install(home: Path | None = None) -> str:
    """Nelson installed in the user's LibreOffice and its settings written (LibreOffice
    closed): what was done. RuntimeError when it could not be."""
    user = profile(home)
    if user is None:
        raise RuntimeError("LibreOffice n'a encore jamais été lancé : lancez-le une fois, puis quittez-le")
    if running():
        raise RuntimeError(CLOSED_FIRST)
    done = []
    if installed_version(user) is None:
        from orapheo.mcp_servers._common import without_own_python

        oxt = fetch()
        try:
            result = subprocess.run(
                [*unopkg(user), "add", *profile_arg(user), str(oxt)],
                capture_output=True,
                text=True,
                timeout=UNOPKG_TIMEOUT_S,
                stdin=subprocess.DEVNULL,
                env=without_own_python(dict(os.environ)),  # else: « std::bad_alloc »
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"installation de l'extension impossible : {exc}") from exc
        if result.returncode != 0 or installed_version(user) is None:
            said = (result.stderr or result.stdout).strip()
            raise RuntimeError(f"installation de l'extension refusée par LibreOffice : {said[-400:]}")
        done.append(f"extension Nelson {VERSION} installée")
    values = {}
    if not setting(user, HTTP, "auth_token"):
        values[(HTTP, "auth_token")] = secrets.token_urlsafe(24)
        done.append("jeton d'accès écrit")
    if not setting(user, WRITER, "change_author"):
        values[(WRITER, "change_author")] = AUTHOR
        done.append(f"modifications signées « {AUTHOR} »")
    if values:
        write_settings(user, values)
    log.info("LibreOffice's tool server set up (%s): %s", user, ", ".join(done) or "nothing to do")
    return ", ".join(done) or "déjà en place"


def plugin_state(home: Path | None = None) -> tuple[bool, str]:
    """(ready, what is said of the extension in the user's LibreOffice)."""
    found = state(home)
    if found.profile is None:
        return False, tr("LibreOffice n'a encore jamais été lancé : lancez-le une fois, puis quittez-le")
    if found.version is None:
        return False, tr("extension Nelson pas encore installée dans LibreOffice")
    if not found.token:
        return False, tr("extension Nelson installée, sans jeton d'accès : à régler, LibreOffice fermé")
    return True, tr("extension Nelson {version} installée dans LibreOffice").format(version=found.version)
