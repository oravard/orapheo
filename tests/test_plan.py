"""The plan of a request in several steps (agent/plan.py) in the agent loop."""

from test_agent import ScriptedLlm, reply, run_agent

from aivoicecontrol.agent.agent import PLANNED
from aivoicecontrol.agent.journal import action_request
from aivoicecontrol.agent.llm import ToolCall
from aivoicecontrol.agent.permissions import Policy
from aivoicecontrol.agent.plan import Plan, mark_step, new_plan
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
    assert mark_step(plan, {"step": 2}) == "Étape 2/3 notée faite. Suite : étape 1 : ouvrir le document."
    assert plan.listing() == "1. ouvrir le document ; 2. corriger les fautes (fait) ; 3. l'envoyer à Gérard"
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
        "Mettre à la corbeille « ~/a » demande une autorisation. Je peux continuer ?"
    )
