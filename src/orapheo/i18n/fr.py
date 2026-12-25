"""French: spoken punctuation, voice commands, typography, known Whisper hallucinations."""

from __future__ import annotations

import re

from orapheo.i18n import (
    DEFAULT_SPACING,
    HYPHEN,
    NBSP,
    NNBSP,
    BareCommand,
    HelpCapability,
    HelpEntry,
    LanguageRules,
    QuickPhrase,
    Spacing,
    SpokenSymbol,
)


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

# Cheat sheet (help.py). Phrases are taken from the lists above and below (tests check they
# are recognized); keywords match « comment faire pour <…> ? » (see HelpEntry).
_DICTATION, _REQUESTS, _KEYS = "Dictée", "Demandes", "Touches"
_MACROS, _QUICK = "Macros", "Commandes rapides"  # _QUICK: as quick_title, the provided ones follow
_DELETE = "effac|supprim|enlev|retir|gomm|corrig"
HELP_ENTRIES = (
    HelpEntry(_DICTATION, "{name}, dictée", "tape ce que vous dites",
              "dict|note ; commenc|demarr|lanc|activ|mode + ecri|tap|saisi|redig"),
    HelpEntry(_DICTATION, "{name}, fin de dictée", "termine, la phrase en cours tapée",
              "termin|fin|arret|stop|quitt|sort|ferm|clotur + dict|ecri|tap|note|saisi|redig ; "
              "sort|quitt + mode", dictation=True),
    HelpEntry(_DICTATION, "{name}, efface le dernier mot", "efface le dernier mot tapé",
              f"{_DELETE}|annul + mot", dictation=True),
    HelpEntry(_DICTATION, "{name}, efface la phrase", "efface la dernière phrase",
              f"{_DELETE}|annul + phrase", dictation=True),
    HelpEntry(_DICTATION, "{name}, laisse tomber", "arrête sans taper la phrase en cours",
              "abandon|laiss|oubli|jet|annul + dict|cours|tout ; arret|stop + sans + tap|ecri",
              dictation=True),
    HelpEntry(_DICTATION, "{name}, annule", "retire le dernier morceau tapé",
              f"{_DELETE}|annul|defai + dernier|derniere|viens|morceau|tape|ecrit|texte|dict",
              dictation=True),
    HelpEntry(_DICTATION, "{name}, ponctuation dictée", "« virgule », « point »… dits",
              "ponctu + dict|dire|dis|prononc|voix|parl|manu", dictation=True),
    HelpEntry(_DICTATION, "{name}, ponctuation automatique", "ponctuation mise toute seule",
              "ponctu + auto|seul", dictation=True),
    HelpEntry(_DICTATION, "Virgule, point, à la ligne…", "en ponctuation dictée",
              "virgul|point|ligne|guillemet|parenth|tiret|interrog|exclam|paragraph|ponctu",
              answer="En ponctuation dictée, dites le signe : virgule, point, à la ligne, "
              "ouvrez les guillemets.", dictation=True),
    HelpEntry(_REQUESTS, "{name}, … votre demande", "ex. : « {name}, ouvre le navigateur »",
              "parl|appel|reveil|demand",
              answer="Dites mon prénom, puis votre demande. Par exemple : {name}, quelle heure est-il ?"),
    HelpEntry(_REQUESTS, "{name}, laisse tomber", "arrête la demande ou la lecture",
              "arret|annul|stop|abandon|interromp|coup + demand|lectur|lire|parl|repons|recherch|voix ; "
              "tais|tair",
              answer="Dites : {name}, laisse tomber. Un appui sur {dictation_key} coupe aussi la lecture."),
    HelpEntry(_REQUESTS, "Oui · Non", "répond à une confirmation",
              "confirm|accept|autoris|valid|refus",
              answer="Quand je demande une confirmation, répondez simplement oui ou non."),
    HelpEntry(_REQUESTS, "{name}, nouvelle conversation", "oublie les échanges précédents",
              "oubli|nouvel|recommenc|reinitialis|repart|vid|" + _DELETE
              + " + conversation|discussion|echange|historique"),
    HelpEntry(_REQUESTS, "{name}, arrête d'écouter", "ferme le micro",
              "arret|coup|ferm|stop|desactiv|paus|eteind|ne + ecout|micro|entend"),
    HelpEntry(_REQUESTS, "Reprends l'écoute", "avec la touche des commandes",
              "repren|reactiv|rouvr|rallum|relanc|remet|ouvr|rebranch + ecout|micro",
              answer="Maintenez {command_key} et dites : reprends l'écoute. "
              "Ou cochez l'écoute dans le menu de l'icône.", needs="command_key"),
    HelpEntry(_REQUESTS, "{name}, aide", "ouvre cet aide-mémoire",
              "aide ; command + liste|tout|voir|affich|ouvr|montr",
              answer="Dites : {name}, aide. Ou demandez-moi : comment faire pour, suivi de ce "
              "que vous voulez faire.", dictation=True),
    HelpEntry(_REQUESTS, "{name}, comment faire pour… ?", "trouve la commande"),
    HelpEntry(_MACROS, "Quand je dis « … », fais …", "crée une macro : vos étapes, refaites sur un mot",
              "macro + cre|fair|defin|ajout|nouvel|ecri|program|prepar",
              answer="Dites par exemple : quand je dis prépare le TP, crée le dossier TP et ouvre le sujet. "
              "Ou, juste après une demande : retiens ça comme macro sous le nom prépare le TP.",
              needs="macros"),
    HelpEntry(_MACROS, "… si la page affiche « … », fais …, sinon …", "dans une macro : étape sous condition",
              "macro + condition|sinon",
              answer="En créant la macro, dites la condition avec si et sinon : par exemple, ouvre la page, "
              "si elle affiche un nouveau message préviens-moi, sinon ferme-la.", needs="macros"),
    HelpEntry(_MACROS, "Retiens ça comme macro « … »", "la demande qui vient d'être faite",
              "macro + retien|memoris|enregistr|sauv|gard|refai|precedent|derniere|vien|venon",
              answer="Juste après une demande, dites : retiens ça comme macro sous le nom, "
              "suivi de la phrase qui la lancera.", needs="macros"),
    HelpEntry(_MACROS, "« prépare le TP 3 »", "lance la macro ; 3 : ce qui change",
              "macro + lanc|demarr|execut|utilis|appel|parametr|servir|sert",
              answer="Dites simplement la phrase de la macro, suivie de ce qui change : "
              "par exemple, prépare le TP 3.", needs="macros"),
    HelpEntry(_MACROS, "Liste mes macros", "et les commandes rapides",
              "macro + list|voir|quel|affich|montr|connai|lesquel|dispo",
              answer="Dites : liste mes macros. Elles sont aussi dans cet aide-mémoire.", needs="macros"),
    HelpEntry(_MACROS, "Supprime la macro « … »", "ou la commande rapide « … »",
              f"macro|rapid + {_DELETE}|oubli", needs="macros"),
    HelpEntry(_MACROS, "Menu de l'icône › Macros…", "les revoir, les renommer, les supprimer",
              "macro|rapid + modifi|chang|renomm|edit|fenetre|menu|retouch",
              answer="Ouvrez Macros… dans le menu de l'icône : vous pouvez y modifier, renommer ou "
              "supprimer vos macros et vos commandes rapides.", needs="macros"),
    HelpEntry(_QUICK, "Retiens ça comme commande rapide « … »", "refait aussitôt les mêmes actions",
              "command + rapid|direct|immediat|instantan",
              answer="Juste après une demande, dites : retiens ça comme commande rapide sous le nom, "
              "suivi de la phrase. Ou : quand je dis musique, ouvre directement YouTube.",
              needs="quick"),
    HelpEntry(_KEYS, "{dictation_key} maintenue", "dictée : parlez, puis relâchez",
              "touch|clavier|raccourci|bouton + dict|ecri|tap",
              answer="Maintenez {dictation_key} pendant que vous parlez, puis relâchez."),
    HelpEntry(_KEYS, "{dictation_key} deux fois", "dictée continue, un appui l'arrête",
              "continu|double|deux + dict|ecri|tap|touch",
              answer="Appuyez deux fois sur {dictation_key} : la dictée continue jusqu'au prochain appui."),
    HelpEntry(_KEYS, "{command_key} maintenue", "demande à l'assistant",
              "touch|clavier|raccourci|bouton + demand|command|parl",
              answer="Maintenez {command_key} pendant que vous parlez, puis relâchez.",
              needs="command_key"),
    HelpEntry(_KEYS, "{dictation_key} ou {command_key}", "un appui coupe la lecture d'une réponse"),
    HelpEntry(_KEYS, "Efface la phrase, annule…", "à la touche : sans le prénom"),
)  # fmt: skip

