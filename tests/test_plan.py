"""The plan of a request in several steps (agent/plan.py) in the agent loop."""

from pathlib import Path

from test_agent import ScriptedLlm, reply, run_agent

from aivoicecontrol.agent.agent import PLANNED
from aivoicecontrol.agent.journal import action_request
from aivoicecontrol.agent.llm import ToolCall
from aivoicecontrol.agent.permissions import Policy
from aivoicecontrol.agent.plan import MadeHere, Plan, mark_step, new_plan
from aivoicecontrol.config import PermissionsConfig
from aivoicecontrol.dictation.service import confirm_sentence
from aivoicecontrol.i18n import get_rules

CONFIRMING = Policy(PermissionsConfig(models={"m": {"risky": "confirm"}}))
STEPS = ["effacer a", "effacer b"]


def asking(*answers):
    asked = []

    async def confirm(action, tool):
        asked.append((action.tool, dict(action.arguments)))
        return answers[len(asked) - 1]

    return confirm, asked


def planned(changes=True, *, steps=STEPS):
    return ToolCall("p", "plan_steps", {"steps": steps, "changes": changes})


def test_one_confirmation_for_the_whole_plan():
    llm = ScriptedLlm(
        reply("", planned()),
        reply("", ToolCall("1", "wipe", {"target": "a"}), ToolCall("2", "step_done", {"step": 1})),
        reply(
            "",
            ToolCall("3", "wipe", {"target": "b"}),
            ToolCall("4", "step_done", {"step": 2, "note": "b parti"}),
        ),
        reply("a et b sont effacés."),
    )
    confirm, asked = asking("yes")
    _, result, _ = run_agent(llm, policy=CONFIRMING, confirm=confirm)
    assert asked == [("plan_steps", {"steps": STEPS, "changes": True})]  # asked once, at the start
    assert [(a.tool, a.decision, a.ok) for a in result.actions] == [
        ("plan_steps", "confirmed", True),
        ("wipe", PLANNED, True),
        ("step_done", "auto", True),
        ("wipe", PLANNED, True),
        ("step_done", "auto", True),
    ]
    assert result.answer == "a et b sont effacés."
    assert result.plan == [
        {"step": "effacer a", "status": "fait", "note": ""},
        {"step": "effacer b", "status": "fait", "note": "b parti"},
    ]
    after_first = llm.received[2][0][-2]  # the plan is repeated after each result
    assert after_first["content"].startswith("a effacé\n\n[Plan : étape 1/2 : effacer a.")
    assert llm.received[3][0][-1]["content"].startswith(
        "Étape 2/2 notée faite. Toutes les étapes sont terminées"
    )


def test_a_refused_plan_does_nothing():
    llm = ScriptedLlm(
        reply("", planned()), reply("", ToolCall("1", "wipe", {"target": "a"})), reply("Bien, rien fait.")
    )
    confirm, asked = asking("no")
    _, result, _ = run_agent(llm, policy=CONFIRMING, confirm=confirm)
    assert len(asked) == 1
    assert [(a.tool, a.decision, a.ok) for a in result.actions] == [
        ("plan_steps", "refused", False),
        ("wipe", "refused", False),
    ]
    assert "Plan refusé" in result.actions[0].result


def test_after_a_failed_step_each_change_is_asked_again():
    """The plan approved is no longer the one followed (a file missing): a substitute the model
    would take instead is not covered by the yes given to the plan."""
    llm = ScriptedLlm(
        reply("", planned()),
        reply("", ToolCall("1", "step_done", {"step": 1, "ok": False, "note": "a introuvable"})),
        reply("", ToolCall("2", "wipe", {"target": "b"})),
        reply("", ToolCall("3", "step_done", {"step": 2})),
        reply("a introuvable ; b effacé."),
    )
    confirm, asked = asking("yes", "yes")
    _, result, _ = run_agent(llm, policy=CONFIRMING, confirm=confirm)
    assert asked == [("plan_steps", {"steps": STEPS, "changes": True}), ("wipe", {"target": "b"})]
    assert [(a.tool, a.decision) for a in result.actions] == [
        ("plan_steps", "confirmed"),
        ("step_done", "auto"),
        ("wipe", "confirmed"),
        ("step_done", "auto"),
    ]
    said = result.actions[1].result
    assert said.startswith("Étape 1/2 notée impossible. Les étapes qui en dépendent")
    assert "sans le demander à l'utilisateur" in said and said.endswith("Suite : étape 2 : effacer b.")


