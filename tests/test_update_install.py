import hashlib
import io
import os
import subprocess
import sys
import tarfile
import threading
import time
from pathlib import Path

import httpx
import pytest

from orapheo import update, update_install
from orapheo.appdirs import state_dir
from orapheo.releases import SYSTEM_STEP_MARK
from orapheo.update import Asset, Release, UpdateError
from orapheo.version import BuildInfo

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from orapheo.ui.update import Phase, Updater  # noqa: E402

BODY = "## Français\n\n- Nouveau.\n\n## English\n\n- New.\n"


def make_archive(version="0.2.0", init_version=None) -> bytes:
    files = {
        f"Orapheo-{version}-abc/install.sh": b"#!/bin/bash\n",
        f"Orapheo-{version}-abc/orapheo/pyproject.toml": b"[project]\n",
        f"Orapheo-{version}-abc/orapheo/constraints.txt": b"httpx==0.28.1\n",
        f"Orapheo-{version}-abc/orapheo/src/orapheo/__init__.py":
            f'__version__ = "{init_version or version}"\n'.encode(),
    }  # fmt: skip
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return data.getvalue()


def release(archive: bytes, *, digest=True, version="0.2.0", body=BODY) -> Release:
    sha = hashlib.sha256(archive).hexdigest()
    return Release(
        version,
        "https://page",
        body,
        Asset(
            f"Orapheo-{version}-abc-linux.tar.gz", "https://x/archive", len(archive), sha if digest else ""
        ),
        Asset("SHA256SUMS", "https://x/sums", 100),
    )


def client(archive: bytes, sums: str = "") -> httpx.Client:
    def handler(request):
        if request.url.path == "/archive":
            return httpx.Response(200, content=archive)
        if request.url.path == "/sums":
            return httpx.Response(200, text=sums)
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler))


# --- download and extraction ----------------------------------------------------------------


def test_prepare_with_github_digest():
    archive = make_archive()
    seen = []
    sources = update_install.prepare(
        release(archive), lambda done, total: seen.append((done, total)), client(archive)
    )
    assert (sources / "constraints.txt").is_file() and sources.name == "orapheo"
    assert seen[-1] == (len(archive), len(archive))
    assert sources.is_relative_to(update_install.updates_dir() / "0.2.0")


def test_prepare_with_checksums_file():
    archive = make_archive()
    sums = f"{'0' * 64}  other.zip\n{hashlib.sha256(archive).hexdigest()}  Orapheo-0.2.0-abc-linux.tar.gz\n"
    assert update_install.prepare(release(archive, digest=False), client=client(archive, sums)).is_dir()


def test_altered_archive_refused():
    archive = make_archive()
    with pytest.raises(UpdateError, match="empreinte"):
        update_install.prepare(release(archive), client=client(archive + b"x"))
    assert not list((update_install.updates_dir() / "0.2.0").glob("*.tar.gz"))  # not kept
    with pytest.raises(UpdateError, match="SHA256SUMS"):
        update_install.prepare(release(archive, digest=False), client=client(archive, "nothing\n"))


def test_archive_of_another_version_refused():
    archive = make_archive(init_version="0.1.9")
    with pytest.raises(UpdateError, match=r"pas la version 0\.2\.0"):
        update_install.prepare(release(archive), client=client(archive))


def test_extras_from_receipt(tmp_path):
    receipt = tmp_path / "uv-receipt.toml"
    receipt.write_text(
        '[tool]\nrequirements = [{ name = "orapheo", extras = ["cuda", "tts"], directory = "/x" }]\n'
    )
    assert update_install.extras(receipt) == ["cuda", "tts"]
    receipt.write_text("not toml [")
    assert update_install.extras(receipt) == []


@pytest.fixture
def installable(monkeypatch, tmp_path):
    """An installation made by uv, outside the repository, started from the menu."""
    tool = tmp_path / "tools/orapheo"
    tool.mkdir(parents=True)
    (tool / "uv-receipt.toml").write_text("[tool]\n")
    monkeypatch.setattr(update_install.sys, "platform", "linux")
    monkeypatch.setattr(update_install, "build_info", lambda: BuildInfo("0.1.0"))
    monkeypatch.setattr(update_install, "verbose", lambda: False)
    monkeypatch.setattr(update_install, "from_terminal", lambda: False)
    monkeypatch.setattr(update_install, "_uv", lambda: "/usr/bin/uv")
    monkeypatch.setattr(update_install, "tool_dir", lambda uv: tool)
    return tool


