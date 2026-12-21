import os
import time

import httpx
import pytest

from orapheo import update
from orapheo.update import Asset, Release, UpdateError, UpdateState
from orapheo.version import BuildInfo

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from orapheo.ui.update import Updater, UpdateWindow  # noqa: E402

BODY = "## Français\n\n- Nouveauté.\n\n## English\n\n- Something new.\n"


def answer(tag="v0.2.0", **extra) -> dict:
    data = {
        "tag_name": tag,
        "html_url": f"https://github.com/oravard/orapheo/releases/tag/{tag}",
        "body": BODY,
        "draft": False,
        "prerelease": False,
        "assets": [
            {"name": f"Orapheo-{tag[1:]}-abc1234-linux.tar.gz", "browser_download_url": "https://x/l",
             "size": 10, "digest": "sha256:" + "a" * 64},
            {"name": f"Orapheo-{tag[1:]}-abc1234-windows.zip", "browser_download_url": "https://x/w",
             "size": 20},
            {"name": "SHA256SUMS", "browser_download_url": "https://x/s", "size": 30},
        ],
    }  # fmt: skip
    data.update(extra)
    return data


def release(version="0.2.0", body=BODY) -> Release:
    return Release(version, "https://page", body, Asset("a-linux.tar.gz", "https://x/l", 10), None)


def test_parse_release_picks_this_system():
    linux = update.parse_release(answer(), "linux")
    assert linux.version == "0.2.0" and linux.archive.url == "https://x/l"
    assert linux.archive.sha256 == "a" * 64 and linux.checksums.name == "SHA256SUMS"
    assert update.parse_release(answer(), "win32").archive.url == "https://x/w"
    assert linux.notes("fr") == "- Nouveauté." and linux.notes("en") == "- Something new."
    assert not linux.system_step


def test_parse_release_refuses_what_is_not_a_version():
    assert update.parse_release(answer("v0.1.0-11019ae")) is None
    assert update.parse_release(answer(prerelease=True)) is None
    assert update.parse_release(answer(draft=True)) is None


def test_newer():
    assert update.newer(release("0.2.0"), "0.1.0") is not None
    assert update.newer(release("0.1.0"), "0.1.0") is None
    assert update.newer(release("0.0.9"), "0.1.0") is None
    without_archive = Release("0.2.0", "p", BODY, None, None)
    assert update.newer(without_archive, "0.1.0") is None  # nothing to install on this system
    assert update.newer(None, "0.1.0") is None


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_fetch_latest():
    seen = {}

    def handler(request):
        seen["agent"] = request.headers["User-Agent"]
        return httpx.Response(200, json=answer())

    assert update.fetch_latest(_client(handler)).version == "0.2.0"
    assert seen["agent"].startswith("Orapheo/")


def test_fetch_latest_without_release():
    assert update.fetch_latest(_client(lambda request: httpx.Response(404, json={}))) is None


@pytest.mark.parametrize(
    "handler",
    [
        lambda request: httpx.Response(403, json={"message": "rate limit"}),
        lambda request: httpx.Response(200, text="<html>"),
        lambda request: (_ for _ in ()).throw(httpx.ConnectError("no network")),
    ],
)
def test_fetch_latest_errors(handler):
    with pytest.raises(UpdateError):
        update.fetch_latest(_client(handler))


def test_state_due_and_saved(tmp_path):
    path = tmp_path / "update.json"
    state = update.load_state(path)
    assert state == UpdateState() and state.due()
    state.last_check = time.time()
    assert not state.due()
    assert state.due(state.last_check + update.CHECK_INTERVAL_S + 1)
    assert state.due(state.last_check - 60)  # clock set back
    state.skipped = "0.2.0"
    state.latest = update.release_to_dict(release())
    update.save_state(state, path)
    again = update.load_state(path)
    assert again == state and update.release_from_dict(again.latest) == release()
    path.write_text("{not json")
    assert update.load_state(path) == UpdateState()


