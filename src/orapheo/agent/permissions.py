"""Per-model permissions: which tools a model may use, and which need the user's confirmation.

Enforced by the application when a tool is called, never by the model. For a given model and
tool, the first setting found wins:

1. the model profile's ``tools`` entry for this tool;
2. the model profile's ``categories`` entry for the tool's category (its server: files, apps…);
3. the global ``tools`` entry for this tool (reading a window: confirmed by default);
4. the model profile's ``safe`` / ``risky`` level;
5. the global ``safe`` / ``risky`` levels (default: safe allowed, risky denied).

A model without a profile thus gets the most restrictive treatment of risky tools.

A global « confirm » kept for losing unsaved work does not apply to the calls of the tool that
lose nothing (``LOSES_NOTHING``: a suspend): the model's own level decides, as for any tool.
``Policy.rule`` says which setting decided, for the confirmation to tell why it is asked.
"""

from __future__ import annotations

import fnmatch
import logging
from typing import Any, Literal

from orapheo.config import PermissionsConfig
from orapheo.translations import N_, tr

log = logging.getLogger(__name__)

# Tools changing what the assistant may do (its model, that model's permissions): confirmed
# every time, whatever the settings, and never approved for the session. Otherwise a model, or
# a web page it reads, could grant itself more rights. So is a work handed over to Claude Code,
# which then acts by itself (agent/delegate.py).
ALWAYS_CONFIRM = frozenset({"set_model", "set_model_permission", "delegate_work"})

Level = Literal["deny", "confirm", "allow"]
LEVELS: tuple[Level, ...] = ("deny", "confirm", "allow")
LABELS = {"deny": N_("interdit"), "confirm": N_("avec confirmation"), "allow": N_("autorisé")}

# Where a level came from (Policy.rule): the profile's tool or category entry, the global tool
# entry, the profile's safe/risky level, the global safe/risky level (a model without a profile).
Source = Literal["tool", "category", "global", "risk", "default", "none"]

# Calls of a tool confirmed for every model that lose no work: the global « confirm » of the tool
# (stopping programs, shutting down) is not theirs. Tool -> (argument, values).
LOSES_NOTHING: dict[str, tuple[str, frozenset[str]]] = {
    "power_action": ("action", frozenset({"suspend", "hibernate"})),
}


def loses_nothing(tool: str, arguments: dict[str, Any] | None) -> bool:
    """A suspend: nothing is closed, unlike a shutdown, a restart or a logout."""
    entry = LOSES_NOTHING.get(tool)
    return entry is not None and isinstance(arguments, dict) and arguments.get(entry[0]) in entry[1]


class Policy:
    def __init__(self, config: PermissionsConfig) -> None:
        self.config = config

    def profile(self, model: str) -> dict[str, Any]:
        """The model's profile: exact id first, then the first matching pattern ("nvidia/*")."""
        models = self.config.models
        if model in models:
            return models[model]
        for pattern, profile in models.items():
            if any(c in pattern for c in "*?[") and fnmatch.fnmatchcase(model, pattern):
                return profile
        return {}

    def level(
        self, model: str, tool: str, category: str, risky: bool, arguments: dict[str, Any] | None = None
    ) -> Level:
        return self.rule(model, tool, category, risky, arguments)[0]

    def rule(
        self, model: str, tool: str, category: str, risky: bool, arguments: dict[str, Any] | None = None
    ) -> tuple[Level, Source]:
        """The level, and the setting it came from. ``arguments``: of the call, when known."""
        profile = self.profile(model)
        risk = "risky" if risky else "safe"
        shared = (self.config.tools or {}).get(tool)
        if shared == "confirm" and loses_nothing(tool, arguments):
            shared = None  # kept for unsaved work: a suspend loses none
        candidates: list[tuple[Any, Source]] = [
            ((profile.get("tools") or {}).get(tool), "tool"),
            ((profile.get("categories") or {}).get(category), "category"),
            (shared, "global"),
            (profile.get(risk), "risk"),
            (getattr(self.config, risk), "default"),
        ]
        for value, source in candidates:
            if value is None:
                continue
            if value in LEVELS:
                return ("confirm" if tool in ALWAYS_CONFIRM and value == "allow" else value), source
            log.warning("Invalid permission level %r for %s (expected deny, confirm or allow)", value, model)
        return "deny", "none"


