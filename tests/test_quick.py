"""Quick paths (agent/quick.py): frequent requests done without the model."""

import asyncio
import dataclasses
import json
import os
from datetime import datetime
from pathlib import Path

import pytest
from test_agent import TEST_SERVER, ScriptedLlm, reply

from aivoicecontrol.agent.agent import CONFIRMED, REFUSED, Action, Agent
from aivoicecontrol.agent.conversation import Conversation
from aivoicecontrol.agent.journal import ActionJournal, action_request, read_journal
from aivoicecontrol.agent.llm import ToolCall
from aivoicecontrol.agent.macros import Macro, MacroBook
from aivoicecontrol.agent.permissions import Policy
from aivoicecontrol.agent.quick import QUICK_MODEL, QuickPaths, compile_pattern, core, first_line, last_folder
from aivoicecontrol.agent.quick_book import QuickBook, QuickCommand, check_calls, frozen_calls
from aivoicecontrol.agent.ticket import RequestWithdrawn
from aivoicecontrol.agent.tools import ToolHub
from aivoicecontrol.config import PermissionsConfig
from aivoicecontrol.desktop.applications import App
from aivoicecontrol.desktop.wayland import ACTIVATED, Window
from aivoicecontrol.dictation.service import confirm_sentence
from aivoicecontrol.help import HelpCatalog
from aivoicecontrol.i18n import QuickPhrase, get_rules

RULES = get_rules("fr")
NOW = datetime(2026, 12, 12, 22, 5)


def app(name, app_id, generic=""):
    return App(f"{app_id}.desktop", Path(f"/usr/share/applications/{app_id}.desktop"), name, generic)


APPS = [
    app("Firefox", "org.mozilla.firefox", "Navigateur web"),
    app("LibreOffice Writer", "libreoffice-writer", "Traitement de texte"),
    app("LibreOffice Calc", "libreoffice-calc", "Tableur"),
    app("LibreOffice Impress", "libreoffice-impress", "Présentation"),
    app("Calculatrice", "org.gnome.Calculator"),
]


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    for folder in ("Documents/cours", "Téléchargements", "workspace", ".cache"):
        (home / folder).mkdir(parents=True)
    (home / ".config").mkdir()
    (home / ".config/user-dirs.dirs").write_text(
        'XDG_DOCUMENTS_DIR="$HOME/Documents"\nXDG_DOWNLOAD_DIR="$HOME/Téléchargements"\n', encoding="utf-8"
    )
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    return home


def paths(home=None, windows=(), rules=RULES):
    return QuickPaths(
        rules,
        home=home or Path("/nowhere"),
        apps=lambda: APPS,
        windows=lambda: list(windows),
        now=lambda: NOW,
    )


@pytest.mark.parametrize(
    ("said", "kept"),
    [
        ("Est-ce que tu peux m'ouvrir le dossier Documents ?", "ouvrir le dossier documents"),
        ("Jason, ouvre-moi le gestionnaire de fichiers s'il te plaît.", "ouvre le gestionnaire de fichiers"),
        ("Peux-tu me lancer Firefox ?", "lancer firefox"),
        ("Ok, bon, verrouille l’écran.", "verrouille l'ecran"),
        ("Quelle heure est-il ?", "quelle heure est il"),
        ("Oui.", "oui"),  # a lead-in alone stays: it is the request
    ],
)
def test_what_does_not_change_the_meaning_is_left_out(said, kept):
    assert core(said, RULES) == kept


def test_patterns_have_alternatives_optional_words_and_one_hole():
    pattern = compile_pattern("ouvre|lance [le|mon] dossier {dossier}")
    assert pattern.fullmatch("lance mon dossier cours ")["dossier"] == "cours"
    assert pattern.fullmatch("ouvre dossier a b ")["dossier"] == "a b"
    assert pattern.fullmatch("ouvre le ") is None
    assert compile_pattern("coupe (le son|le volume)").fullmatch("coupe le volume ")
    assert compile_pattern("verrouille [l'écran|mon écran]").fullmatch("verrouille mon ecran ")


