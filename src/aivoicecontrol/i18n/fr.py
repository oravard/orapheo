"""French: spoken punctuation, voice commands, typography, known Whisper hallucinations."""

from __future__ import annotations

import re

from aivoicecontrol.i18n import DEFAULT_SPACING, HYPHEN, NBSP, NNBSP, LanguageRules, Spacing, SpokenSymbol


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


DICTEE_STYLE = (
    "bonjour virgule je vous écris au sujet du projet deux points à la ligne tiret le planning "
    "à la ligne tiret le budget point à la ligne pouvez-vous me répondre rapidement "
    "point d'interrogation merci point"
)

# --- ambiguity: when a punctuation word is an ordinary noun ------------------------------
# A determiner before "point" makes it a noun: « sur ce point », « le point de départ ».
_BEFORE_MASCULINE_NOUN = _words("le ce cet un du au mon ton son notre votre leur quel chaque aucun à")
_BEFORE_FEMININE_NOUN = _words("la cette une ma ta sa notre votre leur quelle chaque aucune à de")
# Adjectives between a determiner and the noun (« le dernier point ») — but « l'an dernier point ».
NOUN_ADJECTIVES = _words(
    "premier première dernier dernière deuxième second seconde troisième autre seul seule "
    "bon bonne petit petite gros grosse même nouveau nouvelle"
)
# Words after "point" making it a noun (« point de départ », « point commun »).
# Listed one by one: a sentence after a full stop often starts with « de », « du », « d'… ».
_POINT_NOUN_AFTER = tuple(
    tuple(p.split())
    for p in (
        "de vue",
        "de départ",
        "de repère",
        "de rencontre",
        "de contact",
        "de vente",
        "de presse",
        "de suture",
        "de croix",
        "de côté",
        "de chute",
        "de passage",
        "de contrôle",
        "de fuite",
        "de non-retour",
        "de détail",
        "de droit",
        "de situation",
        "de mire",
        "de fusion",
        "de congélation",
        "d'eau",
        "d'appui",
        "d'honneur",
        "d'orgue",
        "d'accès",
        "d'entrée",
        "d'arrivée",
        "d'arrêt",
        "d'ancrage",
        "d'équilibre",
        "d'attention",
        "d'étape",
        "d'ébullition",
        "du jour",
        "commun",
        "communs",
        "faible",
        "faibles",
        "fort",
        "forts",
        "mort",
        "chaud",
        "chauds",
        "noir",
        "noirs",
        "culminant",
        "clé",
        "clés",
        "central",
        "essentiel",
        "important",
        "crucial",
        "précis",
        "presse",
        "relais",
        "par point",
    )
)
_LINE_NOUN_AFTER = (
    ("#",),
    ("suivante",),
    ("précédente",),
    ("d'arrivée",),
    ("d'horizon",),
    ("de", "départ"),
    ("de", "commande"),
    ("de", "code"),
    ("de", "conduite"),
    ("de", "flottaison"),
    ("de", "front"),
    ("de", "mire"),
    ("de", "partage"),
    ("de", "production"),
    ("de", "bus"),
    ("de", "métro"),
    ("de", "tram"),
    ("du", "bas"),
    ("du", "haut"),
)
_VIRGULE_NOUN_AFTER = (("flottante",), ("flottantes",), ("fixe",))
_TWO_POINTS_NOUN_BEFORE = _words(
    "les ces des de mes tes ses nos vos leurs aux à ou et en plus moins "
    "marqué gagné perdu pris obtenu rapporte rapporté vaut valent"
)
_TWO_POINTS_NOUN_AFTER = (
    ("de",),
    ("d'*",),
    ("du",),
    ("des",),
    ("en",),
    ("sur",),
    ("par",),
    ("pour",),
    ("communs",),
    ("importants",),
    ("essentiels",),
    ("principaux",),
    ("faibles",),
    ("forts",),
    ("clés",),
)


def _point(phrase: str, symbol: str, after: tuple[tuple[str, ...], ...] = ()) -> SpokenSymbol:
    """A phrase starting with "point": a noun after a determiner."""
    return SpokenSymbol(tuple(phrase.split()), symbol, _BEFORE_MASCULINE_NOUN, after)


def _verb_object(verbs: str, objects: tuple[str, ...], symbol: str) -> list[SpokenSymbol]:
    return [SpokenSymbol((v, *o.split()), symbol) for v in verbs.split() for o in objects]


_QUOTES = ("les guillemets", "le guillemet", "guillemets", "guillemet")
_PARENS = ("la parenthèse", "parenthèse", "les parenthèses", "parenthèses")

