"""The user's macros (agent/macros.py): recorded plans started by a phrase."""

import asyncio

from test_agent import TEST_SERVER, ScriptedLlm, reply
from test_plan import CONFIRMING, asking

from aivoicecontrol.agent.agent import PLANNED, Action, Agent, system_prompt
from aivoicecontrol.agent.journal import action_request
from aivoicecontrol.agent.llm import ToolCall
from aivoicecontrol.agent.macros import (
    Macro,
    MacroBook,
    check,
    clean_name,
    done_steps,
    macro_rule,
    with_params,
)
from aivoicecontrol.agent.permissions import Policy
from aivoicecontrol.agent.tools import ToolHub
from aivoicecontrol.config import PermissionsConfig
from aivoicecontrol.dictation.service import confirm_sentence
from aivoicecontrol.i18n import get_rules

FREE = Policy(PermissionsConfig(models={"m": {"risky": "allow"}}))
TP = Macro("prépare le TP", ["effacer le TP {numéro}", "effacer b"], ["numéro"], True)


def run_requests(llm, requests, book, **options):
    """Several requests to the same agent (``from_previous`` needs the one before)."""

    async def main():
        async with ToolHub([TEST_SERVER]) as hub:
            agent = Agent(llm, hub, macros=book, **options)
            return [await agent.run(r, prompt="système") for r in requests]

    return asyncio.run(main())


def test_the_book_keeps_macros_in_a_file_the_user_can_edit(tmp_path):
    path = tmp_path / "macros.toml"
    book = MacroBook(path)
    assert book.macros() == [] and book.get("x") is None
    assert book.put(TP) is False
    text = path.read_text(encoding="utf-8")
    assert '"effacer le TP {numéro}",' in text and "# Exemple :" in text
    assert MacroBook(path).macros() == [TP]
    assert book.get("Prépare le T.P.") is None  # the dots make another name
    assert book.get(" Prépare le tp ") == TP  # case and accents do not count

    # edited by hand: read again
    path.write_text(
        text.replace("effacer b", "effacer c") + '\n[[macro]]\nname = "range"\nsteps = ["ranger"]\n',
        encoding="utf-8",
    )
    assert [m.steps[-1] for m in book.macros()] == ["effacer c", "ranger"]
    assert book.macros()[1].changes is True  # not said: confirmed

    assert book.put(Macro("prépare le TP", ["effacer d"])) is True  # same name: replaced
    assert [m.name for m in book.macros()] == ["prépare le TP", "range"]
    assert book.delete("PRÉPARE LE TP").name == "prépare le TP"
    assert book.delete("prépare le TP") is None
    assert [m.name for m in MacroBook(path).macros()] == ["range"]


def test_a_broken_file_or_macro_is_left_out(tmp_path):
    path = tmp_path / "macros.toml"
    path.write_text("[[macro]\nname = ", encoding="utf-8")
    book = MacroBook(path)
    assert book.macros() == [] and "illisible" in book.problem
    path.write_text(
        '[[macro]]\nname = "a"\nparams = ["m"]\nsteps = ["x {n}"]\n\n[[macro]]\nname = "b"\n'
        'steps = ["y {n}"]\n\n[[macro]]\nsteps = ["z"]\n',
        encoding="utf-8",
    )
    # {n} not declared in a's params: left out; none declared (b): taken from the braces
    assert [(m.name, m.params) for m in book.macros()] == [("b", ["n"])] and book.problem == ""


def test_macro_helpers():
    assert clean_name(" « Prépare le TP. » ") == "prépare le TP"
    assert clean_name("TP du lundi") == "TP du lundi"
    assert check("a", ["x {n}"], []) == "Paramètres entre accolades non déclarés dans params : n."
    assert check("a", ["x"], ["n"]).startswith("Paramètres jamais employés (les écrire {n}")
    assert check("", ["x"], []).startswith("Nom de la macro manquant")
    assert TP.filled({"Numéro": " 3 "}) == ["effacer le TP 3", "effacer b"]
    assert TP.filled({}) == "numéro"
    steps, missing = with_params(
        ["créer « ~/TP 3 »", "copier « ~/m.odt » vers « ~/TP 3/TP3.odt » en 2023"],
        {"numéro": "3", "jour": "lundi"},
    )
    assert steps == ["créer « ~/TP {numéro} »", "copier « ~/m.odt » vers « ~/TP {numéro}/TP3.odt » en 2023"]
    assert missing == ["jour"]


