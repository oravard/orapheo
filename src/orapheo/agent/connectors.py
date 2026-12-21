"""Applications' tools offered on demand (connectors).

Every tool definition goes to the model on each turn: an application's server (WordCraft's has
19 tools, about 2,600 tokens) would weigh on every request, also those that never use it.
Such a server's tools are kept back: the model sees one line of catalog per application in the
description of ``use_app``, and calling it adds that application's tools for the rest of the
request. A request naming the application, or said in front of its window, gets them at once.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from orapheo.agent.tools import Tool
from orapheo.agent.trust import NOT_ADDED, WHERE
from orapheo.userdirs import normalize

if TYPE_CHECKING:
    from orapheo.agent.tools import ServerSpec

USE_APP_TOOL = "use_app"
CONNECTOR_SERVER = "agent"  # permissions category, as the plan's tools
MAX_INSTRUCTIONS = 2500  # of what the application's server says of its use


def catalog_line(spec: ServerSpec, *, awaiting: bool = False) -> str:
    line = f"- {spec.name} : {spec.description or f'outils de l’application {spec.name}'}"
    if not awaiting:
        return line
    if spec.offer_only:
        return line + " (indisponible : l'utilisateur peut l'ajouter)"
    return line + " (indisponible : attend l'accord de l'utilisateur)"


def awaiting_text(name: str, why: str) -> str:
    """What ``use_app`` answers for a server the user added and has not approved (agent/trust.py),
    or one of the catalog they could add (catalog.py)."""
    if why == NOT_ADDED:
        return (
            f"Les outils de {name} ne sont pas disponibles : l'application est installée, mais son "
            f"serveur d'outils n'est pas ajouté. Dis à l'utilisateur qu'il peut l'ajouter dans {WHERE} "
            "(« Ajouter… »). Ne fais pas comme si tu pouvais le faire autrement."
        )
    return (
        f"Les outils de {name} ne sont pas disponibles : ce serveur d'outils, ajouté par "
        f"l'utilisateur, n'est lancé qu'avec son accord ({why}). Dis-lui qu'il peut l'approuver "
        f"dans {WHERE} (« J'ai confiance »). Ne fais pas comme si tu pouvais le faire autrement."
    )


def use_app_spec(specs: list[ServerSpec], awaiting: list[ServerSpec] | None = None) -> Tool:
    """The tool adding an application's tools; its description is the catalog (``awaiting``:
    servers the user has not approved yet, said unavailable)."""
    awaiting = awaiting or []
    lines = [catalog_line(s) for s in specs] + [catalog_line(s, awaiting=True) for s in awaiting]
    return Tool(
        USE_APP_TOOL,
        "Rendre disponibles les outils d'une application, pour le reste de la demande. À appeler "
        "dès que la demande concerne l'une d'elles (ses outils agissent dans l'application, plus "
        "sûrement que par ses fenêtres). Applications :\n" + "\n".join(lines),
        {
            "type": "object",
            "properties": {"app": {"type": "string", "enum": [s.name for s in specs + awaiting]}},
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
    spec: ServerSpec,
    tools: list[str],
    instructions: str = "",
    *,
    hands_free: bool = False,
    kinds: set[str] | frozenset[str] = frozenset(),
) -> str:
    """What ``use_app`` answers, and the request carries when the application was activated in
    advance: the tools now offered, when to prefer them (``hands_free``: for a request said
    hands-free; ``kinds``: of its documents open, ``ServerSpec.tool_kinds``), how the
    application wants them used."""
    text = f"Outils de {spec.name} disponibles : {', '.join(tools)}."
    if spec.advice:
        text += f" {spec.advice}"
    text += "".join(f" {spec.kind_advice[k]}" for k in sorted(kinds) if spec.kind_advice.get(k))
    if hands_free and spec.hands_free:
        text += f" {spec.hands_free}"
    if instructions:
        if len(instructions) > MAX_INSTRUCTIONS:
            instructions = instructions[:MAX_INSTRUCTIONS] + " […]"
        text += f"\nMode d'emploi donné par l'application :\n{instructions}"
    return text


# --- saving in an application's window ------------------------------------------------------

SAVE_WORDS = re.compile(r"\b(enregistr|sauvegard|sauve)")


def save_keys(keys: str) -> bool:
    """« ctrl+s », « Ctrl + Maj + S »: saving (or saving under another name)."""
    from orapheo.desktop.keys import KeyNameError, parse

    try:
        return any("ctrl" in mods and key.lower() == "s" for mods, key in parse(keys))
    except KeyNameError:
        return False


def save_asked(*texts: str) -> bool:
    """The request (or a step of the user's macro) says to save."""
    return any(SAVE_WORDS.search(normalize(t)) for t in texts if t)


# applications driven by a server whose window saves the user's document by Ctrl+S, without a
# saving tool: the keys go only when the request says to save (as WordCraft's)
SAVING_WINDOWS = ("Symbolical",)


def saving_app(window: str | None, windows: list[Any] | None) -> str | None:
    """The application with tools of its own (WordCraft, ``SAVING_WINDOWS``) whose window keys
    sent with ``press_keys(window=…)`` reach: the window named, else the one in front. None when
    unknown."""
    from orapheo.connectors import CONNECTORS

    names = [c.name for c in CONNECTORS] + list(SAVING_WINDOWS)

    def owner(title: str, app_id: str = "") -> str | None:
        for app in names:
            name = _compact(app)
            if name in _compact(app_id) or _compact(title).endswith(name):
                return app
            if normalize(title).startswith(normalize(app) + ":"):  # « Symbolical: feuille.sbl »
                return app
        return None

    if window:
        wanted = normalize(window)
        aimed = [w for w in windows or [] if wanted and wanted in normalize(w.title)]
        return next(filter(None, (owner(w.title, w.app_id) for w in aimed)), None) or (
            next((n for n in names if _compact(n) in _compact(window)), None)
        )
    front = next((w for w in windows or [] if w.active), None)
    return owner(front.title, front.app_id) if front is not None else None


def unasked_save_text(app: str) -> str:
    return (
        f"Touches non envoyées : enregistrer un document de {app} revient à l'utilisateur, sauf "
        "quand sa demande le dit (« enregistre… », « sauvegarde… »). Dis-lui que le document est "
        "modifié à l'écran et qu'il peut l'enregistrer avec Ctrl+S."
    )


# --- accepting a proposal (the editor's diff) ----------------------------------------------------

ACCEPT_WORDS = re.compile(r"\b(valid|appliqu|accept|apply|approv)")
# a refusal, or a negation: « n'applique pas », « abandonne », « don't apply »
NOT_ACCEPTED = re.compile(
    r"\b(abandon|annul|refus|rejet|ecart|discard|reject|cancel|drop)|\bn'|\b(ne|pas|jamais|not|never|dont|don't)\b"
)


def accept_asked(*texts: str) -> bool:
    """The request (or a step of the user's macro) says to accept what was proposed, and nothing
    in it refuses or negates."""
    return any(
        ACCEPT_WORDS.search(found) and not NOT_ACCEPTED.search(found)
        for found in map(normalize, filter(None, texts))
    )


EDITOR_PLACE = "dans la vue de différences de l'éditeur"


def unaccepted_text(tool: str, same_request: bool, place: str = "") -> str:
    """``place``: where the proposal waits (``ServerSpec.proposal_place``), the editor's diff view
    by default."""
    place = place or EDITOR_PLACE
    if same_request:
        return (
            f"{tool} non appelé : la proposition vient d'être faite dans cette demande. L'utilisateur la "
            f"regarde d'abord {place}, puis dit « valide » ou « abandonne » dans une demande suivante "
            "(ou clique lui-même). Dis-lui combien de modifications sont proposées."
        )
    return (
        f"{tool} non appelé : accepter une proposition revient à l'utilisateur, quand sa demande le dit "
        f"(« valide », « applique », « accepte ») ; « abandonne » l'abandonne. Dis-lui que la proposition "
        f"attend {place}."
    )


def unasked_save_tool_text(tool: str) -> str:
    return (
        f"{tool} non appelé : enregistrer le document de l'utilisateur à sa place revient à lui, "
        "sauf quand sa demande le dit (« enregistre… », « sauvegarde… »). Dis-lui que le document "
        "est modifié à l'écran, et qu'il peut l'enregistrer avec Ctrl+S ou te le demander."
    )


def kinds_text(spec: ServerSpec, kinds: set[str], tools: list[str]) -> str:
    """Told during a request when documents of new kinds are open in the application (a
    spreadsheet opened in LibreOffice): their tools, offered from now on, and how to use them."""
    text = (
        f"Document {', '.join(sorted(kinds))} ouvert dans {spec.name} : outils ajoutés : {', '.join(tools)}."
    )
    return text + "".join(f" {spec.kind_advice[k]}" for k in sorted(kinds) if spec.kind_advice.get(k))
