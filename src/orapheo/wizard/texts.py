"""What the guide says, line by line: also its subtitles.

The lines of ``RECORDED`` are recorded beforehand (``scripts/record_wizard.py``, in ``sounds/``):
they are said before the computer's voice is there. A line changed here, or its translation, must
be recorded again (a test tells it). The others are read by the computer's voice.
"""

from __future__ import annotations

from orapheo.translations import N_

HELLO = N_("Bonjour, je suis Orapheo, votre assistant vocal.")
GUIDE = N_("Je vais vous guider à voix haute : vous n'avez rien à lire.")
HEAR_ME = N_("Si vous m'entendez, cliquez sur le bouton « Oui, j'entends ».")
HEAR_ME_NOW = N_("Et maintenant, est-ce que vous m'entendez ?")
SESSION = N_(
    "Avant de continuer, fermez votre session puis ouvrez-la de nouveau : l'accès au clavier, donné "
    "pendant l'installation, ne marchera qu'ensuite. Le guide reprendra ici."
)

SHORT = N_("Parfait. En quelques mots, voici ce que je sais faire.")
DICTATION = N_("D'abord, j'écris ce que vous dictez, dans toutes vos applications.")
ACTIONS = N_(
    "Ensuite, je réponds à vos questions, et j'agis à votre demande : ouvrir un document, chercher un "
    "fichier, lire vos mails."
)
CONTROL = N_("Vous gardez la main : je demande votre accord avant une action importante.")
CHOICE = N_(
    "Et quand c'est possible, vous choisirez entre un traitement sur votre ordinateur et un service en ligne."
)
# What the user hears is explained: recordings first, then a voice made from a text (the user's
# question on 26 December 2026: « what is the difference with the real voice? »).
RECORDED_SO_FAR = N_(
    "Ce que vous entendez là, ce sont des phrases enregistrées à l'avance, comme sur un disque."
)
GETTING_READY = N_("Pendant ce temps, votre ordinateur se prépare à parler lui-même.")
WAITING = N_("Encore un peu de patience : votre ordinateur prendra la parole dès qu'il sera prêt.")
FAILED = N_(
    "Votre ordinateur n'a pas pu préparer sa voix. La raison est écrite dans cette fenêtre. Vous pouvez "
    "réessayer, ou continuer par écrit."
)

LIVE = N_("Maintenant, ce n'est plus un enregistrement : votre ordinateur lit un texte à voix haute.")
LIVE_WHY = N_(
    "Il peut donc dire n'importe quelle phrase, et c'est ainsi que je vous répondrai. Tout se passe sur "
    "votre ordinateur, sans Internet."
)
TRY = N_("Essayez : tapez une phrase dans la case ci-dessous, et je la lirai.")

THE_END = N_("Très bien, nous pouvons nous parler. La suite du guide est en cours d'écriture : à bientôt !")

RECORDED = {
    "hello": HELLO,
    "guide": GUIDE,
    "hear-me": HEAR_ME,
    "hear-me-now": HEAR_ME_NOW,
    "session": SESSION,
    "short": SHORT,
    "dictation": DICTATION,
    "actions": ACTIONS,
    "control": CONTROL,
    "choice": CHOICE,
    "recorded-so-far": RECORDED_SO_FAR,
    "getting-ready": GETTING_READY,
    "waiting": WAITING,
    "failed": FAILED,
}

# The guide's voice in each language, recorded and read by the computer. English: « anna »,
# from the VCTK corpus (CC BY 4.0, credited in sounds/LICENSES.txt); « cosette » comes from a corpus for
# non-commercial use (Expresso, CC BY-NC), and « javert » (CC0) was found gravelly by the user.
VOICES = {"fr": "estelle", "en": "anna"}


def spoken(text: str) -> str:
    """A line as it is read: the quotes of a button's name have no sound."""
    for quote in ("« ", " »", "«", "»", "“", "”"):
        text = text.replace(quote, "")
    return text