def test_no_automatic_checks_in_tests():
    assert not update.automatic_checks_allowed()


# --- tray side ------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def _wait(updater: Updater, qapp) -> None:
    deadline = time.monotonic() + 5
    while updater._looking and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    qapp.processEvents()


def _updater(tmp_path, latest, announced: list, enabled=True) -> Updater:
    def fetch():
        if isinstance(latest, Exception):
            raise latest
        return latest

    return Updater(
        lambda: enabled,
        lambda: "fr",
        lambda title, body: announced.append(title),
        fetch=fetch,
        state_path=tmp_path / "update.json",
        automatic=False,
    )


def test_newer_version_announced_once(qapp, tmp_path):
    announced = []
    updater = _updater(tmp_path, release("99.0.0"), announced)
    changes = []
    updater.changed.connect(lambda: changes.append(1))
    updater.tick()
    _wait(updater, qapp)
    assert updater.available.version == "99.0.0" and changes == [1]
    assert announced == ["Orapheo 99.0.0 est disponible"]
    assert updater.menu_text() == "Mise à jour 99.0.0 disponible…"
    updater.state.last_check = 0
    updater.tick()
    _wait(updater, qapp)
    assert len(announced) == 1  # once per version
    # after a restart, the version found is offered at once, without looking again
    again = _updater(tmp_path, None, [])
    assert again.available.version == "99.0.0"


def test_not_looked_for_when_disabled_or_recent(qapp, tmp_path):
    calls = []
    updater = _updater(tmp_path, release("99.0.0"), [], enabled=False)
    updater._fetch = lambda: calls.append(1)
    updater.tick()
    updater._enabled = lambda: True
    updater.state.last_check = time.time()
    updater.tick()
    _wait(updater, qapp)
    assert calls == []


def test_skipped_version(qapp, tmp_path):
    announced = []
    updater = _updater(tmp_path, release("99.0.0"), announced)
    updater.look()
    _wait(updater, qapp)
    updater.skip()
    assert updater.available is None and updater.state.skipped == "99.0.0"
    updater.state.last_check = 0
    updater.tick()
    _wait(updater, qapp)
    assert updater.available is None  # not offered again by itself
    replies = []
    updater.look(replies.append)  # but a look asked by the user shows it
    _wait(updater, qapp)
    assert replies == ["Version 99.0.0 disponible."] and updater.available.version == "99.0.0"
    updater._window.close()
    _wait(updater, qapp)


def test_look_asked_by_the_user(qapp, tmp_path):
    replies = []
    updater = _updater(tmp_path, None, [])
    updater.look(replies.append)
    _wait(updater, qapp)
    assert replies[0] == "Orapheo est à jour."
    updater._fetch = lambda: (_ for _ in ()).throw(UpdateError("HTTP 403"))
    updater.look(replies.append)
    _wait(updater, qapp)
    assert replies[1] == "GitHub n'a pas pu être joint : HTTP 403"
    assert updater.state.last_check > 0  # the failed look is not counted


def test_window_notes_in_the_language(qapp, tmp_path, monkeypatch):
    from orapheo import update_install

    monkeypatch.setattr(update_install, "build_info", lambda: BuildInfo("0.1.0"))
    monkeypatch.setattr(update_install, "verbose", lambda: False)
    monkeypatch.setattr(update_install, "from_terminal", lambda: False)
    monkeypatch.setattr(update_install.sys, "platform", "linux")
    updater = _updater(tmp_path, None, [])
    window = UpdateWindow(updater, release("99.0.0", BODY + "\n<!-- orapheo:system-step -->\n"), "fr")
    assert "Nouveauté" in window.findChild(QtWidgets.QTextBrowser).toPlainText()
    labels = " ".join(label.text() for label in window.findChildren(QtWidgets.QLabel))
    assert "relancer l'installateur" in labels and "99.0.0" in labels
    window.close()