@pytest.mark.parametrize(
    ("said", "calls"),
    [
        ("Verrouille l'écran.", [("lock_screen", {})]),
        ("Est-ce que tu peux verrouiller mon écran ?", [("lock_screen", {})]),
        ("Coupe le son.", [("volume", {"action": "mute"})]),
        ("Remets le son", [("volume", {"action": "unmute"})]),
        ("Monte le volume, s'il te plaît", [("volume", {"action": "up"})]),
        ("Baisse le son", [("volume", {"action": "down"})]),
        ("Mets l'ordinateur en veille.", [("power_action", {"action": "suspend"})]),
        ("Met le PC en veille", [("power_action", {"action": "suspend"})]),
    ],
)
def test_fixed_requests(said, calls):
    match = paths().match(said)
    assert match is not None and match.calls == calls


def test_the_time_and_the_date_are_answered_here():
    assert paths().match("Lucien, quelle heure est-il ?").answer == "Il est 22 h 05."
    on_the_hour = QuickPaths(RULES, now=lambda: datetime(2026, 12, 1, 9, 0))
    assert on_the_hour.match("Il est quelle heure ?").answer == "Il est 9 h."
    assert on_the_hour.match("Quel jour sommes-nous ?").answer == "Nous sommes le mardi 1er décembre 2026."
    assert paths().match("Quelle heure est-il à New York ?") is None


def test_a_folder_found_without_doubt(home):
    quick = paths(home)

    def opened(said, before=None):
        match = quick.match(said, before)
        return (match.calls[0][1]["path"], match.answer) if match else None

    assert opened("Ouvre le dossier document.") == ("~/Documents", "J'ouvre Documents.")
    assert opened("Est-ce que tu peux m'ouvrir le dossier Téléchargements ?")[0] == "~/Téléchargements"
    assert opened("Ouvre le dossier downloads")[0] == "~/Téléchargements"
    assert opened("Ouvre mes documents")[0] == "~/Documents"
    assert opened("Va dans le dossier workspace")[0] == "~/workspace"
    assert opened("Ouvre mon dossier personnel") == ("~", "J'ouvre le dossier personnel.")
    assert opened("Ouvre le dossier cours") is None  # not right in the home folder: the model searches
    assert opened("Ouvre le dossier cache") is None  # hidden
    assert opened("Ouvre le dossier Documents et le rapport") is None  # more is asked
    # the folder opened before holds one of that name: the model decides
    (home / "Documents/workspace").mkdir()
    assert opened("Ouvre le dossier workspace", home / "Documents") is None
    assert opened("Ouvre le dossier workspace", home)[0] == "~/workspace"


def test_an_unknown_folder_is_never_taken_for_an_application(home):
    assert paths(home).match("Ouvre le dossier Firefox") is None


def test_a_name_both_an_application_and_a_folder_goes_to_the_model(home):
    viewer = app("Document Viewer", "org.gnome.Papers", "Visionneuse de documents")
    quick = QuickPaths(RULES, home=home, apps=lambda: [*APPS, viewer])
    assert quick.match("Ouvre document.") is None  # ~/Documents or the viewer?
    assert quick.match("Lance Document Viewer").calls == [("launch_app", {"name": "document viewer"})]


def test_an_application_matching_well_and_alone():
    quick = paths()
    match = quick.match("Peux-tu me lancer Firefox ?")
    assert (match.calls, match.answer) == ([("launch_app", {"name": "firefox"})], "Je lance Firefox.")
    assert quick.match("Ouvre LibreOffice Writer").answer == "Je lance LibreOffice Writer."
    assert quick.match("Ouvre l'application calculatrice").calls == [("launch_app", {"name": "calculatrice"})]
    assert quick.match("Ouvre LibreOffice") is None  # Writer, Calc or Impress: the model asks
    assert quick.match("Ouvre le document compte rendu") is None
    assert quick.match("Ouvre Firefox sur la météo") is None
    assert quick.match("Lance Writer et écris un titre") is None
    assert quick.match("Ouvre le TP 3") is None


def window(title, app_id, active=False):
    return Window(f"w-{title}", title, app_id, {ACTIVATED} if active else set())


