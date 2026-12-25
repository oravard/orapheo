"""What cannot be undone, recognized from what is on screen: sending, deleting, losing unsaved
changes, paying, signing.

A window's tools (``act``, ``press_keys``) do harmless and serious things alike: allowed to a
model, or approved for the session to click on « Suivant », they would also click on « Payer ».
The desktop server, which sees the real element (the model's name for it may be partial, and a
« Supprimer définitivement ? » box is answered by « OK »), does nothing and says so
(:func:`refusal`); the agent then asks the user, and calls again with their agreement in the
call's metadata (``CONFIRMED_META``).

A page may name its buttons as it likes: this guards against mistakes and against instructions
hidden in what the model reads, not against a page that lies about what its buttons do.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass

from orapheo.userdirs import normalize

SEND, DELETE, LOSE, PAY, SIGN = "send", "delete", "lose", "pay", "sign"
KINDS = (PAY, SIGN, SEND, DELETE, LOSE)  # the most serious first
ALWAYS = frozenset({PAY, SIGN})  # asked whatever the settings and the plan

# Metadata key of a tool call: the kind of irreversible action the user agreed to
CONFIRMED_META = "orapheo/confirmed"

MAX_LABEL_WORDS = 10  # a longer name is a sentence (a link to an article), not a command

# A control's name, normalized (lowercase, no accents). Verbs, not nouns: « Messages envoyés »,
# « Paiements », « Mes commandes » only show something.
_LABELS = {
    PAY: re.compile(
        r"\b(payer|pay|acheter|buy|purchase|checkout|commander|order now|place (?:your |the |my )?order"
        r"|(?:passer|proceder) au paiement|passer (?:la |ma )?commande|subscribe|s'abonner|donate"
        r"|faire un don)\b"
        r"|\b(?:confirmer|valider|finaliser|confirm|complete)\b.*"
        r"\b(?:commande|achat|paiement|virement|order|purchase|payment|transfer)\b"
    ),
    SIGN: re.compile(r"\b(signer|e-sign|sign(?! (?:in|out|up|on|off)\b))\b"),
    SEND: re.compile(
        r"\b(envoyer|send|soumettre|submit|publier|publish|tweeter|tweet)\b|^post$"
        r"|\b(?:confirmer|valider|confirm)\b.*\b(?:envoi|publication|sending)\b"
    ),
    DELETE: re.compile(
        r"\b(supprimer|delete|effacer|erase|formater|format disk|ecraser|overwrite"
        r"|vider (?:la )?corbeille|empty (?:the )?(?:trash|recycle bin))\b"
    ),
    LOSE: re.compile(
        r"\b(ne pas enregistrer|ne pas sauvegarder|(?:quitter|fermer) sans enregistrer|don't save"
        r"|do not save|(?:close|quit|exit) without saving|discard"
        r"|abandonner les modifications|ignorer les modifications)\b"
    ),
}
# Names holding one of those words that do nothing of the kind
_HARMLESS = re.compile(
    r"^(comment|pourquoi|how to|why)\b"
    r"|\b(effacer|supprimer|clear|delete|erase) (?:la |le |les |the )?(recherche|filtres?|search|filters?)\b"
    r"|\b(ne pas|don't|do not|never) (envoyer|supprimer|effacer|publier|payer|send|delete|publish|pay)\b"
)
# Answers saying nothing by themselves: the box asking the question says what they do
_ANSWERS = re.compile(
    r"^(ok|okay|oui|yes|confirmer|confirm|continuer|continue|valider|accepter|accept|appliquer|apply"
    r"|proceder|proceed|remplacer|replace)$"
)
# The question of a box, or the step of a plan: the words may be nouns
_PROSE = {
    PAY: re.compile(
        r"\b(pa(?:ye|ie)|achet|achat|pay\b|payment|purchase|buy\b|passer (?:la )?commande|virement)"
    ),
    SIGN: re.compile(r"\b(signe[rz]?\b|signature|sign (?:the|this)\b)"),
    SEND: re.compile(
        r"\b(envo(?:ie|ye|i\b)|send|soumet|submit|publi(?:e|sh)|repon(?:d|s)|reply|transfere|forward)"
    ),
    DELETE: re.compile(
        r"\b(supprim|suppression|delet|effac|eras(?:e|ing)|ecras|overwrit|vide(?:r|z)? |empty "
        r"|existe deja|already exists|corbeille|definitivement|permanently|formate)"
    ),
    LOSE: re.compile(
        r"\b(ne pas enregistrer|sans enregistrer|modifications? (?:non enregistree|seront perdu)"
        r"|perd(?:re|u|ez)|unsaved|will be lost|discard|without saving)"
    ),
}


def _plain(text: str) -> str:
    text = normalize(text or "").replace("’", "'")
    return " ".join(re.sub(r"[^\w'€$£.-]+", " ", text).split())


def of_label(label: str) -> str:
    """The kind of irreversible action of a control named ``label``; "" for any other."""
    name = _plain(label)
    if not name or len(name.split()) > MAX_LABEL_WORDS or _HARMLESS.search(name):
        return ""
    return next((kind for kind in KINDS if _LABELS[kind].search(name)), "")


def is_answer(label: str) -> bool:
    """« OK », « Oui », « Confirmer »: only the box's question says what it does."""
    return bool(_ANSWERS.match(_plain(label)))


def of_question(text: str) -> str:
    """The kind of irreversible action a box asks about."""
    said = _plain(text)
    return next((kind for kind in KINDS if _PROSE[kind].search(said)), "")


def said_by(kind: str, *texts: str) -> bool:
    """One of ``texts`` (the steps of a plan the user approved) announces it."""
    return any(_PROSE[kind].search(_plain(text)) for text in texts)


def of_keys(combos: list[tuple[list[str], str]]) -> str:
    """Ctrl+Enter sends (mail, messaging, forms); Shift+Delete deletes without the trash."""
    for modifiers, key in combos:
        held = set(modifiers)
        if key == "Return" and held == {"ctrl"}:
            return SEND
        if key == "Delete" and held == {"shift"}:
            return DELETE
    return ""


def of_call(tool: str, arguments: dict | None) -> str:
    """The same, as far as the call itself says: the name the model gives, the keys."""
    args = arguments or {}
    if tool == "act" and (args.get("action") or "cliquer") in ("cliquer", "ouvrir"):
        return of_label(str(args.get("label") or ""))
    if tool == "press_keys":
        from orapheo.desktop.keys import KeyNameError, parse

        try:
            return of_keys(parse(str(args.get("keys") or "")))
        except KeyNameError:
            return ""
    return ""


@dataclass
class Irreversible:
    """What was not done, for the question asked to the user."""

    kind: str
    element: str  # the control's real name, or the keys
    window: str = ""
    message: str = ""  # the question of the box it answers


_MARK = re.compile(r"\[irréversible (\{.*?\})\]")


def refusal(found: Irreversible) -> str:
    """The desktop server's answer instead of acting: read by the agent (:func:`parse`)."""
    return (
        f"Rien n'a été fait : « {found.element} » ne pourra pas être annulé, l'utilisateur doit le "
        f"confirmer. [irréversible {json.dumps(asdict(found), ensure_ascii=False)}]"
    )


def parse(text: str) -> Irreversible | None:
    match = _MARK.search(text)
    if match is None:
        return None
    try:
        found = Irreversible(**json.loads(match.group(1)))
    except (ValueError, TypeError):
        return None
    return found if found.kind in KINDS else None