HELP_CAPABILITIES = (
    HelpCapability("fichiers", ("Cherche les PDF reçus cette semaine", "Ouvre le dossier Documents",
                                "Crée le dossier TP 3 et copies-y le modèle",
                                "Mets le fichier brouillon à la corbeille"),
                   ("search_files", "open_path", "create_folder", "copy_path", "move_path", "trash_path")),
    HelpCapability("documents", ("Résume le rapport", "Corrige les fautes du rapport",
                                 "Fais un PDF du rapport"),
                   ("read_document", "save_corrected_copy", "export_pdf")),
    HelpCapability("applications", ("Ouvre le navigateur", "Ouvre le projet site web",
                                    "Utilise Chromium comme navigateur"),
                   ("launch_app", "open_project", "set_default_app")),
    HelpCapability("fenêtres", ("De quoi parle le document ouvert ?", "Clique sur Envoyer",
                                "Passe à la fenêtre de Firefox"),
                   ("read_window", "act", "focus_window")),
    HelpCapability("désigner à l'écran", ("Montre les numéros", "Clique 12", "Ouvre le 12",
                                          "Cache les numéros"), ("show_numbers",)),
    HelpCapability("sélection", ("Traduis la sélection en anglais", "Corrige les fautes de la sélection",
                                 "Copie ta réponse dans le presse-papiers"),
                   ("get_selection", "replace_selection", "copy_to_clipboard")),
    HelpCapability("mails", ("Ai-je reçu des mails aujourd'hui ?", "Lis-moi le dernier mail de Paul",
                             "Réponds à ce mail", "Écris un mail à Paul"),
                   ("list_emails", "read_email", "reply_email", "compose_email")),
    HelpCapability("web", ("Quel temps fera-t-il demain ?", "Ouvre YouTube"), ("web_search", "open_url")),
    HelpCapability("ordinateur", ("Combien reste-t-il de place sur le disque ?",
                                  "Quel programme ralentit l'ordinateur ?", "Internet marche-t-il ?",
                                  "Ferme Firefox, il ne répond plus"),
                   ("disk_usage", "system_status", "list_processes", "network_status", "signal_process")),
    HelpCapability("session", ("Monte le son", "Verrouille l'écran", "Éteins l'ordinateur dans une heure",
                               "Empêche la mise en veille pendant le film"),
                   ("volume", "lock_screen", "power_action", "keep_awake")),
    HelpCapability("rappels", ("Rappelle-moi dans 10 minutes de sortir le gâteau",
                               "Préviens-moi à chaque nouveau mail",
                               "Tous les jours à 9 h, vérifie mes mails", "Quelles tâches sont prévues ?",
                               "Annule la tâche 2"),
                   ("schedule_reminder", "schedule_tool", "list_tasks", "cancel_task")),
    HelpCapability("programmation", ("Demande à Claude de corriger ce bogue", "Où en est Claude ?",
                                     "Demande-lui aussi d'ajouter un test", "Arrête Claude"),
                   ("delegate_work",)),
    HelpCapability("réglages", ("Réponds-moi par écrit", "Change de voix", "Traduis ma dictée en anglais",
                                "Quels sont tes réglages ?"),
                   ("set_speech", "set_voice", "set_dictation_translation", "assistant_settings")),
)  # fmt: skip

