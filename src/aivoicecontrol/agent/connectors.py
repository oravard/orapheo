"""Applications' tools offered on demand (connectors).

Every tool definition goes to the model on each turn: an application's server (WordCraft's has
19 tools, about 2,600 tokens) would weigh on every request, also those that never use it.
Such a server's tools are kept back: the model sees one line of catalog per application in the
description of ``use_app``, and calling it adds that application's tools for the rest of the
request. A request naming the application, or said in front of its window, gets them at once.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from aivoicecontrol.agent.tools import Tool
from aivoicecontrol.userdirs import normalize

if TYPE_CHECKING:
    from aivoicecontrol.agent.tools import ServerSpec

USE_APP_TOOL = "use_app"
CONNECTOR_SERVER = "agent"  # permissions category, as the plan's tools
MAX_INSTRUCTIONS = 2500  # of what the application's server says of its use


def catalog_line(spec: ServerSpec) -> str:
    return f"- {spec.name} : {spec.description or f'outils de l’application {spec.name}'}"


def use_app_spec(specs: list[ServerSpec]) -> Tool:
    """The tool adding an application's tools; its description is the catalog."""
    return Tool(
        USE_APP_TOOL,
        "Rendre disponibles les outils d'une application, pour le reste de la demande. À appeler "
        "dès que la demande concerne l'une d'elles (ses outils agissent dans l'application, plus "
        "sûrement que par ses fenêtres). Applications :\n" + "\n".join(catalog_line(s) for s in specs),
        {
            "type": "object",
            "properties": {"app": {"type": "string", "enum": [s.name for s in specs]}},
            "required": ["app"],
        },
        CONNECTOR_SERVER,
        risky=False,
    )


def _compact(text: str) -> str:
    """« Word Craft », « word-craft » and « WordCraft » alike."""
    return re.sub(r"[^a-z0-9]", "", normalize(text))


def named(text: str, spec: ServerSpec) -> bool:
    """``text`` (a request, a window title) names the application."""
    found = _compact(text)
    return any(len(k) >= 4 and k in found for k in map(_compact, [spec.name, *spec.keywords]))


def activation_text(
    spec: ServerSpec, tools: list[str], instructions: str = "", *, hands_free: bool = False
) -> str:
    """What ``use_app`` answers, and the request carries when the application was activated in
    advance: the tools now offered, when to prefer them (``hands_free``: for a request said
    hands-free), how the application wants them used."""
    text = f"Outils de {spec.name} disponibles : {', '.join(tools)}."
    if spec.advice:
        text += f" {spec.advice}"
    if hands_free and spec.hands_free:
        text += f" {spec.hands_free}"
    if instructions:
        if len(instructions) > MAX_INSTRUCTIONS:
            instructions = instructions[:MAX_INSTRUCTIONS] + " […]"
        text += f"\nMode d'emploi donné par l'application :\n{instructions}"
    return text
