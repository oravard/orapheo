"""Built-in tool servers, tested as plain functions on a fake home folder."""

import json
import os
import re
import sys
import time
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from orapheo.desktop import applications
from orapheo.mcp_servers import apps, files
from orapheo.userdirs import display_path, resolve_user_path, user_dirs


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "jdupont"
    folders = ["Documents", "Téléchargements", "Images", ".cache", "dev/eolienne"]
    folders += [
        f"workspace/{p}" for p in ("AIVoiceControl", "invest_v1", "invest_trading_invest_v2", "__pycache__")
    ]
    for d in folders:
        (home / d).mkdir(parents=True)
    (home / ".config").mkdir()
    (home / ".config" / "user-dirs.dirs").write_text(
        'XDG_DOCUMENTS_DIR="$HOME/Documents"\nXDG_DOWNLOAD_DIR="$HOME/Téléchargements"\n'
        'XDG_PICTURES_DIR="$HOME/Images"\nXDG_MUSIC_DIR="$HOME/"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # Path.home() on Windows
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.delenv("ORAPHEO_PROJECT_DIRS", raising=False)
    return home


def touch(path: Path, size=10, days_ago=0, text=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    if text is not None:
        path.write_text(text, encoding="utf-8")
    else:
        path.write_bytes(b"x" * size)
    t = time.time() - days_ago * 86400
    os.utime(path, (t, t))
    return path


# --- user dirs ----------------------------------------------------------------------------


def test_user_dirs_and_paths(home):
    assert user_dirs(home) == {"DOCUMENTS": "Documents", "DOWNLOAD": "Téléchargements", "PICTURES": "Images"}
    assert display_path(home / "Documents" / "a.pdf", home) == "~/Documents/a.pdf"
    assert display_path(home, home) == "~"
    assert resolve_user_path("~/Downloads/x.pdf", home) == home / "Téléchargements" / "x.pdf"
    assert resolve_user_path("telechargements", home) == home / "Téléchargements"
    assert resolve_user_path("documents/rapport.odt", home) == home / "Documents" / "rapport.odt"
    assert resolve_user_path(f"{home}/Images", home) == home / "Images"
    assert resolve_user_path("~", home) == home


# --- files --------------------------------------------------------------------------------


def test_search_by_name_kind_date_size(home):
    touch(home / "Documents" / "facture-octobre.pdf", days_ago=40)
    touch(home / "Documents" / "Rapport été.pdf", days_ago=2)
    touch(home / "Téléchargements" / "film.mkv", size=3 * 1024 * 1024)
    touch(home / "Téléchargements" / "petit.mp4", size=10)
    touch(home / ".cache" / "caché.pdf")
    out = files.search_files(name="*.PDF")
    assert out.startswith(
        "2 résultat(s) trouvé(s) dans les dossiers usuels (~/Documents, ~/Téléchargements, ~/Images), "
        "dossiers d'abord, puis du plus récent au plus ancien :"
    )
    assert out.index("Rapport été.pdf") < out.index("facture-octobre.pdf")  # most recent first
    assert "caché" not in out and "jdupont" not in out
    assert "Rapport été.pdf" in files.search_files(name="ete")  # accents ignored
    since = time.strftime("%Y-%m-%d", time.localtime(time.time() - 7 * 86400))
    assert "facture" not in files.search_files(kind="document", modified_after=since)
    out = files.search_files(kind="video", min_size_mb=1, folder="Downloads")
    assert "film.mkv" in out and "petit" not in out and "~/Téléchargements" in out
    assert files.search_files(name="absent").startswith("Aucun fichier ni dossier")


def test_search_finds_folders(home):
    target = home / "workspace" / "surveo" / "target"  # a skipped build folder: found, not searched
    touch(target / "debug" / "surveo-agent")
    touch(home / "surveo" / "surveo-0.12.tar.gz", days_ago=1)
    out = files.search_files(name="surveo")  # not in the usual folders: the rest is not searched
    assert out == (
        "Aucun fichier ni dossier trouvé dans les dossiers usuels (~/Documents, ~/Téléchargements, "
        "~/Images). "
        'Le reste du dossier personnel n\'a pas été parcouru : y chercher (folder="~") seulement si '
        "l'utilisateur le demande ; le lui proposer."
    )
    out = files.search_files(name="surveo", folder="~")  # the whole home folder, asked by name
    lines = out.splitlines()
    assert (
        lines[0] == "3 résultat(s) trouvé(s) dans ~, dossiers d'abord, puis du plus récent au plus ancien :"
    )
    assert lines[1].startswith(("~/surveo/  (dossier", "~/workspace/surveo/  (dossier"))  # folders first
    assert "~/workspace/surveo/target/debug/surveo-agent" not in out
    assert "~/surveo/surveo-0.12.tar.gz  (" in out
    assert (
        files.search_files(name="target", kind="folder", folder="~")
        .splitlines()[1]
        .startswith("~/workspace/surveo/target/")
    )
    assert "(dossier," not in files.search_files(name="surveo", kind="archive", folder="~")
    # « workspace slash surveo slash target » transcribed without its slashes
    out = files.search_files(name="WorkspaceSurveoTarget", folder="~")
    assert out.splitlines()[1].startswith("~/workspace/surveo/target/  (dossier")


def test_search_content_and_limits(home):
    touch(home / "Documents" / "notes.md", text="Le DEVIS est accepté")
    touch(home / "Documents" / "devis.pdf")
    assert "notes.md" in files.search_files(contains_text="devis")
    assert "devis.pdf" not in files.search_files(contains_text="devis")  # PDF content is not read
    for i in range(5):
        touch(home / "Documents" / f"f{i}.txt", days_ago=i)
    out = files.search_files(name="*.txt", max_results=2)
    assert "; les 2 premiers :" in out and "f0.txt" in out and "f4.txt" not in out
    assert re.search(r"f0\.txt  \(10 o, modifié le \d{4}-\d\d-\d\d à \d\d:\d\d\)", out)  # the time too
    with pytest.raises(ToolError, match="introuvable"):
        files.search_files(folder="~/nulle-part")
    with pytest.raises(ToolError, match="AAAA-MM-JJ"):
        files.search_files(modified_after="hier")


def test_search_time_budget(home):
    touch(home / "Documents" / "a.txt")
    found, truncated = files.search(home, budget_s=-1)
    assert truncated and found == []


def test_open_path(home, monkeypatch):
    opened = []
    monkeypatch.setattr(files, "open_with_desktop", opened.append)
    monkeypatch.setattr(apps, "_window_ids", lambda: None)  # no compositor: nothing observed
    touch(home / "Documents" / "a.pdf")
    assert files.open_path("documents/a.pdf") == "Ouvert : ~/Documents/a.pdf"
    assert opened == [str(home / "Documents" / "a.pdf")]
    with pytest.raises(ToolError, match="introuvable"):
        files.open_path("~/Documents/b.pdf")


def test_opening_tells_the_window_and_libreoffice_recovery(monkeypatch):
    from orapheo.desktop import wayland

    title = "Récupération de document LibreOffice 26.2"
    shown = [wayland.Window("1", "Firefox"), wayland.Window("2", title, "soffice", {wayland.ACTIVATED})]
    monkeypatch.setattr(wayland, "list_windows", lambda: shown)
    monkeypatch.setattr(apps.time, "sleep", lambda s: None)
    seen = apps.observe_opening({"1"}, "rapport.odt", wait_s=1)
    assert seen.startswith(" Fenêtre « Récupération de document LibreOffice 26.2 » ouverte au premier plan.")
    assert "Ne jamais choisir seul" in seen  # the user's unsaved work: asked, never discarded
    shown[1] = wayland.Window(
        "2", "rapport.odt — LibreOffice Writer", "libreoffice-writer", {wayland.ACTIVATED}
    )
    assert apps.observe_opening({"1"}, "rapport.odt", wait_s=1) == (
        " Fenêtre « rapport.odt — LibreOffice Writer » ouverte au premier plan."
    )
    assert apps.observe_opening(None, "rapport.odt") == ""


def test_open_path_suggests_near_names(home, monkeypatch):
    (home / "Documents" / "cours").mkdir(parents=True)
    with pytest.raises(
        ToolError, match=r"introuvable : ~/Documents/court\. Noms proches dans ~/Documents .*: cours/"
    ):
        files.open_path("~/Documents/court")
    out = files.search_files(name="court", kind="folder")
    assert out.startswith(
        "Aucun nom contenant « court » dans les dossiers usuels (~/Documents, ~/Téléchargements, "
        "~/Images). Noms proches"
    )
    assert "~/Documents/cours/" in out
    assert files.search_files(name="photoshop").startswith("Aucun fichier ni dossier trouvé")


class FakeKeyboard:
    def __init__(self):
        self.sent = []

    def available(self):
        return True

    def press(self, keys):
        self.sent.append(("press", keys))

    def type_text(self, text):
        self.sent.append(("type", text))


def test_folder_opened_in_the_file_manager_in_front(home, monkeypatch):
    from orapheo.desktop.wayland import ACTIVATED, Window

    folder = home / "Documents" / "cours"
    folder.mkdir(parents=True)
    kb = FakeKeyboard()
    monkeypatch.setattr(files, "keyboard", kb)
    monkeypatch.setattr(files.time, "sleep", lambda s: None)
    monkeypatch.setattr(
        files.apps, "app_for", lambda role: apps.App("org.gnome.Nautilus.desktop", Path("n"), "Fichiers")
    )
    windows = [Window("1", "Documents", "org.gnome.Nautilus", {ACTIVATED}), Window("2", "Firefox", "firefox")]
    monkeypatch.setattr(files.wayland, "list_windows", lambda: windows)
    opened = []
    monkeypatch.setattr(files, "open_with_desktop", opened.append)
    out = files.open_path("~/Documents/cours")
    assert out == "Ouvert dans la fenêtre du gestionnaire de fichiers (« Documents ») : ~/Documents/cours"
    assert kb.sent == [("press", "ctrl+l"), ("type", str(folder)), ("press", "Return")] and opened == []
    windows[0].states, windows[1].states = set(), {ACTIVATED}  # another window in front: a new one
    assert files.open_path("~/Documents/cours") == "Ouvert : ~/Documents/cours"
    assert opened == [str(folder)] and len(kb.sent) == 3


# --- apps ----------------------------------------------------------------------------------


def write_desktop(folder: Path, app_id: str, **fields):
    folder.mkdir(parents=True, exist_ok=True)
    lines = ["[Desktop Entry]", "Type=Application"] + [f"{k}={v}" for k, v in fields.items()]
    (folder / app_id).write_text("\n".join(lines) + "\n", encoding="utf-8")


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    if os.name == "nt":
        pytest.skip("freedesktop launchers (Windows: test_windows_apps.py)")
    user, system = tmp_path / "user", tmp_path / "system"
    write_desktop(system, "org.mozilla.firefox.desktop", Name="Firefox", GenericName="Navigateur Web")
    write_desktop(system, "chromium.desktop", Name="Chromium", GenericName="Navigateur Web")
    write_desktop(system, "org.gnome.Ptyxis.desktop", Name="Terminal", Categories="System;TerminalEmulator;")
    write_desktop(system, "com.system76.CosmicTerm.desktop", Name="Terminal COSMIC",
                  Categories="System;TerminalEmulator;")  # fmt: skip
    write_desktop(system, "xfce-browser.desktop", Name="Navigateur", OnlyShowIn="XFCE;")
    write_desktop(system, "hidden.desktop", Name="Caché", NoDisplay="true")
    write_desktop(system, "calc.desktop", Name="LibreOffice Calc")
    write_desktop(system, "writer.desktop", Name="LibreOffice Writer")
    write_desktop(system, "old.desktop", Name="Old")
    write_desktop(user, "old.desktop", Name="Old", Hidden="true")  # the user removed it
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "COSMIC")
    monkeypatch.setattr(applications, "_application_dirs", lambda: [user, system])
    monkeypatch.setattr(apps, "default_app_id", lambda mime: "org.mozilla.firefox.desktop")
    launched = []
    monkeypatch.setattr(apps, "_detached", lambda cmd, app=None, env=None: launched.append(cmd))
    monkeypatch.setattr(apps.shutil, "which", lambda cmd: f"/usr/bin/{cmd}")
    return launched


def test_installed_apps_respects_visibility(desktop):
    names = sorted(a.name for a in apps.installed_apps())
    assert names == [
        "Chromium",
        "Firefox",
        "LibreOffice Calc",
        "LibreOffice Writer",
        "Terminal",
        "Terminal COSMIC",
    ]


def test_launch_app(desktop):
    assert apps.launch_app("firefox") == "Lancé : Firefox."
    assert desktop[-1][:2] == ["gio", "launch"] and desktop[-1][2].endswith("org.mozilla.firefox.desktop")
    assert apps.launch_app("le navigateur") == "Lancé : Firefox."  # default browser
    assert apps.launch_app("un terminal") == "Lancé : Terminal COSMIC."  # this desktop's terminal
    with pytest.raises(ToolError, match="Calc, LibreOffice Writer"):
        apps.launch_app("libre office")
    with pytest.raises(ToolError, match="aucune application"):
        apps.launch_app("blender")


def test_mail_opens_gmail_when_chosen(desktop, monkeypatch):
    from orapheo.config import DesktopConfig

    settings = DesktopConfig(gmail="nom@gmail.com")
    monkeypatch.setattr(apps, "desktop_settings", lambda: settings)
    opened = []
    monkeypatch.setattr(apps, "open_chosen", lambda target: opened.append(target) or True)
    assert "Gmail dans le navigateur" in apps.launch_app("la messagerie")
    assert opened == ["https://mail.google.com/mail/?authuser=nom@gmail.com"] and not desktop
    assert apps.launch_app("firefox") == "Lancé : Firefox."  # an application named: launched
    settings.gmail = ""
    assert apps.gmail_url() is None


def test_launch_app_prefers_the_usual_application(desktop, tmp_path, monkeypatch):
    (tmp_path / "system" / "writer.desktop").unlink()  # as on Fedora:
    write_desktop(tmp_path / "system", "libreoffice-writer.desktop", Name="LibreOffice Writer")
    write_desktop(tmp_path / "system", "org.fedoraproject.MediaWriter.desktop", Name="Fedora Media Writer")
    assert apps.launch_app("Writer") == "Lancé : LibreOffice Writer."  # the word processor in use
    monkeypatch.setattr(apps, "_usual_ids", lambda installed, choices: set())
    with pytest.raises(ToolError, match="plusieurs applications"):
        apps.launch_app("Writer")


def test_open_with_the_chosen_application(desktop, tmp_path, monkeypatch):
    system = tmp_path / "system"
    write_desktop(system, "org.gnome.Nautilus.desktop", Name="Fichiers")
    write_desktop(system, "com.system76.CosmicFiles.desktop", Name="Fichiers COSMIC")
    write_desktop(system, "brave.desktop", Name="Brave", Exec="brave %U")
    folder = tmp_path / "dossier"
    folder.mkdir()
    monkeypatch.delenv("ORAPHEO_DESKTOP", raising=False)
    assert apps.open_chosen(str(folder))  # recommended Nautilus, not the system default
    assert desktop[-1][:2] == ["gio", "launch"] and desktop[-1][2].endswith("org.gnome.Nautilus.desktop")
    assert desktop[-1][3] == str(folder)
    choice = {"apps": {"file_manager": "com.system76.CosmicFiles.desktop", "browser": "brave.desktop"}}
    monkeypatch.setenv("ORAPHEO_DESKTOP", json.dumps(choice))
    assert apps.open_chosen(str(folder))
    assert desktop[-1][2].endswith("com.system76.CosmicFiles.desktop")
    assert apps.open_chosen("https://duckduckgo.com/?q=x")  # a URL: from the launcher's command
    assert desktop[-1] == ["brave", "https://duckduckgo.com/?q=x"]
    monkeypatch.setenv("ORAPHEO_DESKTOP", json.dumps({"apps": {"file_manager": "system"}}))
    assert not apps.open_chosen(str(folder))  # the system default: xdg-open
    assert not apps.open_chosen(str(tmp_path / "photo.png"))  # no role for images


def test_score():
    assert apps.score("AI voice control", "AIVoiceControl") == 1.0
    assert apps.score("le projet freecad", "freecad") == 1.0
    assert apps.score("invest v2", "invest_trading_invest_v2") > apps.score("invest v2", "invest_v1")
    assert apps.score("à ivoire voix contrôle", "AIVoiceControl") >= apps.MIN_SCORE
    assert apps.score("voxtype", "eolienne") < apps.MIN_SCORE


def test_open_project(home, desktop, monkeypatch):
    monkeypatch.delenv("ORAPHEO_EDITOR", raising=False)
    out = apps.open_project("à ivoire voix contrôle", editor="vscodium")
    assert out == "Projet AIVoiceControl (~/workspace/AIVoiceControl) ouvert dans vscodium."
    assert desktop[-1] == ["/usr/bin/codium", str(home / "workspace" / "AIVoiceControl")]  # found in PATH
    apps.open_project("invest v2")
    assert desktop[-1] == ["/usr/bin/code", str(home / "workspace" / "invest_trading_invest_v2")]
    with pytest.raises(ToolError, match=r"Projets disponibles : .*eolienne") as err:
        apps.open_project("voxtype")
    assert "__pycache__" not in str(err.value)
    monkeypatch.setenv("ORAPHEO_PROJECT_DIRS", "dev")
    assert [p.name for p in apps.list_projects(apps.project_dirs())] == ["eolienne"]


# --- risky file tools ---------------------------------------------------------------------


def test_move_and_rename(home):
    touch(home / "Documents" / "rapport.odt")
    assert files.move_path("documents/rapport.odt", "rapport-final.odt") == (
        "Déplacé : ~/Documents/rapport.odt → ~/Documents/rapport-final.odt"
    )
    files.move_path("~/Documents/rapport-final.odt", "~/Images")  # into a folder
    assert (home / "Images" / "rapport-final.odt").exists()
    touch(home / "Documents" / "rapport-final.odt")
    with pytest.raises(ToolError, match="existe déjà"):
        files.move_path("~/Documents/rapport-final.odt", "~/Images")
    with pytest.raises(ToolError, match="introuvable"):
        files.move_path("~/Documents/absent.odt", "x.odt")
    with pytest.raises(ToolError, match="destination introuvable"):
        files.move_path("~/Documents/rapport-final.odt", "~/Nulle/part.odt")


def test_write_text_file(home, monkeypatch):
    """Instead of a command typed in a terminal (seen in « bugs symbolicals »): created, replaced
    (the old text kept), added to; never outside the home folder nor a hidden or office file."""
    monkeypatch.setenv("XDG_STATE_HOME", str(home / ".local" / "state"))
    path = home / "symbolical" / "bugs.md"
    with pytest.raises(ToolError, match="dossier introuvable"):
        files.write_text_file("~/symbolical/bugs.md", "# Bugs\n")
    path.parent.mkdir()
    assert files.write_text_file("~/symbolical/bugs.md", "# Bugs\n") == (
        "Fichier créé : ~/symbolical/bugs.md (7 caractères)"
    )
    with pytest.raises(ToolError, match=r"existe déjà.*replace"):
        files.write_text_file("~/symbolical/bugs.md", "autre")
    said = files.write_text_file("~/symbolical/bugs.md", "# Bugs\n#44\n", mode="replace")
    assert said.startswith("Texte remplacé : ~/symbolical/bugs.md (ancien texte gardé : ~/.local/state/")
    assert path.read_text(encoding="utf-8") == "# Bugs\n#44\n"
    kept = home / said.split("ancien texte gardé : ~/")[1].rstrip(")")
    assert kept.read_text(encoding="utf-8") == "# Bugs\n"
    path.write_text("# Bugs", encoding="utf-8")  # no line end: one added before the new text
    assert files.write_text_file("~/symbolical/bugs.md", "#37", mode="append").startswith("Texte ajouté")
    assert path.read_text(encoding="utf-8") == "# Bugs\n#37"
    assert files.write_text_file("~/Documents/new.txt", "a", mode="append").startswith("Fichier créé")
    with pytest.raises(ToolError, match="introuvable"):
        files.write_text_file("~/Documents/absent.txt", "a", mode="replace")
    with pytest.raises(ToolError, match="pas un fichier texte"):
        files.write_text_file("~/Documents/rapport.odt", "a")
    with pytest.raises(ToolError, match="caché"):
        files.write_text_file("~/.bashrc.txt", "a")
    with pytest.raises(ToolError, match="hors du dossier personnel"):
        files.write_text_file("/tmp/x.txt", "a")
    assert not list(path.parent.glob(".*orapheo-tmp"))


def test_create_folder(home):
    assert files.create_folder("documents/Sortie musée") == "Dossier créé : ~/Documents/Sortie musée"
    assert (home / "Documents" / "Sortie musée").is_dir()
    assert (
        files.create_folder("~/Documents/Sortie musée") == "Le dossier existe déjà : ~/Documents/Sortie musée"
    )
    files.create_folder("~/Documents/Cours/2026/Mars")  # the missing folders above too
    assert (home / "Documents" / "Cours" / "2026" / "Mars").is_dir()
    touch(home / "Documents" / "notes")
    with pytest.raises(ToolError, match="un fichier porte déjà ce nom"):
        files.create_folder("~/Documents/notes")
    with pytest.raises(ToolError, match="caché"):
        files.create_folder("~/.config/x")
    with pytest.raises(ToolError, match="dossier personnel lui-même"):
        files.create_folder("~")


def test_copy_file_or_folder(home, tmp_path):
    original = touch(home / "Documents" / "Compte rendu.odt", text="v1")
    (home / "Documents" / "Sortie musée").mkdir()
    out = files.copy_path("~/Documents/Compte rendu.odt", "~/Documents/Sortie musée")
    assert out == "Copié : ~/Documents/Compte rendu.odt → ~/Documents/Sortie musée/Compte rendu.odt"
    assert (home / "Documents" / "Sortie musée" / "Compte rendu.odt").read_text(encoding="utf-8") == "v1"
    assert original.read_text(encoding="utf-8") == "v1"  # the original stays
    files.copy_path("~/Documents/Compte rendu.odt", "Compte rendu 2.odt")  # a bare name: beside it
    assert (home / "Documents" / "Compte rendu 2.odt").exists()
    with pytest.raises(ToolError, match="existe déjà"):
        files.copy_path("~/Documents/Compte rendu.odt", "~/Documents/Sortie musée")
    with pytest.raises(ToolError, match=r"introuvable.*Compte rendu\.odt"):  # near names given
        files.copy_path("~/Documents/Conte rendu.odt", "~/Images")
    with pytest.raises(ToolError, match="destination introuvable"):
        files.copy_path("~/Documents/Compte rendu.odt", "~/Nulle/part.odt")
    (home / "Documents" / "Classement 2023").mkdir()
    with pytest.raises(
        ToolError, match=r"dossier introuvable : ~/Documents/Classement 2024\. Noms proches.*2023/"
    ):
        files.copy_path(
            "~/Documents/Compte rendu.odt", "~/Documents/Classement 2024"
        )  # not a file « Classement 2024 »
    with pytest.raises(ToolError, match="dossier introuvable"):
        files.copy_path("~/Documents/Compte rendu.odt", "Archives/")
    assert not (home / "Documents" / "Classement 2024").exists()
    files.copy_path("~/Documents/Sortie musée", "~/Images")  # a whole folder
    assert (home / "Images" / "Sortie musée" / "Compte rendu.odt").exists()
    with pytest.raises(ToolError, match="dans lui-même"):
        files.copy_path("~/Documents", "~/Documents/Sortie musée/Documents")
    touch(home / ".ssh" / "id_rsa")
    with pytest.raises(ToolError, match="caché, non copiable"):  # never where a mail could take it
        files.copy_path("~/.ssh/id_rsa", "~/Documents")
    with pytest.raises(ToolError, match="hors du dossier personnel"):
        files.copy_path("~/Documents/Compte rendu.odt", str(tmp_path))
    touch(tmp_path / "clé" / "photo.jpg")  # from outside (a USB key): allowed
    files.copy_path(str(tmp_path / "clé" / "photo.jpg"), "~/Images")
    assert (home / "Images" / "photo.jpg").exists()


def test_copy_refuses_what_is_too_big(home, monkeypatch):
    touch(home / "Documents" / "film.mkv", size=100)
    monkeypatch.setattr(files, "MAX_COPY_BYTES", 50)
    with pytest.raises(ToolError, match="trop gros"):
        files.copy_path("~/Documents/film.mkv", "~/Images")
    assert not (home / "Images" / "film.mkv").exists()


def test_modifications_stay_in_the_home_folder(home, tmp_path):
    touch(home / ".ssh" / "id_rsa")
    touch(tmp_path / "outside.txt")
    touch(home / "Documents" / "a.txt")
    with pytest.raises(ToolError, match="caché"):
        files.trash_path("~/.ssh/id_rsa")
    with pytest.raises(ToolError, match="caché"):
        files.move_path("~/Documents/a.txt", "~/.config/a.txt")
    with pytest.raises(ToolError, match="hors du dossier personnel"):
        files.trash_path(str(tmp_path / "outside.txt"))
    with pytest.raises(ToolError, match="hors du dossier personnel"):
        files.move_path("~/Documents/a.txt", str(tmp_path))
    with pytest.raises(ToolError, match="dossier personnel lui-même"):
        files.trash_path("~")
    (home / "Documents" / "lien").symlink_to(tmp_path / "outside.txt")
    assert files.modifiable(home / "Documents" / "lien") == home / "Documents" / "lien"  # the link itself


@pytest.mark.skipif(os.name == "nt", reason="Windows: its Recycle Bin (test_windows_files.py)")
def test_trash_uses_gio(home, monkeypatch):
    calls = []

    class Done:
        returncode, stderr = 0, ""

    monkeypatch.setattr(files.shutil, "which", lambda cmd: "/usr/bin/gio")
    monkeypatch.setattr(files.subprocess, "run", lambda cmd, **kw: calls.append(cmd) or Done())
    touch(home / "Documents" / "brouillon.txt")
    assert files.trash_path("documents/brouillon.txt") == "Mis à la corbeille : ~/Documents/brouillon.txt"
    assert calls == [["gio", "trash", "--", str(home / "Documents" / "brouillon.txt")]]


def test_builtin_tools_declare_their_risk():
    import asyncio

    from orapheo.agent import availability
    from orapheo.agent.tools import ToolHub, server_specs
    from orapheo.config import McpConfig

    async def main():
        async with ToolHub(server_specs(McpConfig())) as hub:
            return {t.name: t.risky for t in hub.tools}

    tools = asyncio.run(main())
    assert tools.pop("press_keys", True) is True  # offered when wtype is installed
    assert tools.pop("type_text", True) is True
    assert tools.pop("replace_selection", True) is True
    expected = {
        "web_search": False,
        "open_url": False,
        "search_files": False,
        "open_path": False,
        "read_document": False,
        "save_corrected_copy": False,  # a new file next to the original, never overwritten
        "export_pdf": False,
        "create_folder": False,  # something new, nothing overwritten
        "write_text_file": True,  # may replace a file's text
        "copy_path": False,
        "move_path": True,
        "trash_path": True,
        "launch_app": False,
        "open_project": False,
        "system_status": False,
        "disk_usage": False,
        "service_status": False,
        "network_status": False,
        "list_processes": False,
        "signal_process": True,
        "list_emails": False,
        "read_email": False,
        "reply_email": False,  # opens the answer, does not send it
        "save_attachment": False,  # a new file, nothing replaced
        "session_info": False,
        "lock_screen": False,
        "power_action": True,
        "cancel_power_action": False,
        "keep_awake": False,
        "volume": False,
        "list_windows": False,
        "read_window": False,
        "focus_window": False,
        **dict.fromkeys(("show_numbers", "hide_numbers"), False),
        "act": True,
        "click_number": True,
        "get_selection": False,
        "get_clipboard": False,
        "copy_to_clipboard": False,
        "find_contact": False,
        "compose_email": False,
        "send_email": True,  # leaves the computer, cannot be taken back
        "send_open_email": True,
    }
    for platform in availability.NOT_PORTED:  # names of real tools: a typo would hide nothing
        assert availability.hidden_tools(platform) <= set(expected) | {"press_keys", "type_text"}
    if sys.platform != "linux":  # numbers on the screen: not tried on Windows yet (PLAN 3.41)
        expected = {k: v for k, v in expected.items() if not k.endswith(("_number", "_numbers"))}
    assert tools == expected  # on Windows too: the others are ported


def test_paths_whose_separators_were_lost(home):
    target = home / "workspace" / "surveo" / "target"
    target.mkdir(parents=True)
    touch(home / ".config" / "orapheo" / "config.toml")
    assert resolve_user_path("workspace.surveo.target", home) == target  # « slash » heard as a dot
    assert resolve_user_path("WorkspaceSurveoTarget", home) == target  # « slash » dropped
    assert resolve_user_path("~/workspace/Surveo.Target", home) == target
    assert resolve_user_path(".config.OraPheo", home) == home / ".config" / "orapheo"
    assert (
        resolve_user_path(".config.orapheo.config.toml", home) == home / ".config" / "orapheo" / "config.toml"
    )
    assert resolve_user_path("Documents/rapport.final.pdf", home) == home / "Documents" / "rapport.final.pdf"


def test_paths_with_typographic_dashes_and_spaces(home):
    touch(home / "Documents" / "lettre-mairie.doc")
    touch(home / "Documents" / "Facture – mars.pdf")
    # models copy names from their own answers, written with typographic characters
    assert (
        resolve_user_path("~/Documents/lettre\u2011mairie.doc", home)
        == home / "Documents" / "lettre-mairie.doc"
    )
    assert (
        resolve_user_path("Documents/Facture - mars.pdf", home) == home / "Documents" / "Facture – mars.pdf"
    )
    assert (
        resolve_user_path("Documents/Facture\u00a0– mars.pdf", home)
        == home / "Documents" / "Facture – mars.pdf"
    )


def test_an_application_driven_in_its_window_started_with_its_agents_variables(monkeypatch, tmp_path):
    """open_path on a document for WordCraft driven in its window: the application started with
    what lets its agents in (connectors.py); any other program without it."""
    for name in ("CRAFT_MCP_DIR", "CRAFT_FLAGS"):  # the session may have them (window mode on)
        monkeypatch.delenv(name, raising=False)
    from orapheo import connectors
    from orapheo.config import DesktopConfig
    from orapheo.mcp_servers import _common

    App = applications.App
    word = App("ai.storyteller.wordcraft.desktop", Path("/x/wordcraft.desktop"), "WordCraft")
    settings = DesktopConfig(apps={"word_processor": word.id}, app_windows=["wordcraft"])
    monkeypatch.setattr(_common, "desktop_settings", lambda: settings)
    monkeypatch.setattr(connectors, "server_command", lambda connector, app: ["/c/wordcraft-cli"])
    monkeypatch.setattr(connectors, "agents_dir", lambda: tmp_path / "agents")
    env = _common.launch_env(word)
    assert "AI-MCP" in env["CRAFT_FLAGS"].split(",") and env["CRAFT_MCP_DIR"].endswith("agents")
    other = App("org.gnome.TextEditor.desktop", Path("/x/te.desktop"), "Éditeur de texte")
    assert "CRAFT_MCP_DIR" not in _common.launch_env(other)
    assert "CRAFT_MCP_DIR" not in _common.launch_env()


def test_office_documents_opened_by_the_application_chosen_for_their_kind():
    """A .docx is the word processor's (the system default, OnlyOffice here, is not asked)."""
    assert apps.role_for("/d/lettre.docx").key == "word_processor"
    assert apps.role_for("/d/LETTRE.DOC").key == "word_processor"
    assert apps.role_for("/d/a.odt").key == "word_processor"
    assert apps.role_for("/d/budget.xlsx").key == "spreadsheet"
    assert apps.role_for("/d/cours.pptx").key == "presentation"
    assert apps.role_for("/d/notes.txt").key == "text_editor"
    assert apps.role_for("/d/photo.png") is None


def test_waits_until_the_window_driven_by_its_tools_can_be_reached(monkeypatch, tmp_path):
    from orapheo import connectors
    from orapheo.config import DesktopConfig

    word = applications.App("ai.storyteller.wordcraft.desktop", Path("/x/wordcraft.desktop"), "WordCraft")
    settings = DesktopConfig(apps={"word_processor": word.id}, app_windows=["wordcraft"])
    monkeypatch.setattr(apps, "desktop_settings", lambda: settings)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(apps, "AGENTS_WAIT_S", 0.3)
    since = time.time()
    (tmp_path / "wordcraft").mkdir()
    assert "ne joignent pas encore" in apps.wait_for_agents(word, since)  # never written
    (tmp_path / "wordcraft" / "agent-connection.json").write_text("{}")
    assert "pilotée par les outils de WordCraft" in apps.wait_for_agents(word, since)
    assert apps.wait_for_agents(applications.App("x.desktop", Path("/x"), "X"), since) == ""
    settings.app_windows = []
    assert apps.wait_for_agents(word, since) == ""
    assert connectors.window_ready(connectors.WORDCRAFT, time.time() + 60) is False  # an older one