HELP_REQUESTS = (
    "aide", "à l'aide", "aide-moi", "de l'aide", "j'ai besoin d'aide", "au secours", "aide-mémoire",
    "l'aide-mémoire", "ouvre l'aide", "ouvre l'aide-mémoire", "montre l'aide", "montre-moi l'aide",
    "affiche l'aide", "affiche l'aide-mémoire", "qu'est-ce que je peux te dire",
    "qu'est-ce que je peux dire", "que puis-je dire", "que puis-je te dire", "quelles sont les commandes",
    "quelles sont tes commandes", "quelles commandes", "les commandes", "liste des commandes",
    "la liste des commandes", "donne-moi la liste des commandes", "montre-moi les commandes",
    "montre les commandes", "affiche les commandes", "qu'est-ce que tu sais faire", "que sais-tu faire",
    "qu'est-ce que tu peux faire", "que peux-tu faire", "comment ça marche", "comment tu marches",
    "comment tu fonctionnes",
)  # fmt: skip
# The longest first is not needed: help.py sorts them.
HELP_LEAD_INS = (
    "comment", "comment est-ce que", "quelle est la commande", "quelle commande", "c'est quoi la commande",
    "c'est quelle commande", "quel est le mot", "quels sont les mots", "quel mot",
    "qu'est-ce que je dis", "qu'est-ce que je dois dire", "qu'est-ce qu'il faut dire",
    "qu'est-ce que je peux dire", "qu'est-ce qu'on dit", "que dois-je dire", "que faut-il dire",
    "que dire", "je dis quoi", "on dit quoi", "dis-moi comment", "explique-moi comment",
    "rappelle-moi comment", "tu peux me dire comment", "je voudrais savoir comment",
    "je ne sais plus comment", "je sais plus comment", "j'ai oublié comment",
)  # fmt: skip
HELP_FILLERS = _words(
    """est ce que qu je j on tu il faut faudrait faire fais fait peux peut puis pourrais dois doit
    devrais dire dis dit pour te t me m moi vous demander savoir y a"""
)