def test_closing_the_only_window_of_an_application():
    firefox = window("Météo - Mozilla Firefox", "org.mozilla.firefox", active=True)
    calc = window("Sans nom 1 - LibreOffice Calc", "libreoffice-calc")
    match = paths(windows=[firefox, calc]).match("Ferme Firefox.")
    assert match.calls == [("press_keys", {"keys": "alt+F4", "window": "firefox"})]
    assert match.answer == "Je ferme Firefox."
    assert (
        paths(windows=[firefox, calc]).match("Quitte LibreOffice Calc").calls[0][1]["window"]
        == "libreoffice-calc"
    )
    # two windows: which one? the model asks
    other = window("Wikipédia - Mozilla Firefox", "org.mozilla.firefox")
    assert paths(windows=[firefox, other]).match("Ferme Firefox") is None
    assert paths(windows=[calc]).match("Ferme Firefox") is None
    assert paths(windows=[firefox]).match("Ferme Firefox dans 10 minutes") is None
    assert paths(windows=[firefox]).match("Ferme cet onglet") is None


def test_the_folder_opened_last_comes_from_the_recent_exchanges(home):
    actions = [
        'open_path {"path": "~/workspace"} → Ouvert',
        'launch_app {"name": "firefox"} → Lancé',
        'open_path {"path": "~/Documents"} → Ouvert',
        'open_path {"path": "~/Documents/absent.odt"} → erreur',
    ]
    assert last_folder(actions, home) == home / "Documents"
    assert last_folder([], home) is None


def test_first_line_leaves_remarks_out():
    assert first_line("\nRemarque : x\nÉcran verrouillé.\nautre") == "Écran verrouillé."


def test_the_cheat_sheet_shows_them():
    sections = dict(HelpCatalog(RULES, "Jason").sections())
    assert "« Quelle heure est-il ? »" in [phrase for phrase, _, _ in sections["Commandes rapides"]]
    assert "Commandes rapides" not in dict(HelpCatalog(RULES, "Jason", quick=False).sections())


def test_every_example_is_recognized(home):
    """The cheat sheet says what is really done without the model."""
    windows = [window("Fichiers", "com.system76.CosmicFiles")]
    apps = [*APPS, app("Fichiers COSMIC", "com.system76.CosmicFiles", "Gestionnaire de fichiers")]
    quick = QuickPaths(
        RULES,
        home=home,
        apps=lambda: apps,
        windows=lambda: windows,
        choices=lambda: {
            "browser": "org.mozilla.firefox.desktop",
            "file_manager": "com.system76.CosmicFiles.desktop",
        },
    )
    for phrase in RULES.quick_phrases:
        for example in phrase.example.split(", "):
            assert quick.match(example) is not None, example


# --- in the agent ----------------------------------------------------------------------------

ADD = QuickPhrase(("additionne",), "tool", "add", {"a": 1, "b": 2})
WIPE = QuickPhrase(("efface tout",), "tool", "wipe", {"target": "tout"}, "J'efface tout.")
FAIL = QuickPhrase(("echoue",), "tool", "refuse", {"reason": "pas là"})
TIME = QuickPhrase(("quelle heure est il",), "time")
TEST_RULES = dataclasses.replace(RULES, quick_phrases=(ADD, WIPE, FAIL, TIME))


def run_quick(requests, llm=None, tmp_path=None, **options):
    async def main():
        async with ToolHub([TEST_SERVER]) as hub:
            agent = Agent(
                llm or ScriptedLlm(),
                hub,
                quick=QuickPaths(TEST_RULES, now=lambda: NOW),
                conversation=Conversation(),
                journal=ActionJournal(tmp_path / "journal.jsonl") if tmp_path else None,
                **options,
            )
            return [await agent.run(r, prompt="système") for r in requests], agent

    return asyncio.run(main())