def test_a_macro_runs_as_an_approved_plan(tmp_path):
    book = MacroBook(tmp_path / "macros.toml")
    book.put(TP)
    llm = ScriptedLlm(
        reply("", ToolCall("m", "run_macro", {"name": "Prépare le TP", "values": {"numéro": "3"}})),
        reply("", ToolCall("1", "wipe", {"target": "TP 3"}), ToolCall("2", "step_done", {"step": 1})),
        reply("", ToolCall("3", "wipe", {"target": "b"}), ToolCall("4", "step_done", {"step": 2})),
        reply("C'est fait."),
    )
    confirm, asked = asking("yes")
    [result] = run_requests(llm, ["prépare le TP 3"], book, policy=CONFIRMING, confirm=confirm)
    assert asked == [
        (
            "plan_steps",
            {"steps": ["effacer le TP 3", "effacer b"], "macro": "prépare le TP", "values": {"numéro": "3"}},
        )
    ]
    assert [(a.tool, a.decision) for a in result.actions] == [
        ("run_macro", "confirmed"),
        ("wipe", PLANNED),
        ("step_done", "auto"),
        ("wipe", PLANNED),
        ("step_done", "auto"),
    ]
    assert result.actions[0].result.startswith(
        "Macro « prépare le TP » : plan noté (2 étapes, approuvé par l'utilisateur) : 1. effacer le TP 3 ; "
        "2. effacer b. Commence l'étape 1"
    )
    assert [s["status"] for s in result.plan] == ["fait", "fait"]
    tools = [t["function"]["name"] for t in llm.received[0][1]("m")]
    assert {"run_macro", "save_macro", "list_macros", "delete_macro"} <= set(tools)


def test_the_end_of_a_macro_is_said_briefly(tmp_path):
    """The user wrote its steps: « C'est fait », what a step asks to tell and what went wrong, not
    the steps told again (long answers seen in the journal)."""
    book = MacroBook(tmp_path / "macros.toml")
    book.put(TP)
    llm = ScriptedLlm(
        reply("", ToolCall("m", "run_macro", {"name": "prépare le TP", "values": {"numéro": "3"}})),
        reply("", ToolCall("1", "wipe", {"target": "TP 3"}), ToolCall("2", "step_done", {"step": 1})),
        reply("C'est fait."),  # step 2 forgotten: sent back once
        reply("", ToolCall("3", "step_done", {"step": 2, "skipped": True})),
        reply("C'est fait."),
    )
    [result] = run_requests(llm, ["prépare le TP 3"], book, policy=FREE)
    assert result.answer == "C'est fait."
    sent_back = llm.received[3][0][-1]["content"]
    assert sent_back.startswith("Étapes du plan pas encore faites : 2. effacer b.")
    assert "sans raconter les étapes" in sent_back
    end = llm.received[4][0][-1]["content"]
    assert end.startswith("Étape 2/2 notée sans objet. Toutes les étapes de la macro sont terminées")
    assert "« C'est fait. »" in end and "fichiers et dossiers créés" not in end


def test_a_macro_planned_again_is_still_a_macro(tmp_path):
    book = MacroBook(tmp_path / "macros.toml")
    book.put(TP)
    llm = ScriptedLlm(
        reply("", ToolCall("m", "run_macro", {"name": "prépare le TP", "values": {"numéro": "3"}})),
        reply("", ToolCall("p", "plan_steps", {"steps": ["effacer le TP 3"], "changes": True})),
        reply("", ToolCall("1", "wipe", {"target": "TP 3"}), ToolCall("2", "step_done", {"step": 1})),
        reply("C'est fait."),
    )
    run_requests(llm, ["prépare le TP 3"], book, policy=FREE)
    assert "Toutes les étapes de la macro sont terminées" in llm.received[3][0][-1]["content"]


def test_the_prompt_asks_a_short_answer_after_a_macro(tmp_path):
    book = MacroBook(tmp_path / "macros.toml")
    book.put(TP)
    assert "réponds brièvement" in macro_rule(book)
    # « ouvrir LibreOffice Writer » done with WordCraft, « équivalent » (journal, 15 December 2026)
    assert "jamais un autre à sa place" in macro_rule(book)


def test_a_macro_needs_its_values_and_its_name(tmp_path):
    book = MacroBook(tmp_path / "macros.toml")
    book.put(TP)
    llm = ScriptedLlm(
        reply(
            "",
            ToolCall("m", "run_macro", {"name": "prépare le TP"}),
            ToolCall("n", "run_macro", {"name": "zut"}),
        ),
        reply("Quel numéro ?"),
    )
    [result] = run_requests(llm, ["prépare le TP"], book)
    missing, unknown = (a.result for a in result.actions)
    assert missing.startswith("Macro « prépare le TP » : valeur manquante pour numéro. Demande-la")
    assert unknown.startswith("Pas de macro « zut ». « prépare le TP » (paramètres : numéro) : 1. effacer")
    assert result.plan == []


