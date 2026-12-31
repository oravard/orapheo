"""What the guide says, line by line: also its subtitles.

The lines of ``RECORDED`` are recorded beforehand (``scripts/record_wizard.py``, in ``sounds/``):
they are said before the computer's voice is there. A line changed here, or its translation, must
be recorded again (a test tells it). The others are read by the computer's voice.
"""

from __future__ import annotations

from orapheo.config import key_label
from orapheo.translations import N_, tr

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

CHOICE_KEEP = N_("Vous pouvez garder cette voix, celle de votre ordinateur. Rien n'est alors envoyé.")
CHOICE_ONLINE = N_(
    "D'autres voix, plus naturelles, existent en ligne. Elles sont gratuites, mais demandent un compte "
    "OpenRouter, et mes réponses leur sont envoyées pour être lues."
)
CHOICE_SLOW = N_(
    "Votre ordinateur fabrique la voix trop lentement : une voix en ligne serait plus agréable à écouter."
)
CHOICE_NO_VOICE = N_(
    "Votre ordinateur n'a pas pu préparer sa voix. Une voix en ligne peut lire mes réponses à sa place."
)
CHOICE_OWN = N_("Vous avez déjà choisi votre voix. Vous pouvez la garder, ou en essayer d'autres.")
ACCOUNT = N_(
    "OpenRouter est un service qui donne accès à beaucoup de voix et de modèles, avec un seul compte. Le "
    "créer est gratuit."
)
ACCOUNT_HOW = N_(
    "Cliquez sur « Se connecter à OpenRouter » : votre navigateur s'ouvre. Connectez-vous, donnez votre "
    "accord, puis revenez ici. Je m'occupe du reste."
)
ACCOUNT_WAIT = N_("Votre navigateur s'est ouvert. Je vous attends : revenez ici quand vous aurez accepté.")
ACCOUNT_FAILED = N_(
    "La connexion n'a pas abouti. La raison est écrite dans cette fenêtre. Vous pouvez réessayer."
)
ACCOUNT_DONE = N_("C'est fait. Cette même connexion me servira aussi à comprendre vos commandes.")
VOICES_TRY = N_("Choisissez une voix dans la liste, écoutez-la, et gardez celle que vous préférez.")

MIC_TURN = N_("Maintenant, à vous de parler.")
MIC_SPEAK = N_("Quand je me tairai, dites quelques mots, comme si vous me parliez.")
MIC_GOOD = N_("Je vous entends bien.")
MIC_NEXT = N_("Vous pouvez réécouter vos paroles, ou continuer.")
MIC_LOW = N_(
    "Je vous entends, mais faiblement. Rapprochez-vous du micro, ou montez son volume, puis dites encore "
    "quelques mots."
)
MIC_NOISY = N_(
    "Je vous entends, mais au milieu de beaucoup de bruit. Rapprochez-vous du micro, ou faites le silence "
    "autour de vous, puis dites encore quelques mots."
)
MIC_LOUD = N_(
    "C'est trop fort pour ce micro. Éloignez-vous un peu, ou baissez son volume, puis dites encore "
    "quelques mots."
)
MIC_SEARCH = N_(
    "Je ne vous entends pas avec ce micro. Je vais tous les écouter à la fois : dites quelques mots, et "
    "je verrai lequel vous entend."
)
MIC_FOUND = N_("J'ai trouvé : un autre micro vous entend, et je l'ai choisi. Dites encore quelques mots.")
MIC_NOTHING = N_(
    "Je n'entends rien. Vérifiez que le micro est branché et qu'il n'est pas coupé, puis dites quelques mots."
)
MIC_NONE = N_(
    "Je ne trouve aucun micro, et j'en ai besoin pour la suite. Branchez-en un, puis cliquez sur "
    "« Chercher à nouveau »."
)

WRITE_WAIT = N_(
    "Votre ordinateur se prépare à écrire ce que vous dites. C'est un gros téléchargement : il peut "
    "prendre plusieurs minutes. Je vous parlerai dès que ce sera prêt."
)
WRITE_LOADING = N_("Encore un instant : votre ordinateur finit de se préparer à écrire ce que vous dites.")
WRITE_FAILED = N_(
    "La transcription n'a pas pu être préparée. La raison est écrite dans cette fenêtre. Vous pouvez "
    "réessayer, ou revenir plus tard."
)
WRITE_TURN = N_("Maintenant, votre ordinateur écrit ce que vous dites, lui-même et sans Internet.")
WRITE_SAY = N_("Dites par exemple : demain, je dois appeler le dentiste à dix heures.")
WRITE_NOTHING = N_("Je n'ai entendu aucune parole. Essayez encore, un peu plus près du micro.")
WRITE_RESULT = N_("Voici ce que j'ai compris. Est-ce bien ce que vous avez dit ?")
# The sentence was given by the guide: only one of their own proves that it is really understood.
WRITE_OFFER = N_("Pour en être sûr, vous pouvez dire une autre phrase, que je ne connais pas.")
WRITE_OTHER = N_("Dites maintenant la phrase de votre choix.")
WRITE_SLOW = N_(
    "C'est lent sur cet ordinateur. Un service en ligne, plus rapide, pourra être choisi plus tard : le "
    "son de vos dictées lui serait alors envoyé."
)
WRITE_WRONG = N_(
    "La cause est souvent un micro trop loin, ou une pièce bruyante. Vous pouvez recommencer, ou vérifier "
    "le micro."
)

