import json
from pathlib import Path

import pytest

from orapheo.dictation.postprocess import CONTEXT_TIMEOUT_S, DictationFormatter, PlainFormatter

CORPUS = Path(__file__).parent / "corpus"
NBSP, NNBSP = "\u00a0", "\u202f"
VOCABULARY = ["Orapheo", "pytest", "VS Code", "Jean"]


def fmt(raw, **kw):
    """Format one dictation in a fresh context; trailing separator removed."""
    return DictationFormatter(**kw).format(raw).text.rstrip(" ")


def plain(text):
    """Comparable form: ordinary spaces and apostrophes."""
    return text.replace(NBSP, " ").replace(NNBSP, " ").replace("’", "'")


# --- corpus ---------------------------------------------------------------------------

# Differences that come from the transcription itself, not from the post-processing.
STT_DIFFERENCES = {
    "amb-03": "En informatique, les nombres à virgule flottantes posent des problèmes de précision.",
    "amb-05": "Mais les guillemets autour du titre.",
    "dict-04": "La réunion est reportée (sauve contre ordre) ; merci de prévenir l'équipe.",
    "hes-01": "Alors je pense qu'on devrait partir vers 10 heures.",
    "voc-02": (
        "La facture du 3 mars 2026 s'élève à 1250 euros et 50 centimes, soit 12 % de plus que l'an dernier."
    ),
    "voc-03": "Ces enfants ont posé leur verre vert dans la fenêtre, c'est ce qu'ils voulaient.",
    "voc-04": "Rendez-vous à 14h30 au 12 rue Victor Hugo.",
    "list-01": "Les courses :\n- du pain\n- du lait.",  # final « point » said during the recording
}


def _corpus():
    items = json.loads((CORPUS / "sentences.json").read_text(encoding="utf-8"))["items"]
    raw = json.loads((CORPUS / "transcripts.json").read_text(encoding="utf-8"))["transcripts"]
    return [
        pytest.param(raw[i["id"]], i["mode"], STT_DIFFERENCES.get(i["id"], i["expected"]), id=i["id"])
        for i in items
        if i["id"] in raw  # items not yet recorded have no transcript
    ]


@pytest.mark.parametrize("raw,mode,expected", _corpus())
def test_corpus(raw, mode, expected):
    assert plain(fmt(raw, punctuation=mode, vocabulary=VOCABULARY)) == expected


# --- spoken punctuation and ambiguities ------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("bonjour virgule ça va point d'interrogation", "Bonjour, ça va ?"),
        ("fin point nouveau paragraphe suite", "Fin.\n\nSuite"),
        ("si tu es d'accord virgule point", "Si tu es d'accord."),  # changed their mind
        ("bon virgule point d'interrogation", "Bon ?"),
        ("fin retour à la ligne suite", "Fin\nSuite"),
        ("voici point-virgule voilà", "Voici ; voilà"),
        ("attention point d'exclamation", "Attention !"),
        ("et puis point final", "Et puis."),
        ("il hésite points de suspension", "Il hésite…"),
        ("voir ouvrez la parenthèse annexe fermez la parenthèse point", "Voir (annexe)."),
        ("liste deux points à la ligne tiret pain à la ligne tiret lait", "Liste :\n- pain\n- lait"),
        ("liste deux points à la ligne tirez pain à la ligne tirer lait", "Liste :\n- pain\n- lait"),
        ("il faut tirer la porte point à la ligne tiré au sort", "Il faut tirer la porte.\n- au sort"),
        ("rue victor trait d'union hugo", "Rue victor-hugo"),
        ("pi vaut 3 virgule 14", "Pi vaut 3,14"),
        ("version 2 point 5 point", "Version 2.5."),
    ],
)
def test_spoken_punctuation(raw, expected):
    assert plain(fmt(raw)) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("c'est le dernier point virgule je crois", "C'est le dernier point, je crois"),
        ("l'an dernier point", "L'an dernier."),
        ("un point c'est tout", "Un point c'est tout"),
        ("son point de vue point", "Son point de vue."),
        ("au point mort point", "Au point mort."),
        ("fin point de toute façon on verra", "Fin. De toute façon on verra"),
        ("mets une virgule ici", "Mets une virgule ici"),
        ("à la ligne 12 virgule il manque un mot", "À la ligne 12, il manque un mot"),
        ("les deux points communs point", "Les deux points communs."),
        ("il a gagné deux points point", "Il a gagné deux points."),
        ("la nouvelle ligne de métro", "La nouvelle ligne de métro"),
    ],
)
def test_ambiguous_words_stay_words(raw, expected):
    assert plain(fmt(raw)) == expected


