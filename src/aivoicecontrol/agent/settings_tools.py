"""The assistant's own settings, changed by voice: punctuation, translated dictation, answers
read aloud, voice, language model, what the current model may do, applications answering generic requests.

An MCP server run inside the application (not a subprocess): its tools act on the running
service and the configuration in memory, applied at once and saved. Changing the model or
its permissions changes what the assistant may do: these tools are always confirmed
(agent/permissions.py, ALWAYS_CONFIRM), whatever the settings say.

Not offered by voice: what a spoken word cannot carry well (dictation vocabulary: added
precisely when the transcription gets it wrong), keys, devices, API keys.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal, Protocol

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from aivoicecontrol.mcp_servers._common import OPENS, READ_ONLY
from aivoicecontrol.userdirs import normalize

if TYPE_CHECKING:
    from aivoicecontrol.agent.llm import LlmClient
    from aivoicecontrol.config import Config

PUNCTUATION = {"dictee": "dictée (« virgule », « point »…)", "auto": "automatique"}
# Translated dictation's targets, as the model names them (dictation/translate.py)
TRANSLATIONS = {
    "aucune": "",
    "anglais": "en",
    "français": "fr",
    "allemand": "de",
    "espagnol": "es",
    "italien": "it",
    "néerlandais": "nl",
    "portugais": "pt",
}
LEVEL_LABELS = {
    "deny": "interdites",
    "confirm": "avec confirmation",
    "allow": "sans confirmation",
}


class Controls(Protocol):
    """The running service, as these tools see it."""

    config: Config

    def set_punctuation(self, mode: str) -> None: ...

    def set_translation(self, target: str) -> None: ...

    def set_speech(self, enabled: bool) -> str: ...

    def set_voice(self, voice: str) -> str: ...

    def settings_changed(self) -> None:
        """The configuration changed in memory: save it, update the menu."""


def write_desktop_settings(config: Config, path: Path) -> None:
    """The ``[desktop]`` settings read by the tool servers at each call (``AIVC_DESKTOP_FILE``)."""
    import dataclasses

    path.write_text(json.dumps(dataclasses.asdict(config.desktop)), encoding="utf-8")


def _translation_label(config: Config) -> str:
    target = config.dictation.translate_to
    if not target or target == config.language:
        return "non (tapée telle que dite)"
    name = next((k for k, v in TRANSLATIONS.items() if v == target), target)
    return f"oui, en {name}"


def _voices(config: Config) -> dict[str, str]:
    from aivoicecontrol.tts import voices

    return voices(config)


def _chosen_name(config: Config, role_key: str) -> str:
    """The application answering a role with these settings (the system default included)."""
    from aivoicecontrol.desktop.applications import default_app_id, installed_apps
    from aivoicecontrol.desktop.recommended import ROLES_BY_KEY, chosen_app

    if role_key == "mail" and config.desktop.gmail.strip():
        return "Gmail (dans le navigateur)"
    role = ROLES_BY_KEY[role_key]
    installed = installed_apps()
    app_id = chosen_app(
        role, config.desktop.apps, {a.id for a in installed}, lambda: default_app_id(role.mime)
    )
    return next((a.name for a in installed if a.id == app_id), "aucune")


def build_server(
    controls: Controls, llm: LlmClient | None = None, desktop_file: Path | None = None
) -> MCPServer:
    server = MCPServer("assistant", log_level="WARNING")
    config = controls.config

    def changed() -> None:
        controls.settings_changed()

    def risky_level(model: str) -> str:
        from aivoicecontrol.agent.permissions import Policy

        return Policy(config.permissions).level(model, "?", "?", True)

    @server.tool(annotations=READ_ONLY)
    def assistant_settings() -> str:
        """Réglages actuels de l'assistant : ponctuation de la dictée, dictée traduite, réponses \
à voix haute, voix (et voix disponibles), modèles de langage numérotés (le premier est utilisé), \
actions à risque permises au modèle en cours, applications choisies par usage."""
        from aivoicecontrol.desktop.recommended import ROLES

        voices = _voices(config)
        punctuation = config.dictation.punctuation
        lines = [
            f"Ponctuation de la dictée : {PUNCTUATION.get(punctuation, punctuation)}.",
            f"Dictée traduite : {_translation_label(config)}.",
            f"Réponses à voix haute : {'oui' if config.tts.enabled else 'non'} ; voix : "
            f"{voices.get(config.tts.voice, config.tts.voice)}.",
            "Voix disponibles : " + ", ".join(voices.values()) + ".",
            "Modèles de langage (le premier est utilisé, les suivants en secours) :",
        ]
        lines += [f"  {i}. {model}" for i, model in enumerate(config.llm.models, start=1)]
        if config.llm.models:
            current = config.llm.models[0]
            lines.append(f"Actions à risque du modèle en cours : {LEVEL_LABELS[risky_level(current)]}.")
        choices = [f"{role.label.lower()} : {_chosen_name(config, role.key)}" for role in ROLES]
        lines.append("Applications par usage : " + " ; ".join(choices) + ".")
        return "\n".join(lines)

    @server.tool(annotations=OPENS)
    def set_punctuation(
        mode: Annotated[
            Literal["dictee", "auto"],
            Field(description="dictee : ponctuation dite (« virgule », « point ») ; auto : ajoutée seule"),
        ],
    ) -> str:
        """Changer la ponctuation de la dictée."""
        config.dictation.punctuation = mode
        controls.set_punctuation(mode)
        changed()
        return f"Ponctuation de la dictée : {PUNCTUATION[mode]}."

    @server.tool(annotations=OPENS)
    def set_dictation_translation(
        language: Annotated[
            Literal[
                "aucune", "anglais", "français", "allemand", "espagnol", "italien", "néerlandais", "portugais"
            ],
            Field(description="langue dans laquelle la dictée est tapée ; aucune : tapée telle que dite"),
        ],
    ) -> str:
        """Traduire la dictée avant de la taper (le texte dicté part alors chez le fournisseur du \
modèle de langage pour être traduit), ou ne plus la traduire."""
        target = TRANSLATIONS[language]
        if target == config.language:
            target = ""
        config.dictation.translate_to = target
        controls.set_translation(target)
        changed()
        if not target:
            return "Dictée tapée telle que dite, sans traduction."
        return f"Dictée traduite en {language} avant d'être tapée (le texte dicté passe par le modèle)."

    @server.tool(annotations=OPENS)
    def set_speech(
        enabled: Annotated[bool, Field(description="true : lire les réponses à voix haute")],
    ) -> str:
        """Lire ou non les réponses à voix haute (sinon, seulement en notification)."""
        config.tts.enabled = enabled
        problem = controls.set_speech(enabled)
        changed()
        if problem:
            raise ToolError(problem)
        return "Réponses lues à voix haute." if enabled else "Réponses en notification seulement, sans voix."

    @server.tool(annotations=OPENS)
    def set_voice(voice: Annotated[str, Field(description="Nom de la voix, ex. Estelle")]) -> str:
        """Changer la voix de l'assistant (voix disponibles : voir assistant_settings)."""
        voices = _voices(config)
        wanted = normalize(voice).split(" (")[0].strip()
        key = next((k for k, label in voices.items() if wanted in (k, normalize(label).split(" (")[0])), None)
        if key is None:
            raise ToolError(f"voix inconnue : « {voice} ». Voix disponibles : {', '.join(voices.values())}")
        config.tts.voice = key
        problem = controls.set_voice(key)
        changed()
        if problem:
            raise ToolError(problem)
        return f"Voix : {voices[key]}."

    @server.tool(annotations=OPENS)
    def set_model(
        number: Annotated[
            int, Field(description="Numéro du modèle dans la liste de assistant_settings", ge=1)
        ],
    ) -> str:
        """Utiliser un autre modèle de langage, désigné par son numéro (les autres restent en \
secours). Toujours confirmé : les autorisations dépendent du modèle. Prend effet à la demande suivante."""
        models = config.llm.models
        if number > len(models):
            raise ToolError(f"pas de modèle n° {number} : {len(models)} modèle(s) configuré(s)")
        chosen = models[number - 1]
        config.llm.models = [chosen] + [m for m in models if m != chosen]
        if llm is not None:
            llm.models = list(config.llm.models)
        changed()
        risky = LEVEL_LABELS[risky_level(chosen)]
        return f"Modèle utilisé à partir de la prochaine demande : {chosen} (actions à risque : {risky})."

    @server.tool(annotations=OPENS)
    def set_model_permission(
        level: Annotated[
            Literal["deny", "confirm", "allow"],
            Field(description="deny : interdites ; confirm : avec confirmation ; allow : sans confirmation"),
        ],
    ) -> str:
        """Changer ce que le modèle en cours (le n° 1) peut faire des actions à risque (déplacer, \
mettre à la corbeille, agir dans une fenêtre…). Toujours confirmé. Les actions toujours \
confirmées (extinction, arrêt de programmes) le restent."""
        if not config.llm.models:
            raise ToolError("aucun modèle configuré")
        model = config.llm.models[0]
        profile = config.permissions.models.setdefault(model, {})
        profile["risky"] = level
        changed()
        return f"Actions à risque de {model} : {LEVEL_LABELS[level]}."

    @server.tool(annotations=OPENS)
    def set_default_app(
        kind: Annotated[
            Literal[
                "browser",
                "word_processor",
                "spreadsheet",
                "presentation",
                "mail",
                "text_editor",
                "image_editor",
                "file_manager",
            ],
            Field(
                description="Usage : navigateur, traitement de texte, tableur, présentation, messagerie, "
                "éditeur de texte, retouche d'images, gestionnaire de fichiers"
            ),
        ],
        app: Annotated[
            str,
            Field(
                description="Application installée (ex. Chromium), « système » ou « recommandée » ; "
                "pour la messagerie, aussi « Gmail » (dans le navigateur)"
            ),
        ],
    ) -> str:
        """Choisir l'application qui répond aux demandes génériques d'un usage (« ouvre le \
navigateur », un dossier, une adresse web…) : une application installée, celle du système, ou \
la recommandée (lisible par l'assistant)."""
        from aivoicecontrol.desktop.applications import installed_apps
        from aivoicecontrol.desktop.recommended import ROLES_BY_KEY, SYSTEM
        from aivoicecontrol.mcp_servers import apps

        role = ROLES_BY_KEY[kind]
        wanted = normalize(app)
        if kind == "mail" and wanted in ("gmail", "gmail.com", "gmail dans le navigateur"):
            if not config.desktop.gmail.strip():
                raise ToolError(
                    "adresse du compte Gmail inconnue : l'utilisateur la donne dans les réglages "
                    "(onglet Bureau, Messagerie : Gmail)"
                )
            return f"{role.label} : Gmail (dans le navigateur), déjà choisie."
        if wanted in ("systeme", "system", "par defaut", "celle du systeme"):
            config.desktop.apps[kind] = SYSTEM
            done = "l'application du système"
        elif wanted in ("recommandee", "recommended", "la recommandee"):
            config.desktop.apps.pop(kind, None)
            done = "l'application recommandée"
        else:
            matches = apps.find_app(app, installed_apps())
            if not matches:
                raise ToolError(f"aucune application installée ne correspond à « {app} »")
            best = [a for s, a in matches if s >= matches[0][0] - 0.02]
            if len(best) > 1:
                raise ToolError(
                    f"plusieurs applications correspondent : {', '.join(a.name for a in best[:6])}"
                )
            config.desktop.apps[kind] = best[0].id
            done = best[0].name
        if kind == "mail":
            config.desktop.gmail = ""  # another choice than Gmail: the mail goes to the application
        if desktop_file is not None:
            write_desktop_settings(config, desktop_file)
        changed()
        chosen = _chosen_name(config, kind)
        now = f" (soit {chosen})" if chosen != done else ""
        return f"{role.label} : {done}{now}."

    if hasattr(controls, "dictate_for_agent"):

        @server.tool(annotations=OPENS)
        async def dictate(
            new_paragraph: Annotated[
                bool,
                Field(
                    description="true : commencer un nouveau paragraphe (Entrée d'abord), "
                    "ex. « ajoute un paragraphe »"
                ),
            ] = False,
            say_first: Annotated[
                str | None,
                Field(
                    description="Ce que l'utilisateur doit entendre avant de dicter, dit juste avant : "
                    "par exemple le résumé du mail auquel il va répondre"
                ),
            ] = None,
        ) -> str:
            """Faire dicter un texte à l'utilisateur (« le paragraphe que je vais te dicter », « je te \
dicte le texte », « je te dicte la réponse ») : il est tapé dans la fenêtre au premier plan, là où \
est le curseur, au fil de la dictée, sans passer par toi. Avant : ouvrir la fenêtre et placer le \
curseur (press_keys « ctrl+End » pour la fin d'un document, ou act). L'outil rend le texte dicté \
une fois la dictée finie ; ne pas le retaper."""
            import asyncio
            import functools

            if new_paragraph:
                from aivoicecontrol.desktop import keys

                await asyncio.to_thread(keys.press, new_paragraph_keys())
            ask = functools.partial(controls.dictate_for_agent, before=(say_first or "").strip())
            text, how = await asyncio.to_thread(ask)
            return dictation_result(text, how)

    return server


