"""LibreOffice's own tool server (nelson.py, catalog.py): Nelson found in the user's profile,
installed there with its token (LibreOffice closed), offered from the catalog with its address
and token read from the profile."""

import json
import sys
from pathlib import Path

import pytest

from orapheo import catalog, nelson
from orapheo.agent.tools import reads_only
from orapheo.catalog import LIBREOFFICE, catalog_specs
from orapheo.config import Config
from orapheo.desktop.applications import App

XCU = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry">
<item oor:path="/org.openoffice.Office.Common/Misc"><prop oor:name="FirstRun" oor:op="fuse">\
<value>false</value></prop></item>
</oor:items>
"""
WRITER = App(
    "libreoffice-writer.desktop",
    Path("/usr/share/applications/libreoffice-writer.desktop"),
    "LibreOffice Writer",
)

# what unopkg leaves in the profile: the extension's folder, listed in the extensions' registry
FAKE_UNOPKG = """
import os, sys
from pathlib import Path
user = Path(os.environ["FAKE_PROFILE"])
assert sys.argv[1:3] == ["add", "-env:UserInstallation=" + user.parent.as_uri()], sys.argv
assert sys.argv[3].endswith(".oxt"), sys.argv
cache = user / "uno_packages" / "cache"
(cache / "uno_packages" / "lu1.tmp_" / "nelson-0.15.2.oxt").mkdir(parents=True)
db = cache / "registry" / "com.sun.star.comp.deployment.bundle.PackageRegistryBackend"
db.mkdir(parents=True)
(db / "backenddb.xml").write_text('<ext:extension url="x/lu1.tmp_/nelson-0.15.2.oxt"/>')
"""


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(nelson, "running", lambda: False)
    return tmp_path


def started_once(home):
    user = home / "config" / "libreoffice" / "4" / "user"
    user.mkdir(parents=True)
    (user / "registrymodifications.xcu").write_text(XCU, encoding="utf-8")
    return user


def fake_unopkg(monkeypatch, tmp_path, user):
    script = tmp_path / "unopkg.py"
    script.write_text(FAKE_UNOPKG, encoding="utf-8")
    monkeypatch.setenv("FAKE_PROFILE", str(user))
    monkeypatch.setattr(nelson, "unopkg", lambda user: [sys.executable, str(script)])
    oxt = tmp_path / nelson.OXT
    oxt.write_bytes(b"oxt")
    monkeypatch.setattr(nelson, "fetch", lambda: oxt)


def test_its_state_in_the_profile(home, monkeypatch):
    assert nelson.plugin_state() == (False, nelson.plugin_state()[1])
    assert "jamais été lancé" in nelson.plugin_state()[1]
    user = started_once(home)
    assert nelson.plugin_state() == (False, "extension Nelson pas encore installée dans LibreOffice")
    fake_unopkg(monkeypatch, home, user)
    nelson.install()
    assert nelson.plugin_state() == (True, "extension Nelson 0.15.2 installée dans LibreOffice")
    nelson.write_settings(user, {(nelson.HTTP, "port"): "8799"})
    found = nelson.state()
    assert (found.version, found.url, len(found.token)) == ("0.15.2", "http://localhost:8799/mcp", 32)


def test_installed_with_its_token_and_author_libreoffice_closed(home, monkeypatch):
    user = started_once(home)
    fake_unopkg(monkeypatch, home, user)
    monkeypatch.setattr(nelson, "running", lambda: True)
    with pytest.raises(RuntimeError, match="LibreOffice est ouvert : quittez-le"):
        nelson.install()
    assert nelson.installed_version(user) is None  # nothing done
    monkeypatch.setattr(nelson, "running", lambda: False)
    said = nelson.install()
    assert (
        said
        == "extension Nelson 0.15.2 installée, jeton d'accès écrit, modifications signées « Assistant vocal »"
    )
    text = (user / "registrymodifications.xcu").read_text(encoding="utf-8")
    assert 'oor:name="FirstRun"' in text  # the user's settings kept
    token = nelson.setting(user, nelson.HTTP, "auth_token")
    assert nelson.setting(user, nelson.WRITER, "change_author") == "Assistant vocal"
    assert (home / "state" / "orapheo" / "libreoffice" / "registrymodifications.xcu").read_text(
        encoding="utf-8"
    ) == XCU  # the former file kept
    assert nelson.install() == "déjà en place"
    assert nelson.setting(user, nelson.HTTP, "auth_token") == token  # never replaced


def test_a_token_the_user_set_kept(home, monkeypatch):
    user = started_once(home)
    nelson.write_settings(user, {(nelson.HTTP, "auth_token"): "le <sien> & pas un autre"})
    fake_unopkg(monkeypatch, home, user)
    assert "jeton" not in nelson.install()
    assert nelson.state().token == "le <sien> & pas un autre"
    assert nelson.install() == "déjà en place"


def test_unopkg_refusing_said(home, monkeypatch):
    user = started_once(home)
    fake_unopkg(monkeypatch, home, user)
    monkeypatch.setattr(
        nelson, "unopkg", lambda user: [sys.executable, "-c", "import sys; sys.exit('profil occupé')"]
    )
    with pytest.raises(RuntimeError, match="refusée par LibreOffice : profil occupé"):
        nelson.install()
    assert nelson.setting(user, nelson.HTTP, "auth_token") is None


def test_a_download_not_the_one_tried_refused(tmp_path, monkeypatch):
    import httpx

    class Response:
        content = b"autre chose"

        def raise_for_status(self):
            pass

    monkeypatch.setattr(httpx, "get", lambda *a, **kw: Response())
    with pytest.raises(RuntimeError, match="pas celui essayé"):
        nelson.fetch(tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_offered_from_the_catalog_with_its_address_and_token(home, monkeypatch):
    user = started_once(home)
    fake_unopkg(monkeypatch, home, user)
    config = Config()
    assert [(s.name, s.offer_only) for s in catalog_specs(config, [WRITER])] == [("libreoffice", True)]
    assert catalog.is_app(LIBREOFFICE, App("LibreOffice Writer", Path("x.lnk"), "LibreOffice Writer"))
    nelson.install()
    config.mcp.catalog = ["libreoffice"]
    (spec,) = catalog_specs(config, [WRITER])
    assert (spec.command, spec.url) == ("", "http://localhost:8766/mcp")
    assert spec.headers == {"Authorization": f"Bearer {nelson.state().token}"}
    assert spec.needs_trust and spec.guard_files and spec.on_demand and spec.save_tools == ["doc_save"]
    assert "doc_close" not in spec.only_tools and "text_get_range" in spec.safe_tools
    assert "calc_write_range" in spec.only_tools and "calc_read_range" in spec.safe_tools  # Calc too
    assert reads_only(spec, "calc_search", {"action": "search", "pattern": "x"})
    assert reads_only(spec, "calc_comment", {})  # its default: list
    assert not reads_only(spec, "calc_search", {"action": "replace", "search": "x", "replace": "y"})
    assert not reads_only(spec, "calc_sheet", {"action": "delete", "sheet_name": "Feuille1"})
    assert not reads_only(spec, "calc_write_range", {"start_cell": "A1"})
    assert spec.starting is not None and "LibreOffice ne répond pas" in spec.advice
    listed = json.loads(spec.known_tools.read_text(encoding="utf-8"))
    assert sorted(listed["tools"]) == sorted(catalog.LIBREOFFICE_TOOLS)  # as tried, shipped
    assert listed["instructions"]
    assert catalog.plugin_state(LIBREOFFICE)[0] and catalog.can_install(LIBREOFFICE)


def test_kinds_of_documents_open_read_from_its_list():
    text = json.dumps(
        {
            "status": "ok",
            "documents": [
                {"doc_id": "a", "doc_type": "calc", "is_active": True},
                {"doc_id": "b", "doc_type": "writer", "is_active": False},
            ],
        }
    )
    assert nelson.open_kinds(text) == {"calc", "writer"}
    assert nelson.open_kinds('{"status": "ok", "documents": [], "count": 0}') == set()
    spec = catalog.spec_of(LIBREOFFICE)
    assert spec.kinds_probe[0] == "doc_list_open"
    assert set(spec.kind_advice) == {"writer", "calc", "impress"}
    assert set(spec.tool_kinds["calc"]) == {"change_set", *catalog.LIBREOFFICE_CALC}
    assert set(spec.tool_kinds["impress"]) == set(catalog.LIBREOFFICE_IMPRESS)
    assert "change_set" not in spec.tool_kinds["impress"]  # Impress has no tracked changes
    assert "doc_open" not in {t for tools in spec.tool_kinds.values() for t in tools}  # always offered
    assert "draw_slide_read" in spec.safe_tools and "draw_placeholder_set" not in spec.safe_tools