def test_a_macro_told_by_the_user_is_saved_once_confirmed(tmp_path):
    book = MacroBook(tmp_path / "macros.toml")
    told = {"name": "« Prépare le TP »", "steps": ["effacer le TP {n}", "effacer b"], "params": ["n"]}
    llm = ScriptedLlm(
        reply("", ToolCall("s", "save_macro", told)),
        reply("Non enregistrée."),
        reply("", ToolCall("s", "save_macro", told)),
        reply("Enregistrée."),
    )
    confirm, asked = asking("no", "yes")
    first, second = run_requests(llm, ["quand je dis…", "quand je dis…"], book, confirm=confirm)
    saved = {
        "name": "prépare le TP",
        "steps": ["effacer le TP {n}", "effacer b"],
        "params": ["n"],
        "changes": True,
    }
    assert asked == [("save_macro", saved), ("save_macro", saved)]  # asked even when all is allowed
    assert first.actions[0].decision == "refused"
    assert second.actions[0].result == (
        "Macro « prépare le TP » enregistrée (2 étapes). Elle se lance en disant « prépare le TP » avec n."
    )
    assert book.macros() == [Macro("prépare le TP", ["effacer le TP {n}", "effacer b"], ["n"], True)]


def test_a_macro_made_of_what_was_just_done(tmp_path):
    book = MacroBook(tmp_path / "macros.toml")
    llm = ScriptedLlm(
        # the request before: a plan, a failed call and a read, then the actions
        reply("", ToolCall("p", "plan_steps", {"steps": ["a", "b"], "changes": True})),
        reply(
            "",
            ToolCall("0", "refuse", {"reason": "non"}),
            ToolCall("1", "search_files", {"name": "TP 3"}),
            ToolCall("2", "make", {"path": "~/TP 3/sujet.odt"}),
            ToolCall("3", "step_done", {"step": 1}),
        ),
        reply(
            "", ToolCall("4", "trash_path", {"path": "~/TP 3/vieux"}), ToolCall("5", "step_done", {"step": 2})
        ),
        reply("Fait."),
        # « retiens ce que tu viens de faire sous le nom prépare le TP »
        reply(
            "",
            ToolCall(
                "s",
                "save_macro",
                {"name": "prépare le TP", "from_previous": True, "previous_values": {"numéro": "3"}},
            ),
        ),
        reply("Retenu."),
    )
    confirm, asked = asking("yes")
    run_requests(llm, ["…", "retiens…"], book, policy=FREE, confirm=confirm)
    [macro] = book.macros()
    assert macro.params == ["numéro"] and macro.changes is True
    assert macro.steps == [
        "chercher les fichiers « TP {numéro} »",
        "make « ~/TP {numéro}/sujet.odt »",
        "mettre à la corbeille « ~/TP {numéro}/vieux »",
    ]
    assert asked[0][0] == "save_macro"


def test_a_macro_made_of_reads_only_changes_nothing_but_safe_actions_do(tmp_path):
    book = MacroBook(tmp_path / "macros.toml")
    llm = ScriptedLlm(
        reply("", ToolCall("1", "search_files", {"name": "a"})),
        reply("Rien."),
        reply("", ToolCall("s", "save_macro", {"name": "cherche", "from_previous": True})),
        reply("Retenu."),
        reply("", ToolCall("2", "refuse_not", {})),  # unknown tool: not done, not kept
        reply("", ToolCall("3", "add", {"a": 1, "b": 2}), ToolCall("4", "make", {"path": "~/x"})),
        reply("Fait."),
        reply("", ToolCall("s", "save_macro", {"name": "fais", "from_previous": True})),
        reply("Retenu."),
    )
    confirm, _ = asking("yes", "yes")
    run_requests(llm, ["cherche a", "retiens", "fais", "retiens"], book, policy=FREE, confirm=confirm)
    assert [(m.name, m.changes) for m in book.macros()] == [("cherche", False), ("fais", True)]