SYMBOLS = (
    _point("point d'interrogation", "?"),
    _point("point d'exclamation", "!"),
    _point("points de suspension", "…"),
    _point("point de suspension", "…"),
    _point("points de suspensions", "…"),
    _point("point virgule", ";"),
    _point("point-virgule", ";"),
    _point("point à la ligne", ".\n", _LINE_NOUN_AFTER),
    _point("point final", "."),
    _point("point", ".", _POINT_NOUN_AFTER),
    SpokenSymbol(("virgule",), ",", _BEFORE_FEMININE_NOUN, _VIRGULE_NOUN_AFTER),
    SpokenSymbol(("deux", "points"), ":", _TWO_POINTS_NOUN_BEFORE, _TWO_POINTS_NOUN_AFTER),
    SpokenSymbol(("deux-points",), ":", _TWO_POINTS_NOUN_BEFORE, _TWO_POINTS_NOUN_AFTER),
    SpokenSymbol(("retour", "à", "la", "ligne"), "\n"),
    SpokenSymbol(("à", "la", "ligne"), "\n", frozenset(), _LINE_NOUN_AFTER),
    SpokenSymbol(("nouvelle", "ligne"), "\n", _BEFORE_FEMININE_NOUN),
    SpokenSymbol(("nouveau", "paragraphe"), "\n\n", _BEFORE_MASCULINE_NOUN),
    *_verb_object("ouvrez ouvre ouvrir", _QUOTES, "«"),
    *_verb_object("fermez ferme fermer", _QUOTES, "»"),
    *_verb_object("ouvrez ouvre ouvrir", _PARENS, "("),
    *_verb_object("fermez ferme fermer", _PARENS, ")"),
    SpokenSymbol(("tiret",), "-", _BEFORE_MASCULINE_NOUN),
    # Whisper often hears the verb: « tirez », « tirer »… — a list dash when it starts a line.
    *(SpokenSymbol((w,), "-", line_start_only=True) for w in _words("tirer tirez tiré tirée tirés tirets")),
    SpokenSymbol(("trait", "d'union"), HYPHEN, _BEFORE_MASCULINE_NOUN),
)

# French typography: no-break spaces before ; ! ? (narrow) and : (full), inside « ».
SPACING = {
    **DEFAULT_SPACING,
    ";": Spacing(NNBSP, " "),
    "!": Spacing(NNBSP, " "),
    "?": Spacing(NNBSP, " "),
    ":": Spacing(NBSP, " "),
    "«": Spacing(None, NBSP),
    "»": Spacing(NBSP, " "),
    ".\n": Spacing("", ""),
}

EDIT_COMMANDS = {
    **{tuple(p.split()): "delete_word" for p in ("efface le dernier mot", "supprime le dernier mot")},
    **{
        tuple(p.split()): "delete_sentence"
        for p in (
            "efface la dernière phrase",
            "efface la phrase",
            "supprime la dernière phrase",
            "supprime la phrase",
        )
    },
}

VOICE_COMMANDS = {
    "annule": "undo",
    "annuler": "undo",
    "annule ça": "undo",
    "annule la dernière dictée": "undo",
    "ponctuation automatique": "punctuation_auto",
    "mode ponctuation automatique": "punctuation_auto",
    "ponctuation dictée": "punctuation_dictee",
    "ponctuation dicté": "punctuation_dictee",
    "mode ponctuation dictée": "punctuation_dictee",
}

# Whisper's French hallucinations on silence or noise (training data: subtitled videos).
HALLUCINATIONS = frozenset(
    {
        "merci",
        "merci d'avoir regardé",
        "merci d'avoir regardé cette vidéo",
        "merci de votre attention",
        "sous-titrage st' 501",
        "sous-titres réalisés par la communauté d'amara.org",
        "c'est parti",  # on room noise (spike 4.1)
    }
)
HALLUCINATION_PATTERNS = (
    re.compile(r"sous-titres réalisés (par|para) la communauté d'amara\.org[.!]?", re.IGNORECASE),
    re.compile(r"sous-titrage st' ?501[.!]?", re.IGNORECASE),
    re.compile(r"sous-titrage (fr|société radio-canada)[.!]?", re.IGNORECASE),
)

_VOWEL_PRONOUNS = _words("on il ils elle elles un une en")
ELISIONS = {
    "que": ("qu'", _VOWEL_PRONOUNS),
    "lorsque": ("lorsqu'", _VOWEL_PRONOUNS),
    "puisque": ("puisqu'", _VOWEL_PRONOUNS),
    "quoique": ("quoiqu'", _VOWEL_PRONOUNS),
    "si": ("s'", frozenset({"il", "ils"})),
}

# A request ending with one of these words is not finished, whatever the silence (spike 4.2):
# hesitations, conjunctions, prepositions, articles, possessives, subject pronouns. Folded
# (« à » is « a »). Not « le », « la », « les », « y », « lui » after a hyphen: « ouvre-le »,
# « vas-y » are finished (see wake/turn.py).
UNFINISHED_ENDINGS = frozenset(
    """euh euhh heu hum hmm bah ben et ou mais donc or ni car puis alors que qu qui quoi dont
    de d du des le la l les un une au aux a pour par avec sans sur sous dans en chez vers entre
    contre mon ma mes ton ta tes son sa ses notre nos votre vos leur leurs ce cet cette ces quel
    quelle quels quelles si comme quand lorsque parce puisque afin tres plus moins est c j je
    tu il elle on nous vous ils elles me te se""".split()  # noqa: SIM905
)