def test_install_problem(installable, monkeypatch):
    archive = make_archive()
    assert update_install.install_problem(release(archive)) == ""
    assert "installateur" in update_install.install_problem(release(archive, body=BODY + SYSTEM_STEP_MARK))
    monkeypatch.setattr(update_install, "verbose", lambda: True)
    assert "-v" in update_install.install_problem(release(archive))
    monkeypatch.setattr(update_install, "verbose", lambda: False)
    monkeypatch.setattr(update_install, "tool_dir", lambda uv: None)
    assert "uv" in update_install.install_problem(release(archive))
    monkeypatch.setattr(update_install, "build_info", lambda: BuildInfo("0.1.0", "abc", from_checkout=True))
    assert "git pull" in update_install.install_problem(release(archive))
    monkeypatch.setattr(update_install.sys, "platform", "win32")
    assert "archive" in update_install.install_problem(release(archive))


# --- the installing script, for real (fake uv and fake assistant) ---------------------------


def _fake(path: Path, text: str) -> str:
    path.write_text("#!/bin/bash\n" + text)
    path.chmod(0o755)
    return str(path)


def _run_script(tmp_path, *, uv_fails=False, crash=False, relative=False):
    tool = tmp_path / "tools/orapheo"
    tool.mkdir(parents=True)
    (tool / "old").write_text("0.1.0")
    src = tmp_path / "src"
    src.mkdir()
    (src / "constraints.txt").write_text("")
    calls = tmp_path / "calls"
    uv = _fake(
        tmp_path / "uv",
        f'echo "uv $*" >> {calls}\n'
        + ("exit 1\n" if uv_fails else f"mkdir -p {tool} && echo 0.2.0 > {tool}/new\n"),
    )
    ok = state_dir() / "update-ok"
    assistant = _fake(
        tmp_path / "orapheo",
        f'echo "started $* in $PWD" >> {calls}\n'
        + (
            'echo "Traceback: boom" >&2\nexit 3\n'
            if crash
            else f"[[ -f {tool}/new ]] && echo 0.2.0 > {ok}\nsleep 1\n"
        ),
    )
    old = subprocess.Popen(["sleep", "0.3"])  # the assistant quitting
    threading.Thread(target=old.wait, daemon=True).start()  # reaped: a zombie still answers kill -0
    text = update_install.script(
        version="0.2.0", pid=old.pid, tool=tool, src=src, uv=uv, extras=["cuda", "tts"],
        command=[os.path.relpath(assistant) if relative else assistant, "tray"],
    )  # fmt: skip
    script = tmp_path / "install-update.sh"
    script.write_text(text)
    result = subprocess.run(["/bin/bash", str(script)], timeout=60)
    time.sleep(0.3)  # the relaunched assistant writes its line
    return result.returncode, tool, calls.read_text()


@pytest.mark.skipif(sys.platform != "linux", reason="bash script")
def test_script_installs_and_restarts(tmp_path):
    code, tool, calls = _run_script(tmp_path)
    assert code == 0
    assert (tool / "new").is_file() and not (tool / "old").exists()
    assert not (update_install.data_dir() / "previous-install").exists()  # forgotten once started
    assert "--constraints constraints.txt .[cuda,tts]" in calls and "started tray" in calls
    assert update_install.take_failure() is None


@pytest.mark.skipif(sys.platform != "linux", reason="bash script")
def test_script_puts_back_after_a_failed_installation(tmp_path):
    code, tool, calls = _run_script(tmp_path, uv_fails=True)
    assert code == 1
    assert (tool / "old").is_file() and not (tool / "new").exists()
    assert "started tray" in calls  # the previous version started again
    assert update_install.take_failure() == ("0.2.0", "installation impossible")
    assert update_install.take_failure() is None  # said once


@pytest.mark.skipif(sys.platform != "linux", reason="bash script")
def test_script_puts_back_after_a_crash_at_start(tmp_path):
    code, tool, calls = _run_script(tmp_path, crash=True)
    assert code == 1
    assert (tool / "old").is_file() and not (tool / "new").exists()
    assert calls.count("started tray") == 2  # the new one, then the previous one
    assert update_install.take_failure() == ("0.2.0", "arrêt au démarrage")
    log = (state_dir() / "update.log").read_text()
    assert "code 3" in log and "Traceback: boom" in log  # why it stopped, from its own output


# --- the tray side --------------------------------------------------------------------------


class FakeInstaller:
    def __init__(self, sources: Path, failure=None):
        self.sources = sources
        self.failure = failure
        self.handed: list[str] = []
        self.confirmed: list[str] = []

    def take_failure(self):
        failure, self.failure = self.failure, None
        return failure

    def confirm_started(self, version):
        self.confirmed.append(version)

    def clean_downloads(self, keep=""):
        pass

    def install_problem(self, release):
        return ""

    def prepare(self, release, progress):
        progress(5, 10)
        return self.sources

    def hand_over(self, release, sources):
        self.handed.append(release.version)


@pytest.fixture(scope="module")
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def _wait_for(qapp, condition) -> None:
    deadline = time.monotonic() + 5
    while not condition() and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)