def test_done_without_the_model_and_kept_like_any_request(tmp_path):
    llm = ScriptedLlm(reply("vu"))
    (added, timed, after), _ = run_quick(
        ["Additionne.", "Quelle heure est-il ?", "et alors ?"], llm, tmp_path
    )
    assert (added.answer, added.models, added.turns) == ("3", [QUICK_MODEL], 0)
    assert [(a.tool, a.ok, a.model) for a in added.actions] == [("add", True, QUICK_MODEL)]
    assert (timed.answer, timed.actions) == ("Il est 22 h 05.", [])
    assert after.answer == "vu" and len(llm.received) == 1  # only the last one went to the model
    recent = llm.received[0][0][1]["content"]
    assert "Additionne." in recent and "add" in recent and "Il est 22 h 05." in recent
    journal = read_journal(tmp_path / "journal.jsonl")
    assert [r["models"] for r in journal] == [["m"], [QUICK_MODEL], [QUICK_MODEL]]


def test_the_same_permissions_and_confirmations():
    asked = []

    async def confirm(action, tool):
        asked.append(action.tool)
        return "no"

    confirmed = Policy(PermissionsConfig(risky="confirm"))
    (refused,), _ = run_quick(["efface tout"], policy=confirmed, confirm=confirm)
    assert asked == ["wipe"] and refused.actions[0].decision == REFUSED
    assert refused.answer == "D'accord, je ne le fais pas."

    async def yes(action, tool):
        return "yes"

    (done,), _ = run_quick(["efface tout"], policy=confirmed, confirm=yes)
    assert (done.answer, done.actions[0].decision) == ("J'efface tout.", CONFIRMED)

    (denied,), _ = run_quick(["efface tout"])  # risky: denied by default
    assert denied.answer.startswith("Je n'ai pas le droit de ") and not denied.actions[0].ok


def test_the_first_model_s_permissions_apply():
    llm = ScriptedLlm()
    llm.models = ["libre"]
    policy = Policy(PermissionsConfig(models={"libre": {"risky": "allow"}}))
    (done,), _ = run_quick(["efface tout"], llm, policy=policy)
    assert done.answer == "J'efface tout."


def test_a_failed_first_call_leaves_the_request_to_the_model():
    llm = ScriptedLlm(reply("Je m'en occupe."))
    (result,), _ = run_quick(["échoue"], llm)
    assert result.answer == "Je m'en occupe." and result.models == [QUICK_MODEL, "m"]
    assert [(a.tool, a.ok) for a in result.actions] == [("refuse", False)]  # kept in the journal


def test_a_request_taken_back_does_nothing():
    async def main():
        async with ToolHub([TEST_SERVER]) as hub:
            agent = Agent(ScriptedLlm(), hub, quick=QuickPaths(TEST_RULES))
            with pytest.raises(RequestWithdrawn):
                await agent.run("additionne", prompt="système", commit=lambda: False)

    asyncio.run(main())


# --- the user's quick commands (agent/quick_book.py) -------------------------------------------


def test_the_book_keeps_them_in_a_file(tmp_path):
    path = tmp_path / "quick.toml"
    book = QuickBook(path)
    project = QuickCommand(
        "mon projet", [("open_project", {"project": "AIVoiceControl", "editor": "vscodium"})]
    )
    assert book.put(project) is False and book.get("Mon projet.") == project
    text = path.read_text(encoding="utf-8")
    assert "[[commande]]" in text and 'tool = "open_project"' in text and "# Commandes rapides" in text
    assert QuickBook(path).commands() == [project]
    assert book.put(QuickCommand("projet", project.calls), replacing="mon projet") is True  # renamed in place
    assert [c.name for c in book.commands()] == ["projet"]
    path.write_text(text + '\n[[commande]]\nname = "x"\ncalls = [{ tool = "act" }]\n', encoding="utf-8")
    assert [c.name for c in book.commands()] == ["mon projet"]  # « act »: left out
    assert book.delete("MON PROJET").name == "mon projet" and book.commands() == []