def test_nothing_to_remember_or_a_value_not_found(tmp_path):
    book = MacroBook(tmp_path / "macros.toml")
    previous = {"name": "x", "from_previous": True}
    llm = ScriptedLlm(
        reply("", ToolCall("s", "save_macro", previous)),
        reply("Rien."),
        reply("", ToolCall("1", "add", {"a": 1, "b": 2})),
        reply("3"),
        reply("", ToolCall("s", "save_macro", {**previous, "previous_values": {"n": "9"}})),
        reply("Non."),
        reply("", ToolCall("s", "save_macro", previous)),
        reply("Rien."),
    )
    results = run_requests(llm, ["retiens", "calcule", "retiens", "nouvelle conversation", "retiens"], book)
    assert results[0].actions[0].result.startswith("Aucune action faite à la demande précédente")
    assert results[2].actions[0].result.startswith("Valeur de n absente des actions précédentes")
    assert results[4].actions[0].result.startswith("Aucune action faite")
    assert book.macros() == []


def test_list_and_delete_by_voice(tmp_path):
    book = MacroBook(tmp_path / "macros.toml")
    book.put(TP)
    llm = ScriptedLlm(
        reply("", ToolCall("l", "list_macros", {}), ToolCall("d", "delete_macro", {"name": "prepare le tp"})),
        reply("Supprimée."),
    )
    confirm, asked = asking("yes")
    [result] = run_requests(llm, ["supprime la macro"], book, confirm=confirm)
    assert (
        result.actions[0].result
        == "« prépare le TP » (paramètres : numéro) : 1. effacer le TP {numéro} ; 2. effacer b"
    )
    assert asked == [("delete_macro", {"name": "prépare le TP"})]
    assert result.actions[1].result == "Macro « prépare le TP » supprimée."
    assert book.macros() == []


def test_the_prompt_lists_the_macros(tmp_path):
    book = MacroBook(tmp_path / "macros.toml")
    assert macro_rule(book).endswith("Aucune macro enregistrée pour l'instant.")
    book.put(TP)
    rule = macro_rule(book)
    assert "Macros enregistrées : « prépare le TP » (paramètres : numéro)." in rule
    assert rule in system_prompt(macros=rule)


def test_the_macro_questions():
    rules = get_rules("fr")
    run = Action(
        "plan_steps",
        {
            "steps": ["créer le dossier", "ouvrir le sujet"],
            "macro": "prépare le TP",
            "values": {"numéro": "4"},
        },
    )
    assert (
        confirm_sentence(rules, run, action_request(run)) == "Je lance la macro « prépare le TP », numéro 4 ?"
    )
    assert action_request(run) == "lancer la macro « prépare le TP » : créer le dossier, puis ouvrir le sujet"
    save = Action("save_macro", {"name": "prépare le TP", "steps": ["créer le dossier", "ouvrir le sujet"]})
    assert (
        action_request(save)
        == "enregistrer la macro « prépare le TP » : créer le dossier, puis ouvrir le sujet"
    )
    assert confirm_sentence(rules, save, action_request(save)) == (
        "J'enregistre la macro « prépare le TP » : créer le dossier, puis ouvrir le sujet. D'accord ?"
    )
    save.arguments["replaces"] = True
    assert confirm_sentence(rules, save, "").startswith("Je remplace la macro « prépare le TP » par : créer")
    delete = Action("delete_macro", {"name": "prépare le TP"})
    assert confirm_sentence(rules, delete, "") == "Je supprime la macro « prépare le TP ». D'accord ?"


def test_questions_are_shortened_to_be_heard():
    rules = get_rules("fr")
    save = Action(
        "save_macro",
        {
            "name": "prépare la sortie",
            "steps": [
                "créer le dossier « ~/Documents/Essais assistant/Sortie {numéro} »",
                "copier « ~/Documents/Essais assistant/Fiche de sortie.odt » vers "
                "« ~/Documents/Essais assistant/Sortie {numéro} »",
                "en faire « ~/Documents/a b/Fiche.pdf » et/ou l'envoyer",
            ],
        },
    )
    assert confirm_sentence(rules, save, "") == (
        "J'enregistre la macro « prépare la sortie » : créer le dossier « Sortie numéro », copier « Fiche de "
        "sortie » vers « Sortie numéro », puis en faire « Fiche.pdf » et/ou l'envoyer. D'accord ?"
    )
    long = Action("plan_steps", {"steps": [f"étape {i}" for i in range(1, 9)], "changes": True})
    assert confirm_sentence(rules, long, "") == (
        "Je vais étape 1, étape 2, étape 3, étape 4, et 4 autres étapes. Je peux y aller ?"
    )
    five = Action("plan_steps", {"steps": [f"étape {i}" for i in range(1, 6)], "changes": True})
    assert "puis étape 5" in confirm_sentence(rules, five, "")  # one more is said, not counted


