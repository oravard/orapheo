"""Documents on Windows: LibreOffice found where Windows registers it, hidden folders not
searched, its recovery window seen by its title when the windows cannot be read."""

import asyncio
import os
import subprocess

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from aivoicecontrol import documents
from aivoicecontrol.desktop.wayland import ACTIVATED, Window
from aivoicecontrol.mcp_servers import desktop
from aivoicecontrol.mcp_servers import documents as server

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows documents")


def test_libreoffice_found_and_converts(tmp_path):
    if documents.soffice_path() is None:
        pytest.skip("LibreOffice not installed")
    source = tmp_path / "Note du jour.txt"
    source.write_text("Première ligne\nDeuxième ligne\n", encoding="utf-8")
    pdf = documents.export_pdf(source)
    assert pdf == tmp_path / "Note du jour.pdf" and pdf.read_bytes().startswith(b"%PDF")
    rtf = tmp_path / "lettre.rtf"
    rtf.write_text(r"{\rtf1\ansi Bonjour\par Au revoir\par}", encoding="ascii")
    assert documents.paragraphs_of(rtf) == ["Bonjour", "Au revoir"]


def test_hidden_folders_are_not_searched(tmp_path, monkeypatch):
    hidden = tmp_path / "Cache"
    hidden.mkdir()
    (hidden / "rapport.txt").write_text("caché", encoding="utf-8")
    subprocess.run(["attrib", "+h", str(hidden)], check=True)
    monkeypatch.setattr(server.Path, "home", lambda: tmp_path)
    with pytest.raises(ToolError, match="introuvable"):
        server._find("rapport.txt")
    (tmp_path / "Documents").mkdir()
    (tmp_path / "Documents" / "rapport.txt").write_text("visible", encoding="utf-8")
    assert server._find("rapport.txt") == tmp_path / "Documents" / "rapport.txt"


def test_libreoffice_recovery_seen_by_its_title(tmp_path, monkeypatch):
    doc = tmp_path / "Compte rendu.odt"
    windows = [Window("1", "Compte rendu.odt - LibreOffice Writer", "soffice", {ACTIVATED})]
    monkeypatch.setattr(desktop, "_compositor_windows", lambda: windows)
    assert asyncio.run(server.unsaved_changes(doc, ["x"])) is None  # unreadable here: not compared
    windows.append(Window("2", "Récupération de documents LibreOffice 26.2", "soffice", set()))
    assert asyncio.run(server.unsaved_changes(doc, ["x"])).startswith(
        "ATTENTION : LibreOffice propose de récupérer"
    )