# Quick paths (agent/quick.py): frequent requests done at once, without the model. Seen in
# the journal (12 December 2026): opening a folder or an application, closing one, the time,
# the sound, locking the screen, going to sleep, said in many ways (« est-ce que tu peux
# m'ouvrir… », « ouvre-moi… »). Folded words (no accents); the folder patterns come before the
# application ones (« ouvre le dossier X » is never an application).
_OPEN = "ouvre|ouvrir|ouvres|ouvrez"
_LAUNCH = "lance|lancer|lances|lancez|demarre|demarrer|demarres|demarrez"
_GO = "va|vas|aller|allez"
_SOUND = "(le son|le volume)"
_COMPUTER = "l'ordinateur|l'ordi|le pc|la machine|mon ordinateur|mon pc|ma machine"
_NUMBER = "[numero|n|no] {numero}"


def _number_words() -> dict[str, int]:
    """1 to 999, folded, hyphens as spaces: « vingt et un », « soixante douze » (« septante deux »
    too), « deux cent cinq »."""
    units = ("", "un", "deux", "trois", "quatre", "cinq", "six", "sept", "huit", "neuf", "dix", "onze",
             "douze", "treize", "quatorze", "quinze", "seize", "dix sept", "dix huit",
             "dix neuf")  # fmt: skip
    small = {word: n for n, word in enumerate(units) if word}
    tens = {"vingt": 20, "trente": 30, "quarante": 40, "cinquante": 50, "soixante": 60, "septante": 70,
            "huitante": 80, "octante": 80, "nonante": 90}  # fmt: skip
    for word, ten in tens.items():
        small[word] = ten
        for n in range(1, 20 if word == "soixante" else 10):
            small[f"{word} {'et ' if n in (1, 11) else ''}{units[n]}"] = ten + n
    small |= {"quatre vingt": 80, "quatre vingts": 80}
    small |= {f"quatre vingt {units[n]}": 80 + n for n in range(1, 20)}
    words = dict(small)
    for n in range(1, 10):
        hundred = "cent" if n == 1 else f"{units[n]} cent"
        words |= {hundred: 100 * n, f"{hundred}s": 100 * n}
        words |= {f"{hundred} {word}": 100 * n + value for word, value in small.items()}
    return words


