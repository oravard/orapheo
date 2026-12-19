"""A file opened with the application the request names (PLAN 3.30): a .sbl in the text editor."""

import shutil

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from aivoicecontrol.agent.journal import action_label, action_request
from aivoicecontrol.config import DesktopConfig
from aivoicecontrol.desktop import applications
from aivoicecontrol.mcp_servers import apps, files

LAUNCHERS = {
    "dk.pracedru.Symbolical.desktop": (
        "Symbolical", "symbolical %F", "application/x-symbolical;"
    ),
    "org.gnome.TextEditor.desktop": (
        "Éditeur de texte", "gnome-text-editor %U", "text/plain;"
    ),
    "org.gnome.Calculator.desktop": ("Calculatrice", "gnome-calculator", ""),
    "wine-regedit.desktop": ("Regedit", "wine regedit", ""),
    "org.gimp.GIMP.desktop": ("GIMP", "gimp-3.2 %U", "image/png;image/jpeg;"),
    "org.gnome.Loupe.desktop": ("Visionneuse d'images", "loupe %U", "image/png;image/jpeg;"),
}  # fmt: skip


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    """Five launchers, the text editor chosen as the system's; what is started is recorded."""
    folder = tmp_path / "applications"
    folder.mkdir()
    for app_id, (name, command, mimes) in LAUNCHERS.items():
        (folder / app_id).write_text(
            f"[Desktop Entry]\nType=Application\nName={name}\nExec={command}\nMimeType={mimes}\n",
            encoding="utf-8",
        )
    installed = applications.installed_apps([folder])
    monkeypatch.setattr(apps, "installed_apps", lambda: installed)
    monkeypatch.setattr(apps, "desktop_settings", lambda: DesktopConfig())
    monkeypatch.setattr(apps, "default_app_id", lambda mime: "org.gnome.TextEditor.desktop")
    monkeypatch.setattr(apps, "WINDOWS", False)
    which = shutil.which
    monkeypatch.setattr(apps.shutil, "which", lambda n: "/usr/bin/gio" if n == "gio" else which(n))
    started: list[list[str]] = []
    monkeypatch.setattr(apps, "_detached", lambda cmd, app=None, env=None: started.append(cmd))
    sheet = tmp_path / "plan.sbl"
    sheet.write_text("region r1 : U = R·I\n", encoding="utf-8")
    return folder, started, sheet


def test_launchers_say_which_types_they_open(desktop):
    by_name = {a.name: a for a in apps.installed_apps()}
    assert by_name["Symbolical"].mimes == ["application/x-symbolical"]
    assert by_name["Calculatrice"].mimes == []


def test_a_text_file_opened_in_the_text_editor_named(desktop):
    folder, started, sheet = desktop
    app = apps.open_with("éditeur de texte", str(sheet))  # a usage: the editor chosen
    assert app.name == "Éditeur de texte"
    assert started == [["gio", "launch", str(folder / "org.gnome.TextEditor.desktop"), str(sheet)]]
    assert apps.open_with("Symbolical", str(sheet)).name == "Symbolical"


def test_an_application_not_found_lists_those_that_can_open_the_file(desktop, monkeypatch):
    _, started, sheet = desktop
    monkeypatch.setattr(apps, "file_type", lambda target: "application/x-symbolical")
    with pytest.raises(ToolError) as error:
        apps.open_with("Kate", str(sheet))
    # Symbolical declares the type; no editor does, but the file is text
    assert "Applications qui peuvent l'ouvrir : Symbolical, Éditeur de texte" in str(error.value)
    assert started == []


def test_an_image_not_text_gets_only_the_applications_declaring_it(desktop, monkeypatch, tmp_path):
    image = tmp_path / "photo.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR")
    monkeypatch.setattr(apps, "file_type", lambda target: "image/png")
    assert apps.open_candidates(str(image), apps.installed_apps()) == ["GIMP", "Visionneuse d'images"]


def test_an_application_taking_no_file_is_not_started(desktop):
    _, started, sheet = desktop
    with pytest.raises(ToolError, match="ne s'ouvre pas sur un fichier"):
        apps.open_with("calculatrice", str(sheet))
    assert started == []


def test_a_name_only_close_to_an_application_taking_no_file_is_not_found(desktop):
    """« gedit » not installed: Regedit, close by its name, is not taken for it."""
    _, started, sheet = desktop
    with pytest.raises(ToolError, match=r"aucune application ne correspond à « gedit »\..*Éditeur de texte"):
        apps.open_with("gedit", str(sheet))
    assert started == []


def test_gimp_with_its_plugin_running_sends_to_open_image(desktop, monkeypatch, tmp_path):
    """Its plugin holds what GIMP is sent from outside: the file would wait until GIMP closes."""
    from aivoicecontrol import gimp

    _, started, _ = desktop
    image = tmp_path / "photo.png"
    image.write_bytes(b"\x89PNG")
    monkeypatch.setattr(gimp, "listening", lambda port=gimp.PORT: True)
    with pytest.raises(ToolError, match="open_image"):
        apps.open_with("GIMP", str(image))
    monkeypatch.setattr(gimp, "listening", lambda port=gimp.PORT: False)
    assert apps.open_with("GIMP", str(image)).name == "GIMP"
    assert started[-1][-1] == str(image)


def test_text_is_told_from_binary(tmp_path):
    text, binary, cut = tmp_path / "a.sbl", tmp_path / "a.bin", tmp_path / "b.txt"
    text.write_text("é = 1\n", encoding="utf-8")
    binary.write_bytes(b"\x00\x01\x02")
    cut.write_bytes(b"a" * 4095 + "é".encode())  # its last character cut by the 4 096 bytes read
    assert apps.is_text(str(text)) and apps.is_text(str(cut))
    assert not apps.is_text(str(binary))
    assert not apps.is_text(str(tmp_path / "missing"))


def test_open_path_with_the_application_named(desktop, monkeypatch):
    _, started, sheet = desktop
    monkeypatch.setattr(apps, "_window_ids", lambda: None)
    out = files.open_path(str(sheet), app="éditeur de texte")
    assert out == f"Ouvert avec Éditeur de texte : {sheet}"
    assert started[-1][2].endswith("org.gnome.TextEditor.desktop") and started[-1][3] == str(sheet)
    opened = []
    monkeypatch.setattr(files, "open_with_desktop", opened.append)
    assert files.open_path(str(sheet), app="  ") == f"Ouvert : {sheet}"  # blank: the usual one
    assert opened == [str(sheet)]


def test_journal_says_with_which_application():
    action = {"tool": "open_path", "arguments": {"path": "~/plan.sbl", "app": "Gedit"}}
    assert action_label(action) == "ouverture « ~/plan.sbl » avec Gedit"
    assert action_request(action) == "ouvrir « ~/plan.sbl » avec Gedit"
    assert (
        action_label({"tool": "open_path", "arguments": {"path": "~/plan.sbl"}}) == "ouverture « ~/plan.sbl »"
    )


def test_the_tool_offers_the_application_parameter():
    import inspect

    assert inspect.signature(files.open_path).parameters["app"].default is None