def test_installed_when_free(qapp, tmp_path, monkeypatch):
    fake = FakeInstaller(tmp_path)
    monkeypatch.setattr("orapheo.ui.update.update_install", fake)
    free, quits, announced = [False], [], []
    updater = Updater(
        lambda: True, lambda: "fr", lambda title, body: announced.append(title),
        is_free=lambda: free[0], quit=lambda: quits.append(1),
        fetch=lambda: release(make_archive(version="99.0.0"), version="99.0.0"),
        state_path=tmp_path / "update.json", automatic=False,
    )  # fmt: skip
    updater.look()
    _wait_for(qapp, lambda: updater.available is not None)
    updater.install()
    _wait_for(qapp, lambda: updater.phase is Phase.WAITING)
    assert "Mise à jour 99.0.0 : redémarrage" in updater.menu_text()
    updater._poll_free()
    assert fake.handed == [] and quits == []  # busy: waits
    free[0] = True
    updater._poll_free()
    assert fake.handed == []  # free once: not yet
    updater._poll_free()
    assert fake.handed == ["99.0.0"] and quits == [1]
    assert update.load_state(tmp_path / "update.json").installing == "99.0.0"
    assert announced[-1] == "Installation d'Orapheo 99.0.0"
    updater.stop()


def test_installation_cancelled(qapp, tmp_path, monkeypatch):
    fake = FakeInstaller(tmp_path)
    monkeypatch.setattr("orapheo.ui.update.update_install", fake)
    updater = Updater(
        lambda: True, lambda: "fr", lambda title, body: None, is_free=lambda: False,
        fetch=lambda: release(make_archive(version="99.0.0"), version="99.0.0"),
        state_path=tmp_path / "update.json", automatic=False,
    )  # fmt: skip
    updater.look()
    _wait_for(qapp, lambda: updater.available is not None)
    updater.install()
    _wait_for(qapp, lambda: updater.phase is Phase.WAITING)
    updater.cancel()
    assert updater.phase is Phase.OFFERED and updater.phase_text == "Installation annulée."
    updater.stop()


def test_new_version_says_it_was_installed(qapp, tmp_path, monkeypatch):
    from orapheo.ui import update as ui_update

    running = ui_update.build_info().version
    update.save_state(update.UpdateState(installing=running), tmp_path / "update.json")
    fake = FakeInstaller(tmp_path)
    monkeypatch.setattr("orapheo.ui.update.update_install", fake)
    monkeypatch.setattr("orapheo.ui.update.CONFIRM_MS", 0)
    announced = []
    Updater(
        lambda: True, lambda: "fr", lambda title, body: announced.append(title),
        state_path=tmp_path / "update.json", automatic=False,
    )  # fmt: skip
    _wait_for(qapp, lambda: fake.confirmed)
    assert announced == [f"Orapheo mis à jour en version {running}"] and fake.confirmed == [running]
    assert update.load_state(tmp_path / "update.json").installing == ""


def test_previous_version_says_the_update_failed(qapp, tmp_path, monkeypatch):
    update.save_state(update.UpdateState(installing="99.0.0"), tmp_path / "update.json")
    fake = FakeInstaller(tmp_path, failure=("99.0.0", "installation"))
    monkeypatch.setattr("orapheo.ui.update.update_install", fake)
    announced = []
    Updater(
        lambda: True, lambda: "fr", lambda title, body: announced.append((title, body)),
        state_path=tmp_path / "update.json", automatic=False,
    )  # fmt: skip
    _wait_for(qapp, lambda: announced)
    assert announced == [
        (
            "La mise à jour vers Orapheo 99.0.0 a échoué",
            "La version précédente a été remise (installation). Détails : update.log.",
        )
    ]
    assert update.load_state(tmp_path / "update.json").installing == ""


def test_trial_failure_only_for_the_version_named(monkeypatch):
    from orapheo.__main__ import main

    monkeypatch.setattr(update_install, "build_info", lambda: BuildInfo("0.2.1"))
    monkeypatch.delenv(update_install.TRIAL_FAILURE_ENV, raising=False)
    assert not update_install.trial_failure()
    monkeypatch.setenv(update_install.TRIAL_FAILURE_ENV, "0.2.0")
    assert not update_install.trial_failure()  # the previous version, started again, runs
    monkeypatch.setenv(update_install.TRIAL_FAILURE_ENV, "0.2.1")
    assert update_install.trial_failure()
    assert main(["tray"]) == 3


def test_relaunch_command_absolute(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(update_install.sys, "argv", ["./orapheo", "tray", "--wake-trace"])
    assert update_install.relaunch_command() == [str(tmp_path / "orapheo"), "tray", "--wake-trace"]


@pytest.mark.skipif(sys.platform != "linux", reason="bash script")
def test_script_starts_the_assistant_from_its_own_folder(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.chdir(home)
    code, _tool, calls = _run_script(tmp_path, relative=True)
    assert code == 0 and "started tray" in calls
    assert f"in {home}" in calls