QUICK_PHRASES = (
    QuickPhrase(("quelle heure est il", "quelle heure il est", "il est quelle heure", "tu as l'heure",
                 "t'as l'heure", "donne moi l'heure", "dis moi l'heure", "dis moi quelle heure il est"),
                "time", example="Quelle heure est-il ?"),
    QuickPhrase(("quel jour sommes nous", "quel jour on est", "on est quel jour", "quel jour est on",
                 "quel jour est il", "quel jour est on aujourd'hui", "quel jour sommes nous aujourd'hui",
                 "on est quel jour aujourd'hui", "quelle est la date", "quelle est la date d'aujourd'hui",
                 "quelle date sommes nous", "on est le combien", "quelle date on est", "on est quelle date"),
                "date", example="Quel jour sommes-nous ?"),
    QuickPhrase(("verrouille|verrouiller|verrouilles|verrouillez [l'ecran|mon ecran|la session|ma session|"
                 + _COMPUTER + "]",),
                "tool", "lock_screen", {}, example="Verrouille l'écran"),
    QuickPhrase(("coupe|couper|coupes|coupez " + _SOUND, "mets|mettre|met|mettez [le son] en sourdine",
                 "sourdine"),
                "tool", "volume", {"action": "mute"}, example="Coupe le son"),
    QuickPhrase(("remets|remettre|remet|remettez|retablis|retablir|rallume|rallumer " + _SOUND,
                 "enleve|enlever|enlevez|retire|retirer|retirez|coupe|couper la sourdine"),
                "tool", "volume", {"action": "unmute"}, example="Remets le son"),
    QuickPhrase(("monte|monter|montes|montez|augmente|augmenter|augmentes|augmentez " + _SOUND,
                 "plus fort", "parle plus fort", "mets|mettre le son plus fort"),
                "tool", "volume", {"action": "up"}, example="Monte le son"),
    QuickPhrase(("baisse|baisser|baisses|baissez|diminue|diminuer|diminues|diminuez " + _SOUND,
                 "moins fort", "parle moins fort", "mets|mettre le son moins fort"),
                "tool", "volume", {"action": "down"}, example="Baisse le son"),
    QuickPhrase(("mets|mettre|met|mettez (" + _COMPUTER + ") en veille",
                 "mets|mettre|met|mettez en veille [" + _COMPUTER + "]", "mise en veille"),
                "tool", "power_action", {"action": "suspend"}, "Je mets l'ordinateur en veille.",
                example="Mets l'ordinateur en veille"),
    QuickPhrase(("montre|montrer|montres|montrez|affiche|afficher|affiches|affichez|mets|mettre|met "
                 "[les|des] numeros [a l'ecran|sur l'ecran|des boutons]",),
                "tool", "show_numbers", {}, example="Montre les numéros"),
    QuickPhrase(("cache|cacher|caches|cachez|masque|masquer|enleve|enlever|enlevez|retire|retirer|efface|"
                 "effacer|ferme|fermer [les|ces] numeros",),
                "tool", "hide_numbers", {}, example="Cache les numéros"),
    QuickPhrase((f"clique|cliquer|cliques|cliquez|clic|clics|click [sur] [le|la] {_NUMBER}",
                 f"appuie|appuyer|appuies|appuyez sur [le|la] {_NUMBER}",
                 f"selectionne|selectionner|choisis|choisir [le|la] {_NUMBER}"),
                "number", "click_number", {}, "Je clique sur le {name}.", example="Clique 12"),
    QuickPhrase((f"{_OPEN} [le|la] {_NUMBER}",
                 f"double [clique|cliquer|cliques|cliquez|clic|click] [sur] [le|la] {_NUMBER}"),
                "number", "click_number", {"action": "ouvrir"}, "J'ouvre le {name}.",
                example="Ouvre le 12"),
    QuickPhrase((f"{_OPEN}|{_LAUNCH} [le|mon] dossier {{dossier}}",
                 f"{_GO} dans [le|mon] dossier {{dossier}}", f"{_OPEN} mes {{dossier}}"),
                "folder", answer="J'ouvre {name}.", example="Ouvre le dossier Documents"),
    QuickPhrase((f"{_OPEN}|{_LAUNCH} [l'application|le logiciel|le programme] {{application}}",),
                "app", answer="Je lance {name}.", example="Ouvre le navigateur, lance Writer"),
    QuickPhrase(("ferme|fermer|fermes|fermez|quitte|quitter|quittes|quittez [l'application|le logiciel|"
                 "le programme|la fenetre] {fenetre}",),
                "close", answer="Je ferme {name}.", example="Ferme le gestionnaire de fichiers"),
)  # fmt: skip
QUICK_LEAD_INS = (
    "est ce que tu peux", "est ce que tu pourrais", "est ce que tu veux bien", "est ce que tu voudrais",
    "tu peux", "tu pourrais", "tu veux bien", "peux tu", "pourrais tu", "veux tu", "voudrais tu",
    "je voudrais que tu", "je veux que tu", "j'aimerais que tu", "j'aimerais bien que tu",
    "il faut que tu", "ok", "bon", "alors", "euh", "et", "oui", "maintenant",
)  # fmt: skip
# Words in a hole sending the request to the model: something more is asked
# (« ouvre Firefox sur la météo », « ferme Writer dans 10 minutes », « lance Writer et écris… »).
QUICK_STOPS = _words(
    """et puis sur avec dans pour qui que quand si mais ensuite apres avant a au aux en pendant
    jusqu ce cet cette ces ca cela celui celle tout tous toutes son sa ses leur"""
)


