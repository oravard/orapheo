"""Cheat sheet (help.py): its lines, and the help asked by voice without the model."""

import pytest

from aivoicecontrol.agent.agent import system_prompt
from aivoicecontrol.agent.conversation import is_forget_request
from aivoicecontrol.config import Config
from aivoicecontrol.help import HelpCatalog, catalog_for, commands_for_model
from aivoicecontrol.i18n import get_rules
from aivoicecontrol.wake.names import is_phrase

RULES = get_rules("fr")


@pytest.fixture
def catalog():
    return HelpCatalog(RULES, "Jason", dictation_key="KEY_RIGHTCTRL", command_key="KEY_RIGHTSHIFT")


def test_every_phrase_shown_is_a_command():
    """The lines stay true to the lists the commands are recognized from."""
    rules = RULES
    known = (
        rules.dictation_start
        + rules.dictation_end
        + rules.dictation_cancel
        + tuple(rules.voice_commands)
        + tuple(" ".join(p) for p in rules.edit_commands)
        + rules.cancel_phrases
        + rules.stop_listening
        + rules.resume_listening
        + rules.help_requests
    )
    for entry in rules.help_entries:
        if not entry.phrase.startswith("{name}, ") or "…" in entry.phrase:
            continue
        said = entry.phrase.removeprefix("{name}, ")
        assert is_phrase(said, known) or is_forget_request(said), said
    assert is_phrase("Reprends l'écoute", rules.resume_listening)


@pytest.mark.parametrize(
    ("question", "phrase"),
    [
        ("Comment je fais pour effacer un mot ?", "Jason, efface le dernier mot"),
        ("Comment j'arrête la dictée ?", "Jason, fin de dictée"),
        ("Quelle est la commande pour finir la dictée ?", "Jason, fin de dictée"),
        ("J'ai oublié comment on termine la dictée", "Jason, fin de dictée"),
        ("Comment on fait pour sortir du mode dictée ?", "Jason, fin de dictée"),
        ("Comment faire pour effacer la dernière phrase ?", "Jason, efface la phrase"),
        ("Comment annuler la dictée ?", "Jason, laisse tomber"),
        ("Comment effacer ce que je viens de dicter ?", "Jason, annule"),
        ("Comment dicter un texte ?", "Jason, dictée"),
        ("Qu'est-ce que je dis pour mettre une virgule ?", "Virgule, point, à la ligne…"),
        ("Comment passer en ponctuation automatique ?", "Jason, ponctuation automatique"),
        ("Comment on fait pour te faire taire ?", "Jason, laisse tomber"),
        ("Comment arrêter la lecture ?", "Jason, laisse tomber"),
        ("Comment je fais pour que tu arrêtes d'écouter ?", "Jason, arrête d'écouter"),
        ("Comment reprendre l'écoute, s'il te plaît ?", "Reprends l'écoute"),
        ("Comment démarrer une nouvelle conversation ?", "Jason, nouvelle conversation"),
        ("Comment je dicte avec le clavier ?", "Ctrl droite maintenue"),
        ("Jason, comment je fais pour effacer un mot ?", "Jason, efface le dernier mot"),
    ],
)
def test_question_about_a_command(catalog, question, phrase):
    asked = catalog.request(question)
    assert asked is not None and not asked.general
    assert asked.item.phrase == phrase
    assert asked.item.answer


@pytest.mark.parametrize(
    "request_",
    [
        "Comment faire pour monter le son ?",  # the model: it does it, or says what to say
        "Comment écrire un mail à Paul ?",
        "Comment faire pour changer le fond d'écran ?",
        "Comment vas-tu ?",
        "Ouvre le navigateur.",
        "Efface le fichier brouillon.",
    ],
)
def test_other_requests_go_to_the_model(catalog, request_):
    assert catalog.request(request_) is None


@pytest.mark.parametrize(
    "request_",
    ["Aide", "Jason, aide-moi.", "Qu'est-ce que je peux te dire ?", "Quelles sont les commandes ?"],
)
def test_the_whole_cheat_sheet(catalog, request_):
    asked = catalog.request(request_)
    assert asked is not None and asked.general


def test_answers(catalog):
    assert catalog.request("Comment j'arrête la dictée ?").item.answer == "Dites : Jason, fin de dictée."
    answer = catalog.request("Comment reprendre l'écoute ?").item.answer
    assert answer.startswith("Maintenez Maj droite et dites : reprends l'écoute.")


def test_during_a_dictation_only_its_own_commands(catalog):
    assert (
        catalog.request("Comment j'arrête la dictée ?", dictation=True).item.phrase == "Jason, fin de dictée"
    )
    assert catalog.request("Comment démarrer une nouvelle conversation ?", dictation=True) is None
    assert catalog.request("Comment je dicte avec le clavier ?", dictation=True) is None


def test_keys_from_the_configuration():
    config = Config()
    config.wake.name = "Orphéus"
    config.hotkey.command_key = ""  # disabled: no line about it
    catalog = catalog_for(config)
    phrases = [phrase for _, rows in catalog.sections() for phrase, _, _ in rows]
    assert "Orphéus, fin de dictée" in phrases and "Ctrl droite deux fois" in phrases
    assert not any("Maj droite" in p for p in phrases) and "Reprends l'écoute" not in phrases