def new_paragraph_keys() -> str:
    """Enter, and in LibreOffice ctrl+M (« clear direct formatting »): a paragraph added after a
    signature (bold, right-aligned) would take its look; harmless after an ordinary paragraph.
    Elsewhere ctrl+M means something else: Enter alone."""
    from aivoicecontrol.desktop import wayland

    try:
        front = wayland.front_window()
    except (wayland.WindowsUnavailable, OSError):
        front = None
    office = front is not None and any(k in front.app_id.lower() for k in ("libreoffice", "soffice"))
    return "Return ctrl+m" if office else "Return"


DICTATION_ENDS = {
    "finished": "l'utilisateur a dit que c'était fini",
    "key": "finie par la touche de dictée",
    "idle": "finie après un long silence",
    "cancelled": "l'utilisateur a abandonné la dictée (la phrase en cours n'est pas tapée)",
    "stopped": "écoute arrêtée",
}


def dictation_result(text: str, how: str) -> str:
    """What the model is told about a dictation it asked for."""
    if how == "busy":
        raise ToolError("une dictée ou une capture est déjà en cours : réessayer quand elle est finie")
    if how == "unavailable":
        raise ToolError("dictée en continu impossible (elle demande Whisper sur cet ordinateur, et le micro)")
    text = text.strip()
    if how == "silent" or not text:
        return "Rien n'a été dicté (personne n'a parlé) : rien n'a été tapé. Le dire à l'utilisateur."
    return (
        f"Dictée terminée ({DICTATION_ENDS.get(how, how)}). Texte tapé dans la fenêtre, déjà en place "
        f"(ne pas le retaper) :\n{text}"
    )