# Why a confirmation is asked, told in the confirmation window: the settings deciding it.
GLOBAL_REASONS = {
    "read_window": N_(
        "Lire une fenêtre est demandé pour tous les modèles (onglet Bureau, « Demander "
        "avant de lire une fenêtre ») : son contenu est envoyé au fournisseur du modèle."
    ),
    "get_clipboard": N_(
        "Lire le presse-papiers est demandé pour tous les modèles (onglet Bureau, "
        "« Demander avant de lire le presse-papiers ») : il peut contenir un mot de passe."
    ),
    "signal_process": N_(
        "Arrêter un programme est demandé pour tous les modèles, même ceux dont les "
        "actions à risque sont autorisées : du travail non enregistré peut être perdu (onglet "
        "Autorisations, « Demander avant d'arrêter un programme »)."
    ),
    "power_action": N_(
        "Éteindre, redémarrer ou fermer la session est demandé pour tous les modèles, "
        "même ceux dont les actions à risque sont autorisées : du travail non enregistré peut être "
        "perdu (onglet Autorisations, « Demander avant d'éteindre… »)."
    ),
}
# A click or keys that cannot be undone (desktop/irreversible.py), whatever the model's level
IRREVERSIBLE_REASON = N_(
    "Ce qui envoie, supprime ou fait perdre des modifications dans une fenêtre est demandé à chaque "
    "fois, pour tous les modèles (onglet Autorisations, « Demander avant d'envoyer ou de supprimer "
    "dans une fenêtre »)."
)
PAYING_REASON = N_(
    "Payer ou signer est toujours demandé, quels que soient les réglages, et ne s'autorise que dans "
    "cette fenêtre : un « oui » entendu pourrait venir d'une autre personne ou d'une vidéo."
)
ALWAYS_REASON = N_(
    "Changer de modèle ou ses autorisations est toujours demandé, quels que soient les réglages."
)


DELEGATE_REASON = N_(
    "Confier un travail à Claude Code est toujours demandé, quels que soient les réglages : il modifie "
    "les fichiers de ce dossier et y lance des commandes sans autre question. Ces fichiers sont envoyés "
    "à Anthropic, et le travail compte dans votre forfait Claude."
)


def rule_reason(model: str, tool: str, category: str, risky: bool, source: Source) -> str:
    """« Le modèle X fait ses actions à risque avec confirmation (onglet Autorisations). »"""
    if tool == "delegate_work":
        return tr(DELEGATE_REASON)
    if tool in ALWAYS_CONFIRM:
        return tr(ALWAYS_REASON)
    if source == "global":
        if tool in GLOBAL_REASONS:
            return tr(GLOBAL_REASONS[tool])
        return tr(
            "L'outil {tool} est réglé « avec confirmation » pour tous les modèles (section "
            "[permissions.tools] du fichier de configuration)."
        ).format(tool=tool)
    if source == "tool":
        return tr(
            "Le modèle {model} est réglé « avec confirmation » pour l'outil {tool} (fichier de "
            "configuration)."
        ).format(model=model, tool=tool)
    if source == "category":
        return tr(
            "Le modèle {model} est réglé « avec confirmation » pour les outils « {category} » "
            "(fichier de configuration)."
        ).format(model=model, category=category)
    if source == "risk":
        if risky:
            return tr(
                "Le modèle {model} fait ses actions à risque avec confirmation (onglet Autorisations)."
            ).format(model=model)
        return tr(
            "Le modèle {model} fait ses actions sans risque avec confirmation (onglet Autorisations)."
        ).format(model=model)
    if risky:
        return tr(
            "Le modèle {model} n'a pas de réglage à lui : ses actions à risque sont avec confirmation, "
            "comme pour les modèles non listés (onglet Autorisations)."
        ).format(model=model)
    return tr(
        "Le modèle {model} n'a pas de réglage à lui : ses actions sans risque sont avec confirmation, "
        "comme pour les modèles non listés (onglet Autorisations)."
    ).format(model=model)


def stricter_fallbacks(config: PermissionsConfig, models: list[str]) -> list[tuple[str, str]]:
    """The fallback models of ``models`` (all but the first) more restricted than the first one:
    (model, « à risque : avec confirmation »), for the settings to say it."""
    if len(models) < 2:
        return []
    policy = Policy(config)
    rank = {level: i for i, level in enumerate(LEVELS)}

    def levels(model: str) -> dict[str, Level]:
        profile = policy.profile(model)
        out: dict[str, Level] = {}
        for risk in ("safe", "risky"):
            value = profile.get(risk, getattr(config, risk))
            out[risk] = value if value in LEVELS else "deny"
        return out

    main = levels(models[0])
    stricter = []
    for model in dict.fromkeys(models[1:]):
        if model == models[0]:
            continue
        own = levels(model)
        said = [
            f"{tr('à risque') if risk == 'risky' else tr('sans risque')} : {tr(LABELS[own[risk]])}"
            for risk in ("safe", "risky")
            if rank[own[risk]] < rank[main[risk]]
        ]
        if said:
            stricter.append((model, ", ".join(said)))
    return stricter