def test_only_frozen_calls_are_kept_from_a_request():
    actions = [
        Action("list_windows", {}, "- Fichiers « Documents »", ok=True),
        Action("press_keys", {"keys": "alt+F4", "window": "Fichiers", "extra": None}, "ok", ok=True),
        Action("launch_app", {"name": "x"}, "erreur", ok=False),
        Action("press_keys", {"keys": "alt+F4", "window": "Fichiers"}, "ok", ok=True),  # done again
        Action("disk_usage", {}, "120 Go libres", ok=True),  # last: its result is the answer
    ]
    calls = frozen_calls(actions, {"list_windows", "disk_usage"})
    assert calls == [("press_keys", {"keys": "alt+F4", "window": "Fichiers"}), ("disk_usage", {})]
    assert "macro" in check_calls([("act", {"number": 3})])
    assert check_calls([("nope", {})], {"add"}) == "Outil inconnu : nope."
    assert check_calls([]) and not check_calls([("add", {"a": 1})], {"add"})


def run_book(requests, llm, tmp_path, confirm=None):
    async def yes(action, tool):
        asked.append(action)
        return "yes"

    asked = []

    async def main():
        async with ToolHub([TEST_SERVER]) as hub:
            agent = Agent(
                llm,
                hub,
                quick=QuickPaths(TEST_RULES, book=QuickBook(tmp_path / "quick.toml")),
                macros=MacroBook(tmp_path / "macros.toml"),
                conversation=Conversation(),
                confirm=confirm or yes,
            )
            return [await agent.run(r, prompt="système") for r in requests], agent

    results, agent = asyncio.run(main())
    return results, agent, asked


def test_remembered_from_the_previous_request_then_done_without_the_model(tmp_path):
    llm = ScriptedLlm(
        reply("", ToolCall("1", "search_files", {"name": "x"}), ToolCall("2", "add", {"a": 2, "b": 5})),
        reply("7"),
        reply("", ToolCall("3", "save_quick_command", {"name": "« Mon calcul. »", "from_previous": True})),
        reply("C'est retenu."),
    )
    (_, saved, done), _, asked = run_book(
        ["cherche x et additionne", "retiens ça comme commande rapide", "Mon calcul, s'il te plaît"],
        llm,
        tmp_path,
    )
    question = asked[0]
    assert question.tool == "save_quick_command" and question.arguments["steps"] == ["add"]
    assert (
        confirm_sentence(RULES, question, "")
        == "J'enregistre la commande rapide « mon calcul » : add. D'accord ?"
    )
    assert action_request(question) == "enregistrer la commande rapide « mon calcul » : add"
    assert "Elle se fait en disant « mon calcul »" in saved.actions[0].result
    assert QuickBook(tmp_path / "quick.toml").commands() == [
        QuickCommand("mon calcul", [("add", {"a": 2, "b": 5})])
    ]
    assert (done.answer, done.models) == ("7", [QUICK_MODEL]) and not llm.replies


def test_told_calls_are_checked_then_saved(tmp_path):
    calls = [{"tool": "add", "arguments": {"a": 1, "b": 1}}]
    llm = ScriptedLlm(
        reply("", ToolCall("1", "save_quick_command", {"name": "oui", "calls": calls})),
        reply("", ToolCall("2", "save_quick_command", {"name": "deux", "calls": [{"tool": "act"}]})),
        reply("", ToolCall("3", "save_quick_command", {"name": "deux", "calls": json.dumps(calls)})),
        reply("fait"),
    )
    (result,), _, asked = run_book(["quand je dis deux, additionne 1 et 1"], llm, tmp_path)
    reasons = [a.result for a in result.actions]
    assert "réservé" in reasons[0] and "macro" in reasons[1] and "enregistrée" in reasons[2]
    assert len(asked) == 1 and QuickBook(tmp_path / "quick.toml").get("deux").calls == [
        ("add", {"a": 1, "b": 1})
    ]


def test_nothing_to_remember_and_names_taken(tmp_path):
    MacroBook(tmp_path / "macros.toml").put(Macro("prépare", ["x"], [], True))
    llm = ScriptedLlm(
        reply("", ToolCall("1", "save_quick_command", {"name": "vide", "from_previous": True})),
        reply("", ToolCall("2", "save_quick_command", {"name": "Prépare", "calls": [{"tool": "add"}]})),
        reply("non"),
    )
    (result,), _, asked = run_book(["retiens ça"], llm, tmp_path)
    assert "rien à retenir" in result.actions[0].result and "déjà une macro" in result.actions[1].result
    assert asked == []


