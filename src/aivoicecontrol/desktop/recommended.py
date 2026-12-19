"""Applications recommended for each kind of generic request (« ouvre le navigateur »…).

Not every application can be controlled: the assistant reads a window through its
accessibility tree, which some programs do not publish (COSMIC's own applications for now) or
only partly. The recommended ones publish a complete tree: when installed, they answer the
generic requests instead of the system default (a computer often has several browsers).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from aivoicecontrol.translations import N_

SYSTEM = "system"  # choice: the system's default application for this kind of content
# choice shown for the mail (« Messagerie »), never stored in ``apps``: Gmail in the browser, used
# when the settings name its account (DesktopConfig.gmail)
GMAIL = "gmail"


@dataclass(frozen=True)
class Role:
    key: str
    label: str  # shown in the settings (translated there)
    words: frozenset[str]  # generic requests (folded: lower case, no accents)
    mime: str  # the system default is looked up for this type
    category: str  # freedesktop category of the alternatives
    recommended: tuple[str, ...]  # launcher ids, in order of preference (package, then Flatpak)
    install: str  # what to install (translated where shown)
    # documents it opens, besides those of ``mime`` (« .docx » for the word processor: the
    # application chosen for the role opens them, not the system default)
    extensions: tuple[str, ...] = ()


ROLES = (
    Role(
        "browser", N_("Navigateur web"),
        frozenset({"navigateur", "navigateur web", "navigateur internet", "internet", "browser",
                   "web browser", "le web", "the browser", "the web"}),
        "x-scheme-handler/https", "WebBrowser",
        ("org.mozilla.firefox.desktop", "firefox.desktop"), "Firefox",
    ),
    Role(
        "word_processor", N_("Traitement de texte"),
        frozenset({"traitement de texte", "texteur", "word", "microsoft word", "word processor"}),
        "application/vnd.oasis.opendocument.text", "WordProcessor",
        ("libreoffice-writer.desktop", "org.libreoffice.LibreOffice.writer.desktop"), "LibreOffice Writer",
        (".odt", ".docx", ".doc", ".rtf", ".docm", ".dotx", ".ott"),
    ),
    Role(
        "spreadsheet", N_("Tableur"),
        frozenset({"tableur", "feuille de calcul", "excel", "microsoft excel", "spreadsheet"}),
        "application/vnd.oasis.opendocument.spreadsheet", "Spreadsheet",
        ("libreoffice-calc.desktop", "org.libreoffice.LibreOffice.calc.desktop"), "LibreOffice Calc",
        (".ods", ".xlsx", ".xls", ".xlsm", ".ots"),
    ),
    Role(
        "presentation", N_("Présentations"),
        frozenset({"presentation", "diaporama", "powerpoint", "microsoft powerpoint", "slideshow", "slides"}),
        "application/vnd.oasis.opendocument.presentation", "Presentation",
        ("libreoffice-impress.desktop", "org.libreoffice.LibreOffice.impress.desktop"), "LibreOffice Impress",
        (".odp", ".pptx", ".ppt", ".ppsx", ".otp"),
    ),
    Role(
        "mail", N_("Messagerie"),
        frozenset({"messagerie", "mail", "mails", "courriel", "courriels", "email", "e-mail", "client mail",
                   "mail client", "email client"}),
        "x-scheme-handler/mailto", "Email",
        ("net.thunderbird.Thunderbird.desktop", "org.mozilla.Thunderbird.desktop", "thunderbird.desktop"),
        "Thunderbird",
    ),
    Role(
        "text_editor", N_("Éditeur de texte"),
        frozenset({"editeur de texte", "editeur de textes", "text editor", "bloc-notes", "bloc notes",
                   "notepad"}),
        "text/plain", "TextEditor",
        ("org.gnome.TextEditor.desktop", "org.kde.kwrite.desktop"), N_("Éditeur de texte de GNOME"),
    ),
    Role(
        "image_editor", N_("Retouche d'images"),
        frozenset({"retouche", "retouche photo", "retouche photos", "retouche d'images", "retouche d'image",
                   "retouche des images", "editeur d'images", "editeur d'image", "editeur photo",
                   "editeur de photos", "photoshop", "image editor", "photo editor", "image editing"}),
        "image/x-xcf", "RasterGraphics",
        ("org.gimp.GIMP.desktop", "gimp.desktop", "gimp_gimp.desktop"), "GIMP",
        (".xcf",),  # its own documents only: a photo still opens in the image viewer
    ),
    Role(
        "file_manager", N_("Gestionnaire de fichiers"),
        frozenset({"gestionnaire de fichiers", "explorateur de fichiers", "explorateur", "fichiers",
                   "file manager", "files", "file explorer"}),
        "inode/directory", "FileManager",
        ("org.gnome.Nautilus.desktop",), N_("Fichiers de GNOME (Nautilus)"),
    ),
)  # fmt: skip
ROLES_BY_KEY = {role.key: role for role in ROLES}


def recommended_installed(role: Role, installed: set[str]) -> str | None:
    """The first recommended application installed here, if any."""
    return next((app_id for app_id in role.recommended if app_id in installed), None)


def chosen_app(
    role: Role, choices: dict[str, str], installed: set[str], system_default: Callable[[], str | None]
) -> str | None:
    """The application answering this role's generic requests.

    ``choices[role.key]``: an application id chosen by the user, or ``SYSTEM``; unset: the
    recommended application when installed, else the system default.
    """
    choice = choices.get(role.key, "")
    if choice and choice != SYSTEM and choice in installed:
        return choice
    if choice != SYSTEM and (recommended := recommended_installed(role, installed)):
        return recommended
    return system_default()
