"""What the assistant cannot do yet on this system.

The Windows version is being ported server by server: the tools not ported yet are not offered
to the model (some would fail, some would misbehave: a search through the whole home folder),
and the model is told what it cannot do, so that it says so instead of improvising another
way (a command line, keyboard shortcuts). Remove an entry once its tools work on Windows.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass


@dataclass(frozen=True)
class Capability:
    what: str  # for the model, as the user would ask it
    tools: tuple[str, ...]


NOT_PORTED: dict[str, tuple[Capability, ...]] = {
    "win32": (
        Capability(
            "chercher, ouvrir, créer, copier, déplacer ou mettre à la corbeille des fichiers et dossiers",
            ("search_files", "open_path", "create_folder", "copy_path", "move_path", "trash_path"),
        ),
        Capability("lancer une application ou ouvrir un projet", ("launch_app", "open_project")),
        Capability(
            "lire, corriger ou convertir en PDF un document",
            ("read_document", "save_corrected_copy", "export_pdf"),
        ),
        Capability(
            "verrouiller l'écran, mettre en veille, éteindre, redémarrer ou empêcher la mise en veille",
            ("session_info", "lock_screen", "power_action", "cancel_power_action", "keep_awake"),
        ),
        Capability("régler le volume du son", ("volume",)),
        Capability("l'état des services du système", ("service_status",)),
        Capability(
            "lire, écrire ou répondre à des mails, chercher un contact",
            (
                "list_emails",
                "read_email",
                "reply_email",
                "find_contact",
                "compose_email",
                "send_email",
                "send_open_email",
            ),
        ),
        Capability(
            "lire les fenêtres ouvertes ou y agir (cliquer, écrire, changer de fenêtre, appuyer sur des "
            "touches), lire la sélection ou le presse-papiers",
            (
                "list_windows",
                "read_window",
                "focus_window",
                "act",
                "press_keys",
                "type_text",
                "get_selection",
                "get_clipboard",
                "replace_selection",
                "copy_to_clipboard",
            ),
        ),
    ),
}

SYSTEM_NAMES = {"win32": "Windows", "darwin": "macOS"}


def system_name(platform: str = sys.platform) -> str:
    return SYSTEM_NAMES.get(platform, "Linux")


def not_ported(platform: str = sys.platform) -> tuple[Capability, ...]:
    return NOT_PORTED.get(platform, ())


def hidden_tools(platform: str = sys.platform) -> set[str]:
    """Tools not offered on this system, even when their server starts."""
    return {tool for capability in not_ported(platform) for tool in capability.tools}


def unavailable_rule(platform: str = sys.platform) -> str:
    """For the system prompt; empty when everything is ported."""
    capabilities = not_ported(platform)
    if not capabilities:
        return ""
    system = system_name(platform)
    return (
        f"\nPas encore possible dans la version {system} de l'assistant : "
        + " ; ".join(c.what for c in capabilities)
        + f". À une telle demande, réponds simplement que ce n'est pas encore possible sous {system}, "
        "sans chercher un autre moyen (ligne de commande, raccourcis clavier, autre outil)."
    )