# Words said before « laisse tomber » at the end of a request (« …non, en fait, laisse tomber »)
CANCEL_LEAD_INS = ("non", "bon", "ah", "oh", "euh", "en fait", "finalement", "ok", "alors", "mais",
                   "attends", "c'est bon", "et puis", "bref")  # fmt: skip

# Answers to a spoken confirmation: a yes must hold nothing else (courtesy words aside); a no
# anywhere refuses (« oui… attends, non », « oui, mais pas celui-là »)
YES_ANSWERS = ("oui", "ouais", "vas-y", "d'accord", "ok", "okay", "confirme", "je confirme", "fais-le",
               "continue", "allez", "bien sûr", "exactement")  # fmt: skip
NO_ANSWERS = ("non", "laisse tomber", "annule", "abandonne", "stop", "arrête", "attends", "pas",
              "surtout pas", "jamais", "oublie")  # fmt: skip

RULES = LanguageRules(
    code="fr",
    dictee_style=DICTEE_STYLE,
    command_style="Ouvre le dossier workspace slash projets slash factures.",
    name_confirm_prompt="Bon, c'est fait. {name}, ouvre le dossier Documents.",
    path_separators=("slash", "slache", "slashe", "barre oblique"),
    symbols=SYMBOLS,
    spacing=SPACING,
    edit_commands=EDIT_COMMANDS,
    voice_commands=VOICE_COMMANDS,
    hallucinations=HALLUCINATIONS,
    hallucination_patterns=HALLUCINATION_PATTERNS,
    fillers=frozenset({"euh", "euhh", "heu", "hum", "hmm", "mmh"}),
    elisions=ELISIONS,
    noun_adjectives=NOUN_ADJECTIVES,
    space_before_percent=True,
    capitalize_quote_after_colon=True,
    stop_listening=(
        "arrête d'écouter",
        "arrête de m'écouter",
        "arrête l'écoute",
        "ne m'écoute plus",
        "ferme le micro",
        "coupe le micro",
    ),
    resume_listening=(
        "reprends l'écoute",
        "écoute-moi",
        "tu peux écouter",
        "tu peux m'écouter",
        "rouvre le micro",
        "ouvre le micro",
    ),
    politeness=("s'il te plaît", "s'il vous plaît", "stp", "merci", "maintenant"),
    stopped_listening="D'accord, je n'écoute plus.",
    not_understood="Je n'ai pas compris. Pouvez-vous répéter ?",
    unfinished_endings=UNFINISHED_ENDINGS,
    natural_endings=("s'il te plaît", "s'il vous plaît", "stp", "merci", "vas-y"),
    cancel_phrases=(
        "laisse tomber",
        "laisse",
        "annule",
        "annule ça",
        "annule tout",
        "oublie",
        "oublie ça",
        "stop",
        "arrête",
        "arrête-toi",
        "tais-toi",
        "abandonne",
        "abandonne tout",
        "arrête de chercher",
    ),
    cancel_lead_ins=CANCEL_LEAD_INS,
    cancelled="D'accord.",
    yes_answers=YES_ANSWERS,
    no_answers=NO_ANSWERS,
    answer_prompt="Oui. Non. Vas-y. D'accord. Laisse tomber.",
    confirm_question="{action} demande une autorisation. Je peux continuer ?",
    confirm_again="Je n'ai pas compris : oui ou non ?",
    confirm_not_understood="Je n'ai pas compris : je ne le fais pas.",
    confirm_nothing_heard="Je n'ai rien entendu : je ne fais rien. Vous pouvez répondre dans la fenêtre.",
    dictation_start=(
        "dictée",
        "dicté",
        "mode dictée",
        "passe en mode dictée",
        "prends note",
        "prends des notes",
        "mode prise de notes",
        "mode prise de note",
    ),
    dictation_end=(
        "c'est fini",
        "c'est terminé",
        "c'est tout",
        "fin de la dictée",
        "fin de dictée",
        "fin dictée",
        "dictée terminée",
        "termine la dictée",
        "arrête la dictée",
        "fin de la prise de notes",
        "fin de prise de notes",
        "fin des notes",
        "terminé",
        "fini",
    ),
    # Not « annule »: during a dictation, it undoes the last piece typed (as with the key).
    dictation_cancel=(
        "laisse tomber",
        "oublie",
        "oublie ça",
        "stop",
        "arrête",
        "arrête-toi",
    ),
    dictation_finished="Dictée terminée.",
)
