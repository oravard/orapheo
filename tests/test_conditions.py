"""Macros whose steps depend on a condition (agent/conditions.py, agent/plan.py)."""

import pytest
from test_agent import ScriptedLlm, reply
from test_macros import FREE, run_requests
from test_plan import CONFIRMING

from orapheo.agent import conditions as cond
from orapheo.agent.journal import action_request
from orapheo.agent.llm import ToolCall
from orapheo.agent.macros import Macro, MacroBook, check
from orapheo.agent.plan import Plan, mark_step

BUGS = [
    "ouvrir la page des bugs",
    "SI la page affiche un nouveau bug",
    "envoyer un mail à Paul",
    "ajouter une tâche",
    "SINON",
    "me dire qu'il n'y a rien",
    "FIN SI",
    "fermer l'onglet",
]


def test_the_lines_of_a_condition():
    assert cond.kind("  SI   la page affiche X :") == (cond.IF, "la page affiche X")
    assert cond.kind("Fin si")[0] == cond.END and cond.kind("ELSE")[0] == cond.ELSE
    # an ordinary step, as macros had them before: the model judges it alone
    assert cond.kind("si la page demande une connexion, cliquer sur « Je me connecte »")[0] == cond.STEP
    assert cond.kind("Sinon, ouvrir Pronote")[0] == cond.STEP
    assert cond.depths(BUGS) == [0, 0, 1, 1, 0, 1, 0, 0]
    steps = cond.parse(BUGS)
    assert [(s.text[:7], s.under, s.condition) for s in steps[1:]] == [
        ("la page", (), True),
        ("envoyer", ((2, True),), False),
        ("ajouter", ((2, True),), False),
        ("me dire", ((2, False),), False),
        ("fermer ", (), False),
    ]


@pytest.mark.parametrize(
    ("lines", "why"),
    [
        (["SI", "a", "FIN SI"], "sans condition"),
        (["SI x", "a"], "sans « FIN SI »"),
        (["SI x", "FIN SI", "a"], "Aucune étape sous"),
        (["a", "SINON", "b"], "sans « SI »"),
        (["a", "FIN SI"], "sans « SI »"),
        (["SI x", "a", "SINON", "b", "SINON", "c", "FIN SI"], "Deux"),
        (["SI x", "FIN SI"], "Aucune étape (steps)"),
        (BUGS, ""),
        (["SI x", "SI y", "a", "FIN SI", "FIN SI"], ""),
    ],
)
def test_what_cannot_be_followed(lines, why):
    found = check("macro", lines, [])
    assert why in found if why else found == ""


def test_said_and_listed():
    said = (
        "ouvrir la page des bugs ; si la page affiche un nouveau bug : envoyer un mail à Paul, puis ajouter "
        "une tâche ; sinon : me dire qu'il n'y a rien ; ensuite, dans tous les cas : fermer l'onglet"
    )
    assert Plan.of_lines(BUGS).spoken(2) == said  # never cut short
    assert action_request({"tool": "save_macro", "arguments": {"name": "bugs", "steps": BUGS}}).endswith(said)
    assert "2. SI la page affiche un nouveau bug ; 3. envoyer" in Macro("bugs", BUGS).describe()
    assert cond.written(["IF it rains", "END IF"]) == ["SI it rains", "FIN SI"]


def test_the_file_shows_the_steps_indented(tmp_path):
    book = MacroBook(tmp_path / "macros.toml")
    book.put(Macro("bugs", BUGS))
    assert '"    envoyer un mail à Paul",' in book.path.read_text(encoding="utf-8")
    assert MacroBook(book.path).get("bugs").steps == BUGS


def bugs_plan():
    return Plan.of_lines(BUGS, macro="bugs")