def test_capabilities_offered_to_the_model():
    offered = {"web_search", "volume"}
    catalog = HelpCatalog(RULES, "Jason", available=lambda tools: bool(offered & set(tools)))
    title, rows = catalog.sections()[-1]
    assert title == "Ce que je sais faire"
    assert {label for _, label, _ in rows} == {"web", "session"}


def test_search_in_the_window():
    found = HelpCatalog.found
    assert found("finir", "Jason, fin de dictée", "termine", ("termin", "fin"))
    assert found("arrêter dictée", "Jason, fin de dictée", "termine", ("arret", "dict"))
    assert found("mail", "« Écris un mail à Paul »", "mails", ())
    assert not found("mail", "Jason, fin de dictée", "termine", ("termin", "fin"))
    assert found("", "Jason, fin de dictée", "termine", ())


def test_the_model_knows_the_commands():
    commands = commands_for_model(RULES)
    assert "« fin de dictée »" in commands and "« efface le dernier mot »" in commands
    assert "{name}" not in commands and "…" not in commands.split(")")[0]
    prompt = system_prompt(commands=commands)
    assert "n'agis pas" in prompt and "« fin de dictée »" in prompt
    assert "n'agis pas" not in system_prompt()


@pytest.mark.parametrize(
    ("question", "phrase"),
    [
        ("Comment je fais pour créer une macro ?", "Quand je dis « … », fais …"),
        ("Comment enregistrer ce que tu viens de faire comme macro ?", "Retiens ça comme macro « … »"),
        ("Comment lancer une macro ?", "« prépare le TP 3 »"),
        ("Comment voir mes macros ?", "Liste mes macros"),
        ("Comment supprimer une macro ?", "Supprime la macro « … »"),
        ("Comment supprimer une commande rapide ?", "Supprime la macro « … »"),
        ("Comment renommer une macro ?", "Menu de l'icône › Macros…"),
        ("Comment créer une commande rapide ?", "Retiens ça comme commande rapide « … »"),
    ],
)
def test_question_about_macros(catalog, question, phrase):
    asked = catalog.request(question)
    assert asked is not None and asked.item.phrase == phrase
    assert asked.item.answer


def test_macros_and_quick_commands_shown():
    catalog = HelpCatalog(RULES, "Jason", own_quick=("mon projet",), own_macros=("prépare le TP {numéro}",))
    sections = dict(catalog.sections())
    titles = [title for title, _ in catalog.sections()]
    assert titles.index("Macros") < titles.index("Commandes rapides") < titles.index("Ce que je sais faire")
    macros = [(phrase, explain) for phrase, explain, _ in sections["Macros"]]
    assert macros[0][0] == "Quand je dis « … », fais …"
    assert macros[-1] == ("« prépare le TP {numéro} »", "votre macro")
    quick = [phrase for phrase, _, _ in sections["Commandes rapides"]]
    assert quick[0] == "Retiens ça comme commande rapide « … »"  # how to make one, then the provided ones
    assert "« Quelle heure est-il ? »" in quick and quick[-1] == "« mon projet »"


def test_without_macros_nor_quick_paths():
    catalog = HelpCatalog(RULES, "Jason", quick=False, macros=False, own_macros=("prépare le TP",))
    titles = [title for title, _ in catalog.sections()]
    assert "Macros" not in titles and "Commandes rapides" not in titles
    assert catalog.request("Comment créer une macro ?") is None
    # quick paths without macros: the provided ones, not how to make one (needs the macro tools)
    catalog = HelpCatalog(RULES, "Jason", macros=False)
    quick = [phrase for phrase, _, _ in dict(catalog.sections())["Commandes rapides"]]
    assert quick[0] == "« Quelle heure est-il ? »"


def test_own_macros_as_said(monkeypatch, tmp_path):
    from aivoicecontrol import help as help_module
    from aivoicecontrol.agent.macros import Macro, MacroBook

    book = MacroBook(tmp_path / "macros.toml")
    book.put(Macro("prépare le TP", ["créer le dossier TP {numéro}"], ["numéro"]))
    book.put(Macro("demande à Paul {question}", ["écrire à Paul : {question}"], ["question"]))
    monkeypatch.setattr("aivoicecontrol.agent.macros.MacroBook", lambda: book)
    assert help_module._own_macros() == ["prépare le TP {numéro}", "demande à Paul {question}"]


def test_capabilities_name_real_tools():
    """A line shows when one of its tools is offered: a misspelt one would never count."""
    import re
    from pathlib import Path

    import aivoicecontrol

    source = "".join(
        p.read_text(encoding="utf-8") for p in Path(aivoicecontrol.__file__).parent.rglob("*.py")
    )
    for capability in RULES.help_capabilities:
        for tool in capability.tools:
            assert re.search(rf"def {tool}\(", source), (capability.label, tool)


def test_an_example_shown_once():
    with_quick = [p for _, rows in HelpCatalog(RULES, "Jason").sections() for p, _, _ in rows]
    assert with_quick.count("« Monte le son »") == 1
    without = dict(HelpCatalog(RULES, "Jason", quick=False).sections())
    assert "« Monte le son »" in [p for p, _, _ in without["Ce que je sais faire"]]
