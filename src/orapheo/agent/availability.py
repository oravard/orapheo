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
    "win32": (),  # everything ported (December 2026)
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