def test_whisper_punctuation_is_dropped_in_dictee_mode():
    assert (
        fmt("Bonjour, virgule. Comment vas-tu ? Point d'interrogation.") == f"Bonjour, comment vas-tu{NNBSP}?"
    )


# --- typography ------------------------------------------------------------------------


def test_french_spaces_and_apostrophe():
    out = fmt(
        "il m'a dit deux points ouvrez les guillemets oui fermez les guillemets point virgule 12% point"
    )
    assert out == f"Il m’a dit{NBSP}: «{NBSP}Oui{NBSP}»{NNBSP}; 12{NBSP}%."


def test_typography_options_off():
    out = fmt("il m'a dit deux points oui", nonbreaking_spaces=False, typographic_apostrophe=False)
    assert out == "Il m'a dit : oui"


def test_auto_mode_keeps_whisper_punctuation_with_french_typography():
    out = fmt('Tu viens ce soir? On ira au cinéma, "si tu veux".', punctuation="auto")
    assert out == f"Tu viens ce soir{NNBSP}? On ira au cinéma, «{NBSP}si tu veux{NBSP}»."


def test_auto_mode_does_not_convert_spoken_words():
    assert fmt("Sur ce point, virgule.", punctuation="auto") == "Sur ce point, virgule."


def test_generic_language_has_no_french_spaces():
    assert fmt("Really? Yes: done.", language="en", punctuation="auto") == "Really? Yes: done."


# --- words ------------------------------------------------------------------------------


def test_vocabulary_casing_is_kept_at_sentence_start():
    assert fmt("pytest point vs code point jean", vocabulary=VOCABULARY) == "pytest. VS Code. Jean"


def test_elisions():
    assert plain(fmt("je crois que il pense que on part si il pleut")) == (
        "Je crois qu'il pense qu'on part s'il pleut"
    )


def test_fillers_are_dropped():
    assert fmt("alors euh on y va hum point") == "Alors on y va."
    assert fmt("Alors, euh, on y va.", punctuation="auto") == "Alors, on y va."


@pytest.mark.parametrize("raw", ["merci", "Merci.", "Merci d'avoir regardé cette vidéo !", " ", ""])
def test_hallucinations_are_dropped(raw):
    assert DictationFormatter().format(raw).empty


def test_subtitle_credit_removed_inside_text():
    out = fmt("Bonne journée. Sous-titres réalisés par la communauté d'Amara.org", punctuation="auto")
    assert out == "Bonne journée."


def test_genuine_thanks_are_kept():
    assert fmt("merci pour tout point") == "Merci pour tout."


# --- continuity between dictations ----------------------------------------------------------


def test_dictations_continue_each_other():
    f = DictationFormatter()
    assert f.format("bonjour virgule").text == "Bonjour, "
    assert f.format("comment vas-tu point").text == "comment vas-tu. "
    assert f.format("à la ligne merci").text == "\nMerci "  # "merci" not alone: kept
    edit = f.format("point")  # attached to the previous word: its trailing separator is erased
    assert (edit.backspaces, edit.text) == (1, ". ")
    assert f.format("au revoir").text == "Au revoir "


def test_sentence_end_replaces_the_comma_of_the_previous_dictation():
    f = DictationFormatter()
    f.format("si tu es d'accord virgule")
    edit = f.format("point")
    assert (edit.backspaces, edit.text) == (2, ". ")