PUNCTUATION = N_("Avant de dicter, une question : la ponctuation.")
PUNCTUATION_ASK = N_(
    "Voulez-vous que je mette moi-même les points et les virgules, ou préférez-vous les dire en dictant ?"
)
# {key}: one of KEYS, in full; the keyboard drawn shows it as well.
HOLD = N_("Tenez {key} enfoncée, dites une phrase, puis relâchez.")
HOLD_WHERE = N_("C'est la touche en couleur sur ce clavier. Votre phrase s'écrira dans la case.")
HOLD_UNSEEN = N_(
    "Je n'ai pas vu la touche. Tenez {key} enfoncée pendant que vous parlez, ou choisissez-en une autre."
)
HOLD_LONGER = N_("Gardez la touche enfoncée pendant toute la phrase, et relâchez-la seulement à la fin.")
DICTATION_NOTHING = N_(
    "Je n'ai entendu aucune parole. Recommencez : tenez la touche, parlez, puis relâchez à la fin."
)
DICTATION_LOST = N_(
    "Je vous ai compris, mais le texte n'est pas arrivé dans la case. Cliquez dedans, puis recommencez."
)
DICTATION_DONE = N_("Bravo : c'est ainsi que vous dicterez, partout où l'on peut taper du texte.")
DICTATION_TRY = N_(
    "Essayez dans une vraie application : ouvrez l'éditeur de texte avec le bouton ci-dessous, et dictez "
    "dedans."
)
DICTATION_FAILED = N_(
    "La dictée n'a pas pu démarrer. La raison est écrite dans cette fenêtre. Vous pouvez réessayer, ou "
    "revenir plus tard."
)
ACCESS = N_(
    "Pour voir la touche et taper à votre place, j'ai besoin d'un accès au clavier que Linux n'a pas "
    "encore donné."
)
ACCESS_HOW = N_("Copiez les commandes ci-dessous dans un terminal, puis cliquez sur « C'est fait ».")
ALREADY_RUNNING = N_(
    "Orapheo est déjà lancé, et la dictée s'écrirait deux fois. Quittez-le par le menu de son icône, puis "
    "cliquez sur « Réessayer »."
)

# A key as it is said (config.key_label: as it is written on the keyboard)
KEYS = {
    "KEY_RIGHTCTRL": N_("la touche Contrôle de droite"),
    "KEY_RIGHTSHIFT": N_("la touche Majuscule de droite"),
    "KEY_RIGHTALT": N_("la touche Alt Gr"),
    "KEY_RIGHTMETA": N_("la touche Windows de droite"),
    "KEY_COMPOSE": N_("la touche Menu"),
    "KEY_CAPSLOCK": N_("la touche Verrouillage des majuscules"),
    "KEY_SCROLLLOCK": N_("la touche Arrêt défilement"),
    "KEY_PAUSE": N_("la touche Pause"),
    "KEY_INSERT": N_("la touche Insertion"),
}

READY = N_("L'essentiel est prêt : vous pouvez dicter dans toutes vos applications.")
READY_STAYS = N_("Quand vous fermerez ce guide, je resterai actif : tenez la touche, et dictez.")
READY_MORE = N_("La suite du guide, avec les commandes, est en cours d'écriture. À bientôt !")

THE_END = N_(
    "Très bien, je vous parle et je vous comprends. La suite du guide est en cours d'écriture : à bientôt !"
)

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


def named(line: str, key: str) -> str:
    """``line`` in the user's language, with the key's name in full."""
    name = tr(KEYS[key]) if key in KEYS else tr("la touche {key}").format(key=key_label(key))
    return tr(line).format(key=name)


def spoken(text: str) -> str:
    """A line as it is read: the quotes of a button's name have no sound."""
    for quote in ("« ", " »", "«", "»", "“", "”"):
        text = text.replace(quote, "")
    return text