def test_refused_by_the_user_nothing_is_saved(tmp_path):
    async def no(action, tool):
        return "no"

    calls = [{"tool": "add", "arguments": {"a": 1, "b": 1}}]
    llm = ScriptedLlm(
        reply("", ToolCall("1", "save_quick_command", {"name": "deux", "calls": calls})), reply("ok")
    )
    (result,), _, _ = run_book(["quand je dis deux…"], llm, tmp_path, confirm=no)
    assert not result.actions[0].ok and QuickBook(tmp_path / "quick.toml").commands() == []


def test_listed_and_deleted_with_the_macros(tmp_path):
    QuickBook(tmp_path / "quick.toml").put(QuickCommand("deux", [("add", {"a": 1, "b": 1})]))
    llm = ScriptedLlm(
        reply("", ToolCall("1", "list_macros", {})),
        reply("", ToolCall("2", "delete_macro", {"name": "Deux"})),
        reply("supprimée"),
    )
    (result,), agent, asked = run_book(["liste puis supprime deux"], llm, tmp_path)
    assert "Commandes rapides :\n« deux » : 1. add" in result.actions[0].result
    assert asked[0].arguments == {"name": "deux", "quick": True}
    assert confirm_sentence(RULES, asked[0], "") == "Je supprime la commande rapide « deux ». D'accord ?"
    assert result.actions[1].result == "Commande rapide « deux » supprimée."
    assert QuickBook(tmp_path / "quick.toml").commands() == []
    assert "save_quick_command" in [t["function"]["name"] for t in agent.offered_tools("m")]


def test_a_command_of_the_user_is_never_left_to_the_model(tmp_path):
    book = QuickBook(tmp_path / "quick.toml")
    book.put(QuickCommand("casse", [("refuse", {"reason": "plus là"})]))
    book.put(QuickCommand("additionne", [("add", {"a": 5, "b": 5})]))  # before the rules' own phrase
    (broken, added), _, _ = run_book(["casse", "additionne"], ScriptedLlm(), tmp_path)
    assert broken.answer == "Ça n'a pas marché : plus là" and broken.models == [QUICK_MODEL]
    assert added.answer == "10"


def test_the_window_renames_and_deletes_them(tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    widgets = pytest.importorskip("PySide6.QtWidgets")
    from aivoicecontrol.ui.macros import MacrosWindow

    app = widgets.QApplication.instance() or widgets.QApplication([])
    assert app is not None
    MacroBook(tmp_path / "macros.toml").put(Macro("prépare", ["x"], [], True))
    book = QuickBook(tmp_path / "quick.toml")
    book.put(QuickCommand("deux", [("add", {"a": 1, "b": 1})]))
    book.put(QuickCommand("veille", [("power_action", {"action": "suspend"})]))
    win = MacrosWindow(tmp_path / "macros.toml")
    panel = win.quick
    assert win.tabs.tabText(1) == "Commandes rapides"
    assert [panel.list.item(i).text() for i in range(panel.list.count())] == ["deux", "veille"]
    panel.list.setCurrentRow(1)
    assert panel.steps.text() == "1. mettre l'ordinateur en veille"
    panel.name_edit.setText("prépare")
    assert "Une macro" in panel.message.text() and not panel.save_button.isEnabled()
    panel.name_edit.setText("Deux")
    assert "Une autre commande rapide" in panel.message.text()
    panel.name_edit.setText("dodo")
    panel.save()
    assert [c.name for c in book.commands()] == ["deux", "dodo"]
    win.ask_delete = lambda name, quick=False: quick and name == "dodo"
    panel.delete_current()
    assert [c.name for c in book.commands()] == ["deux"]
    win.close()


@pytest.mark.parametrize(
    "said",
    [
        "Ouvre plan.sbl avec l'éditeur de texte.",
        "Ouvre le dossier Documents avec Visual Studio Code",
        "Ouvre Documents dans Firefox",
    ],
)
def test_an_application_named_for_a_file_or_folder_is_left_to_the_model(home, said):
    """« avec … », « dans … »: open_path with its application (PLAN 3.30), not the usual one."""
    assert paths(home).match(said) is None