def test_a_phrase_said_after_the_macro_name_is_a_parameter(tmp_path):
    book = MacroBook(tmp_path / "macros.toml")
    path = tmp_path / "macros.toml"
    path.write_text(  # written by hand, without params: taken from the braces
        '[[macro]]\nname = "demande à Paul {question}"\nchanges = true\n'
        'steps = ["dire exactement : Paul, {question}"]\n',
        encoding="utf-8",
    )
    [macro] = book.macros()
    assert macro.params == ["question"]
    assert "« demande à Paul {question} » (paramètres : question)" in macro_rule(book)
    assert "toute une phrase" in macro_rule(book)
    assert book.get("Demande à Paul") == macro
    llm = ScriptedLlm(
        reply(
            "",
            ToolCall(
                "m", "run_macro", {"name": "demande à Paul", "values": {"question": "quelle heure est-il ?"}}
            ),
        ),
        reply("", ToolCall("1", "step_done", {"step": 1})),
        reply("Paul, quelle heure est-il ?"),
    )
    confirm, asked = asking("yes")
    [result] = run_requests(
        llm, ["demande à Paul quelle heure est-il ?"], book, policy=CONFIRMING, confirm=confirm
    )
    run = asked[0]
    assert run == (
        "plan_steps",
        {
            "steps": ["dire exactement : Paul, quelle heure est-il ?"],
            "macro": "demande à Paul quelle heure est-il ?",
            "values": {},
        },
    )
    assert confirm_sentence(get_rules("fr"), Action(*run), "") == (
        "Je lance la macro « demande à Paul quelle heure est-il ? » ?"
    )
    assert result.plan[0]["status"] == "fait"


def test_a_name_parameter_must_be_in_the_steps():
    assert check("demande à Paul {question}", ["dire bonjour"], ["question"]).startswith(
        "Paramètres jamais employés"
    )
    assert (
        check("demande {q}", ["dire {q}"], []) == "Paramètres entre accolades non déclarés dans params : q."
    )
    assert check("{q}", ["dire {q}"], ["q"]).startswith("Nom de la macro manquant")


def test_a_search_whose_result_is_used_is_not_remembered():
    found = (
        "2 résultat(s) trouvé(s) dans les dossiers usuels :\n"
        "~/Documents/Essais/Fiche de sortie.odt  (12 Ko, modifié le 2026-12-11 à 10:00)\n"
        "~/Documents/Essais/Sortie 5/  (dossier, modifié le 2026-12-11 à 10:00)"
    )
    useful = "1 résultat(s) trouvé(s) :\n~/Images/chat.png  (1 Ko, modifié le 2026-12-11 à 10:00)"
    actions = [
        Action("search_files", {"name": "fiche de sortie"}, result=found, ok=True),
        Action("search_files", {"name": "chat"}, result=useful, ok=True),
        Action("search_files", {"name": "rien"}, result="Aucun fichier ni dossier trouvé.", ok=True),
        Action(
            "copy_path",
            {
                "source": "~/Documents/Essais/Fiche de sortie.odt",
                "destination": "~/Documents/Essais/Sortie 6",
            },
            ok=True,
        ),
        Action("open_path", {"path": "~/Documents/Essais/Sortie 5/notes.odt"}, ok=True),
    ]
    assert done_steps(actions) == [
        "chercher les fichiers « chat »",
        "chercher les fichiers « rien »",
        "copier « ~/Documents/Essais/Fiche de sortie.odt » vers « ~/Documents/Essais/Sortie 6 »",
        "ouvrir « ~/Documents/Essais/Sortie 5/notes.odt »",
    ]


def test_what_is_deleted_is_said_with_its_extension():
    rules = get_rules("fr")
    plan = Action(
        "plan_steps",
        {
            "steps": [
                "copier « ~/Documents/a/Fiche.odt » vers « ~/Documents/b »",
                "mettre à la corbeille « ~/Documents/a/vieux rapport.odt »",
            ],
            "changes": True,
        },
    )
    assert confirm_sentence(rules, plan, "") == (
        "Je vais copier « Fiche » vers « b », puis mettre à la corbeille « vieux rapport.odt ». "
        "Je peux y aller ?"
    )
    trash = Action("trash_path", {"path": "~/Documents/a/vieux rapport.odt"})
    assert "« vieux rapport.odt »" in confirm_sentence(rules, trash, action_request(trash))
    assert "~/Documents" not in confirm_sentence(rules, trash, action_request(trash))
