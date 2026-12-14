"""Applications recommended for each kind of generic request (« ouvre le navigateur »…).

Not every application can be controlled: the assistant reads a window through its
accessibility tree, which some programs do not publish (COSMIC's own applications for now) or
only partly. The recommended ones publish a complete tree: when installed, they answer the
generic requests instead of the system default (a computer often has several browsers).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

SYSTEM = "system"  # choice: the system's default application for this kind of content


@dataclass(frozen=True)
class Role:
    key: str
    label: str  # shown in the settings
    words: frozenset[str]  # generic requests (folded: lower case, no accents)
    mime: str  # the system default is looked up for this type
    category: str  # freedesktop category of the alternatives
    recommended: tuple[str, ...]  # launcher ids, in order of preference (package, then Flatpak)
    install: str  # what to install
    # documents it opens, besides those of ``mime`` (« .docx » for the word processor: the
    # application chosen for the role opens them, not the system default)
    extensions: tuple[str, ...] = ()


ROLES = (
    Role(
        "browser", "Navigateur web",
        frozenset({"navigateur", "navigateur web", "navigateur internet", "internet", "browser",
                   "web browser", "le web"}),
        "x-scheme-handler/https", "WebBrowser",
        ("org.mozilla.firefox.desktop", "firefox.desktop"), "Firefox",
    ),
    Role(
        "word_processor", "Traitement de texte",
        frozenset({"traitement de texte", "texteur", "word", "microsoft word"}),
        "application/vnd.oasis.opendocument.text", "WordProcessor",
        ("libreoffice-writer.desktop", "org.libreoffice.LibreOffice.writer.desktop"), "LibreOffice Writer",
        (".odt", ".docx", ".doc", ".rtf", ".docm", ".dotx", ".ott"),
    ),
    Role(
        "spreadsheet", "Tableur",
        frozenset({"tableur", "feuille de calcul", "excel", "microsoft excel"}),
        "application/vnd.oasis.opendocument.spreadsheet", "Spreadsheet",
        ("libreoffice-calc.desktop", "org.libreoffice.LibreOffice.calc.desktop"), "LibreOffice Calc",
        (".ods", ".xlsx", ".xls", ".xlsm", ".ots"),
    ),
    Role(
        "presentation", "Présentations",
        frozenset({"presentation", "diaporama", "powerpoint", "microsoft powerpoint"}),
        "application/vnd.oasis.opendocument.presentation", "Presentation",
        ("libreoffice-impress.desktop", "org.libreoffice.LibreOffice.impress.desktop"), "LibreOffice Impress",
        (".odp", ".pptx", ".ppt", ".ppsx", ".otp"),
    ),
    Role(
        "mail", "Messagerie",
        frozenset({"messagerie", "mail", "mails", "courriel", "courriels", "email", "e-mail", "client mail"}),
        "x-scheme-handler/mailto", "Email",
        ("net.thunderbird.Thunderbird.desktop", "org.mozilla.Thunderbird.desktop", "thunderbird.desktop"),
        "Thunderbird",
    ),
    Role(
        "text_editor", "Éditeur de texte",
        frozenset({"editeur de texte", "editeur de textes", "text editor", "bloc-notes", "bloc notes"}),
        "text/plain", "TextEditor",
        ("org.gnome.TextEditor.desktop", "org.kde.kwrite.desktop"), "Éditeur de texte de GNOME",
    ),
    Role(
        "file_manager", "Gestionnaire de fichiers",
        frozenset({"gestionnaire de fichiers", "explorateur de fichiers", "explorateur", "fichiers",
                   "file manager", "files"}),
        "inode/directory", "FileManager",
        ("org.gnome.Nautilus.desktop",), "Fichiers de GNOME (Nautilus)",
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