def test_punctuation_at_start_erases_the_separator():
    f = DictationFormatter()
    f.format("bonjour")
    edit = f.format("point d'interrogation")
    assert (edit.backspaces, edit.text) == (1, f"{NNBSP}? ")


def test_context_forgotten_after_a_pause():
    now = [0.0]
    f = DictationFormatter(clock=lambda: now[0])
    f.format("bonjour")
    now[0] += CONTEXT_TIMEOUT_S + 1
    assert f.format("suite").text == "Suite "
    assert f.format("annule").message == "dernière dictée annulée"
    assert f.format("annule").message == "rien à annuler"


def test_reset_forgets_context():
    f = DictationFormatter()
    f.format("bonjour")
    f.reset()
    assert f.format("suite").text == "Suite "


# --- editing and voice commands ---------------------------------------------------------------


def test_delete_last_word_inside_dictation():
    assert fmt("je pars demain matin efface le dernier mot soir point") == "Je pars demain soir."
    out = fmt("Je pars demain matin, efface le dernier mot, soir.", punctuation="auto")
    assert out == "Je pars demain soir."


def test_delete_last_word_of_previous_dictation():
    f = DictationFormatter()
    f.format("je pars demain matin point")  # "Je pars demain matin. "
    edit = f.format("efface le dernier mot soir point")
    assert (edit.backspaces, edit.text) == (len("matin. "), "soir. ")


def test_delete_sentence():
    assert fmt("bonjour point il fait beau efface la phrase au revoir point") == "Bonjour. Au revoir."
    f = DictationFormatter()
    f.format("bonjour point il fait beau point")  # "Bonjour. Il fait beau. "
    edit = f.format("efface la phrase")
    assert (edit.backspaces, edit.text) == (len("Il fait beau. "), "")
    f.format("il fait")
    edit = f.format("froid efface la dernière phrase")  # sentence started in the previous dictation
    assert (edit.backspaces, edit.text) == (len("Il fait "), "")


def test_undo_restores_erased_text():
    f = DictationFormatter()
    f.format("je pars demain matin point")
    f.format("efface le dernier mot soir point")
    edit = f.format("annule")
    assert (edit.backspaces, edit.text) == (len("soir. "), "matin. ")
    edit = f.format("Annule.")
    assert (edit.backspaces, edit.text) == (len("Je pars demain matin. "), "")
    assert f.format("annule").empty


def test_punctuation_mode_voice_commands():
    f = DictationFormatter(vocabulary=["pytest"])
    assert "virgule" in f.prompt
    assert f.format("ponctuation automatique").message == "ponctuation automatique"
    assert f.punctuation == "auto" and f.prompt == "pytest."
    assert f.format("Ponctuation dictée.").message == "ponctuation dictée"
    assert f.punctuation == "dictee"


def test_plain_formatter():
    assert PlainFormatter("p").format(" bonjour ").text == "bonjour "
    assert PlainFormatter().format("  ").empty


def test_misheard_dash_continues_a_list_across_dictations():
    f = DictationFormatter()
    f.format("courses deux points à la ligne tirez pain à la ligne")
    assert f.format("tirez lait").text == "- lait "
    assert DictationFormatter().format("tirez la porte").text == "Tirez la porte "  # unknown context


def test_mode_command_at_start_switches_before_transcribing_again():
    f = DictationFormatter()
    assert f.leading_mode_switch("ponctuation automatique je pense que oui") is True
    assert f.punctuation == "auto"
    # second transcription, made with the "auto" prompt
    edit = f.format("Ponctuation automatique. Je pense que oui.")
    assert (edit.text, edit.message) == ("Je pense que oui. ", "ponctuation automatique")