def _time(hour: int, minute: int) -> str:
    return f"{hour} h {minute:02d}" if minute else f"{hour} h"


WEEKDAYS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
MONTHS = ("janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre",
          "octobre", "novembre", "décembre")  # fmt: skip


def _date(weekday: int, day: int, month: int, year: int) -> str:
    return f"{WEEKDAYS[weekday]} {'1er' if day == 1 else day} {MONTHS[month - 1]} {year}"


RULES = LanguageRules(
    code="fr",
    dictee_style=DICTEE_STYLE,
    command_style="Ouvre le dossier workspace slash projets slash factures.",
    name_confirm_prompt="Bon, c'est fait. {name}, ouvre le dossier Documents.",
    name_check_prompts=(
        "Bon, c'est fait. {name}, quelle heure est-il ?",
        "Voilà. {name}, mets le son plus fort.",
    ),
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
    request_too_long="Demande trop longue : je ne l'ai pas envoyée.",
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
    fallback_question="Le modèle principal ne répond pas, c'est le modèle de secours qui demande. {question}",
    plan_question="Je vais {plan}. Je peux y aller ?",
    plan_need_question="Pour continuer, je dois {need}, pour : {plan}. Je fais tout le plan ?",
    macro_question="Je lance la macro « {name} »{values} ?",
    macro_save_question="J'enregistre la macro « {name} » : {plan}. D'accord ?",
    macro_replace_question="Je remplace la macro « {name} » par : {plan}. D'accord ?",
    macro_delete_question="Je supprime la macro « {name} ». D'accord ?",
    click_question="{action} : pour l'autoriser, cliquez sur Autoriser dans la fenêtre. Ou dites non.",
    click_needed="Pour cela, un oui à la voix ne suffit pas : cliquez sur Autoriser dans la fenêtre, "
    "ou dites non.",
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
    agent_dictation_intro="Je t'écoute. Dis « {name}, c'est fini » quand tu as terminé.",
    help_requests=HELP_REQUESTS,
    help_lead_ins=HELP_LEAD_INS,
    help_fillers=HELP_FILLERS,
    help_entries=HELP_ENTRIES,
    help_capabilities=HELP_CAPABILITIES,
    help_opened="Voici l'aide-mémoire.",
    help_in_dictation=(
        "Pour finir : {name}, fin de dictée. Pour effacer : {name}, efface le dernier mot, ou efface "
        "la phrase. Pour tout abandonner : {name}, laisse tomber."
    ),
    help_capabilities_title="Ce que je sais faire",
    help_say="Dites : {phrase}.",
    quick_phrases=QUICK_PHRASES,
    bare_commands=(BareCommand(("plus haut",), "pageup"), BareCommand(("plus bas",), "pagedown")),
    quick_lead_ins=QUICK_LEAD_INS,
    quick_courtesy=("s'il te plait", "s'il vous plait", "stp", "svp", "merci", "maintenant", "vite"),
    quick_pronoun_prefixes=("m'", "me "),
    quick_pronouns=("moi",),
    quick_stops=QUICK_STOPS,
    quick_articles=("le", "la", "les", "l'", "mon", "ma", "mes", "un", "une"),
    quick_home_words=frozenset({"personnel", "perso", "maison", "home", "utilisateur"}),
    quick_home_name="le dossier personnel",
    quick_time="Il est {time}.",
    quick_date="Nous sommes le {date}.",
    number_words=_number_words(),
    spoken_time=_time,
    spoken_date=_date,
    quick_refused="D'accord, je ne le fais pas.",
    quick_denied="Je n'ai pas le droit de {action} : c'est interdit dans les autorisations.",
    quick_failed="Ça n'a pas marché : {error}",
    quick_save_question="J'enregistre la commande rapide « {name} » : {plan}. D'accord ?",
    quick_replace_question="Je remplace la commande rapide « {name} » par : {plan}. D'accord ?",
    quick_delete_question="Je supprime la commande rapide « {name} ». D'accord ?",
    quick_title=_QUICK,
    quick_explain="faites tout de suite, sans le modèle",
    quick_own_explain="votre commande rapide",
    macro_own_explain="votre macro",
)