def test_in_an_approved_plan_only_what_the_request_made_goes_to_the_trash_unasked(tmp_path, monkeypatch):
    """A wrong copy redone (seen live): put back in the trash without a question; an existing
    file is asked even in an approved plan (the user's rule)."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # Path.home() on Windows
    llm = ScriptedLlm(
        reply("", planned()),
        reply("", ToolCall("1", "make", {"path": "~/Classement 2024"})),
        reply("", ToolCall("2", "trash_path", {"path": "~/Classement 2024"})),
        reply("", ToolCall("3", "trash_path", {"path": "~/rapport.odt"})),
        reply("", ToolCall("4", "step_done", {"step": 1}), ToolCall("5", "step_done", {"step": 2})),
        reply("Fait."),
    )
    confirm, asked = asking("yes", "no")
    _, result, _ = run_agent(llm, policy=CONFIRMING, confirm=confirm)
    assert asked[1] == ("trash_path", {"path": "~/rapport.odt"})
    assert [(a.tool, a.decision) for a in result.actions[1:4]] == [
        ("make", PLANNED),
        ("trash_path", PLANNED),
        ("trash_path", "refused"),
    ]


def test_made_here():
    made = MadeHere(lambda p: Path(p.replace("~", "/h")))
    made.note("Dossier créé : ~/D/Sorties")
    made.note("Copié : ~/D/a.odt → ~/D/Sorties/a.odt")
    made.note("Copie corrigée enregistrée : ~/D/a (corrigé).odt (3 correction(s) ; mise en forme gardée)")
    made.note("PDF créé : ~/D/a (corrigé).pdf")
    made.note("Le dossier existe déjà : ~/D/Vieux")
    assert "~/D/Sorties" in made and "~/D/Sorties/a.odt" in made
    assert "~/D/a (corrigé).odt" in made and "~/D/a (corrigé).pdf" in made
    assert "~/D/Vieux" not in made and "~/D/a.odt" not in made
    made.note("Déplacé : ~/D/b.odt → ~/D/Sorties/b.odt")  # the user's file now inside: not ours
    assert "~/D/Sorties" not in made and "~/D/Sorties/a.odt" in made


def test_a_new_plan_after_a_failed_step_is_asked_again():
    llm = ScriptedLlm(
        reply("", planned()),
        reply("", ToolCall("1", "step_done", {"step": 1, "ok": False, "note": "a introuvable"})),
        reply("", planned(steps=["effacer c"])),
        reply("Rien fait."),
    )
    confirm, asked = asking("yes", "no")
    _, result, _ = run_agent(llm, policy=CONFIRMING, confirm=confirm)
    assert len(asked) == 2 and result.actions[2].decision == "refused"


def test_an_answer_with_steps_left_is_sent_back_once():
    llm = ScriptedLlm(
        reply("", planned(changes=False, steps=["calculer", "vérifier"])),
        reply("", ToolCall("1", "add", {"a": 1, "b": 1}), ToolCall("2", "step_done", {"step": 1})),
        reply("C'est fait."),  # step 2 forgotten
        reply("", ToolCall("3", "step_done", {"step": 2, "ok": False, "note": "rien à vérifier"})),
        reply("2, mais je n'ai rien pu vérifier."),
    )
    _, result, _ = run_agent(llm)
    reminder = llm.received[3][0]
    assert reminder[-2] == {"role": "assistant", "content": "C'est fait."}
    assert reminder[-1]["content"].startswith("Étapes du plan pas encore faites : 2. vérifier.")
    assert result.answer == "2, mais je n'ai rien pu vérifier."
    assert result.plan[1]["status"] == "échec"


def test_an_answer_is_sent_back_only_once():
    llm = ScriptedLlm(reply("", planned(changes=False)), reply("Fini."), reply("Vraiment fini."))
    _, result, _ = run_agent(llm)
    assert result.answer == "Vraiment fini." and len(llm.received) == 3


def test_a_plan_said_without_changes_is_asked_at_its_first_risky_action():
    llm = ScriptedLlm(
        reply("", planned(changes=False)),
        reply("", ToolCall("1", "wipe", {"target": "a"}), ToolCall("2", "wipe", {"target": "b"})),
        reply("", ToolCall("3", "step_done", {"step": 1}), ToolCall("4", "step_done", {"step": 2})),
        reply("Effacés."),
    )
    confirm, asked = asking("yes")
    _, result, _ = run_agent(llm, policy=CONFIRMING, confirm=confirm)
    assert asked == [("plan_steps", {"steps": STEPS, "need": "wipe"})]  # what the action is, as asked alone
    assert [a.decision for a in result.actions[1:3]] == ["confirmed", PLANNED]


def test_no_question_when_the_model_may_act_freely():
    llm = ScriptedLlm(reply("", planned()), reply("Rien à faire finalement."))
    confirm, asked = asking()
    policy = Policy(PermissionsConfig(models={"m": {"risky": "allow"}}))
    _, result, _ = run_agent(llm, policy=policy, confirm=confirm)
    assert asked == [] and result.actions[0].decision == "auto"


def test_a_plan_gives_more_exchanges():
    adds = [reply("", ToolCall(str(i), "add", {"a": i, "b": 0})) for i in range(4)]
    llm = ScriptedLlm(
        reply("", planned(changes=False, steps=["a"])),
        *adds,
        reply("", ToolCall("s", "step_done", {"step": 1})),
        reply("Fini."),
    )
    _, result, _ = run_agent(llm, max_turns=3, plan_max_turns=10)
    assert result.answer == "Fini." and result.turns == 7


def test_plan_helpers():
    assert new_plan({"steps": []}) == "Plan vide : donner les étapes (steps)."
    assert "Trop d'étapes" in new_plan({"steps": [str(i) for i in range(20)]})
    plan = new_plan(
        {"steps": ["ouvrir le document", "corriger les fautes", "l'envoyer à Gérard"], "changes": True}
    )
    assert mark_step(plan, {"step": 9}) == "Pas d'étape n° 9 : le plan en a 3."
    assert mark_step(None, {"step": 1}).startswith("Aucun plan")
    assert mark_step(plan, {"step": 2}) == (
        "Étape 2/3 notée faite. L'étape 1 n'est pas encore notée : la noter avant les suivantes. "
        "Suite : étape 1 : ouvrir le document."
    )  # out of order: said
    assert plan.listing() == "1. ouvrir le document ; 2. corriger les fautes (fait) ; 3. l'envoyer à Gérard"
    # a step a condition leaves out (« si je suis connecté… sinon… »): neither done nor failed
    assert mark_step(plan, {"step": 1}).startswith("Étape 1/3 notée faite. Suite : étape 3")
    said = mark_step(plan, {"step": 3, "skipped": True, "ok": False, "note": "déjà connecté"})
    assert said.startswith("Étape 3/3 notée sans objet. Toutes les étapes sont terminées")
    assert plan.finished and not plan.failed and plan.listing().endswith("3. l'envoyer à Gérard (sans objet)")
    # noted impossible when only useless (seen live): told it can be noted again
    assert "la renoter avec skipped=true" in mark_step(plan, {"step": 3, "ok": False})
    mark_step(plan, {"step": 3, "skipped": True})
    assert not plan.failed
    assert plan.spoken() == "ouvrir le document, corriger les fautes, puis l'envoyer à Gérard"
    assert Plan(["un"]).spoken() == "un"


def test_the_plan_question():
    from aivoicecontrol.agent.agent import Action

    rules = get_rules("fr")
    plan = Action(
        "plan_steps", {"steps": ["ouvrir le document", "créer le PDF", "l'envoyer à Gérard"], "changes": True}
    )
    assert (
        action_request(plan) == "suivre ce plan : ouvrir le document, créer le PDF, puis l'envoyer à Gérard"
    )
    assert confirm_sentence(rules, plan, action_request(plan)) == (
        "Je vais ouvrir le document, créer le PDF, puis l'envoyer à Gérard. Je peux y aller ?"
    )
    need = Action("plan_steps", {"steps": ["effacer a"], "need": "mettre à la corbeille « a »"})
    assert confirm_sentence(rules, need, action_request(need)) == (
        "Pour continuer, je dois mettre à la corbeille « a », pour : effacer a. Je fais tout le plan ?"
    )
    single = Action("trash_path", {"path": "~/a"})
    assert confirm_sentence(rules, single, action_request(single)) == (
        "Mettre à la corbeille « a » demande une autorisation. Je peux continuer ?"
    )


def test_question_asked_by_a_fallback_model_says_so():
    from aivoicecontrol.agent.agent import Action

    rules = get_rules("fr")
    action = Action("wipe", {"target": "a"}, model="m", fallback="main")
    assert confirm_sentence(rules, action, "effacer a") == (
        "Le modèle principal ne répond pas, c'est le modèle de secours qui demande. "
        "Effacer a demande une autorisation. Je peux continuer ?"
    )