def test_mode_command_at_start_in_current_mode_needs_no_new_transcription():
    f = DictationFormatter()
    assert f.leading_mode_switch("ponctuation dictée bonjour") is False
    assert f.format("ponctuation dictée bonjour point").text == "Bonjour. "
    assert f.leading_mode_switch("bonjour ponctuation automatique") is False


def test_mode_command_at_end_applies_to_the_next_dictation():
    f = DictationFormatter(punctuation="auto")
    edit = f.format("Je pars demain, ponctuation dictée.")
    assert (edit.text, edit.message) == ("Je pars demain ", "ponctuation dictée")
    assert f.punctuation == "dictee"
    f = DictationFormatter(punctuation="auto")
    assert f.format("Il fait beau. Ponctuation dicté.").text == "Il fait beau. "


def test_mode_words_inside_the_text_are_kept():
    out = fmt("la ponctuation automatique de whisper est correcte point")
    assert out == "La ponctuation automatique de whisper est correcte."


def test_command_prompt_and_request_cleaning():
    f = DictationFormatter("fr", "dictee", ["Orapheo", "pytest"])
    assert f.command_prompt == "Ouvre le dossier workspace slash projets slash factures. Orapheo, pytest."
    assert f.clean_request("  Ouvre   le projet, euh, Orapheo. ") == "Ouvre le projet, euh, Orapheo."
    assert f.clean_request("Merci.") == ""
    assert f.clean_request("Merci pour tout") == "Merci pour tout"
    assert (
        DictationFormatter("fr").command_prompt == "Ouvre le dossier workspace slash projets slash factures."
    )
    assert DictationFormatter("de").command_prompt is None
    assert f.clean_request("Ouvre workspace slash Surveo Slash target.") == "Ouvre workspace/Surveo/target."
    assert f.clean_request("ouvre documents barre oblique factures") == "ouvre documents/factures"
    assert f.clean_request("Ouvre le dossier slashdot") == "Ouvre le dossier slashdot"
    plain = PlainFormatter("x")
    assert plain.command_prompt == "x" and plain.clean_request(" a ") == "a"


def test_request_of_vocabulary_alone_is_the_prompt_copied_back():
    # Whisper hearing a noise writes back the end of the command prompt: the vocabulary.
    f = DictationFormatter("fr", "dictee", ["Orapheo", "DeepSeek", "Claude Code"])
    assert f.clean_request("Orapheo.") == ""
    assert f.clean_request("Orapheo, DeepSeek.") == ""
    assert f.clean_request(" deepseek, Orapheo ") == ""
    assert f.clean_request("Claude Code.") == ""
    assert f.clean_request("Claude.") == "Claude."  # part of a term only
    assert f.clean_request("Ouvre le projet Orapheo.") == "Ouvre le projet Orapheo."
    assert f.clean_request("DeepSeek ?") == ""
    assert DictationFormatter("fr").clean_request("Orapheo.") == "Orapheo."


def test_replacements_of_the_user():
    lines = ["gite hub = GitHub", "gite = gîte", "mon mail = jean@example.org", "cdt = cordialement",
             "genre =", "le point final = la fin", "sans signe égal"]  # fmt: skip

    def said(raw, **kw):
        return plain(fmt(raw, replacements=lines, **kw))

    assert said("ouvre Gite Hub point") == "Ouvre GitHub."  # the longest first
    assert said("mon mail virgule c'est mon mail") == "jean@example.org, c'est jean@example.org"
    assert said("cdt") == "Cordialement"  # an ordinary word starts the sentence
    assert said("c'est genre fini") == "C'est fini"
    assert said("voilà le point final") == "Voilà la fin"  # before the spoken punctuation
    assert said("Le gite, le Gite Hub.", punctuation="auto") == "Le gîte, le GitHub."
    assert said("un gîte") == "Un gîte" and said("sans signe égal") == "Sans signe égal"
    # what is written is never taken for a command
    assert plain(fmt("fini stop", replacements=["stop = point"])) == "Fini point"
    assert DictationFormatter(replacements=lines).clean_request("ouvre gite hub") == "ouvre gite hub"