@pytest.mark.parametrize(
    ("answer", "left", "reached"),
    [("oui", [1, 3, 4, 6], "envoyer"), ("non", [1, 5, 6], "me dire"), ("inconnu", [1, 6], "")],
)
def test_the_answer_decides_which_steps_are_left(answer, left, reached):
    plan = bugs_plan()
    assert "envoyer un mail à Paul" not in plan.reached()  # not known yet
    said = mark_step(plan, {"step": 2, "condition": answer})
    assert plan.left == left
    under = [s for s in plan.reached() if s.startswith(("envoyer", "me dire"))]
    assert [s.startswith(reached) for s in under] == [True] * bool(reached)
    if answer == "non":
        assert "Étapes écartées, à ne pas faire : 3, 4" in said
        assert mark_step(plan, {"step": 3}).startswith("Rien noté")  # done all the same: not counted
        assert plan.status[2] == "sans objet"
    for n in left:
        said = mark_step(plan, {"step": n})
    assert plan.finished and ("pas pu vérifier" in said) == (answer == "inconnu")


def test_a_condition_is_answered_before_its_steps_and_once():
    plan = bugs_plan()
    assert "dépend de l'étape 2" in mark_step(plan, {"step": 3}) and not plan.status[2]
    assert "est une condition" in mark_step(plan, {"step": 2, "ok": True})
    assert "est une condition" in mark_step(plan, {"step": 2, "skipped": True})
    mark_step(plan, {"step": 1})
    assert "condition à vérifier" in plan.reminder() and "seulement si 2 = oui" in plan.reminder()
    mark_step(plan, {"step": 2, "ok": False, "note": "page illisible"})
    assert plan.answers == {2: "inconnu"}
    assert "a déjà sa réponse" in mark_step(plan, {"step": 2, "condition": "oui"})


def test_a_condition_inside_another():
    plan = Plan.of_lines(["SI x", "a", "SI y", "b", "FIN SI", "SINON", "c", "FIN SI", "d"])
    assert plan.steps == ["x", "a", "y", "b", "c", "d"]
    mark_step(plan, {"step": 1, "condition": "non"})
    assert plan.left == [5, 6] and not plan.answers.get(3)


def call(i, tool, **arguments):
    return ToolCall(str(i), tool, arguments)


def test_a_macro_with_a_condition_runs(tmp_path):
    book = MacroBook(tmp_path / "macros.toml")
    book.put(Macro("bugs", ["effacer a", "SI un bug", "effacer b", "SINON", "effacer c", "FIN SI"], [], True))
    llm = ScriptedLlm(
        reply("", call(1, "run_macro", name="bugs")),
        reply("", call(2, "wipe", target="a"), call(3, "step_done", step=1)),
        # planning again would lose the condition
        reply("", call(4, "plan_steps", steps=["effacer c"], changes=True)),
        reply("", call(5, "step_done", step=2, condition="non")),
        reply("", call(6, "wipe", target="c"), call(7, "step_done", step=4)),
        reply("C'est fait."),
    )
    (result,) = run_requests(llm, ["bugs"], book, policy=FREE)
    assert result.answer == "C'est fait." and not result.error
    assert "déjà noté" in next(a.result for a in result.actions if a.tool == "plan_steps")
    assert [s["status"] for s in result.plan] == ["fait", "fait", "sans objet", "fait"]
    assert result.plan[1]["note"] == "non"


def test_a_condition_said_by_the_user_is_saved(tmp_path):
    book = MacroBook(tmp_path / "macros.toml")
    asked = []

    async def confirm(action, tool):
        asked.append(action_request(action))
        return "yes"

    steps = ["ouvrir la page", "IF la page affiche X", "effacer a", "END IF", "effacer b"]
    llm = ScriptedLlm(
        reply("", call(1, "save_macro", name="bugs", steps=steps, changes=True)), reply("Enregistrée.")
    )
    (result,) = run_requests(llm, ["quand je dis bugs…"], book, policy=CONFIRMING, confirm=confirm)
    assert result.actions[0].ok and "(4 étapes)" in result.actions[0].result
    assert "si la page affiche X : effacer a ; ensuite, dans tous les cas : effacer b" in asked[0]
    assert book.get("bugs").steps[1] == "SI la page affiche X"
