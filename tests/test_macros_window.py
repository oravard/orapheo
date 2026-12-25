"""The macros window (ui/macros.py): macros edited in a form, checked as they are typed."""

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from orapheo.agent.macros import Macro, MacroBook  # noqa: E402
from orapheo.ui.macros import NEW_LABEL, MacrosWindow, home_path  # noqa: E402

TP = Macro("prépare le TP", ["créer le dossier ~/TP {numéro}", "ouvrir ~/TP {numéro}"], ["numéro"], True)
PAUL = Macro("demande à Paul {question}", ["dire exactement : Paul, {question}"], ["question"], False)


@pytest.fixture(scope="module")
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def window(qapp, tmp_path):
    book = MacroBook(tmp_path / "macros.toml")
    book.put(TP)
    book.put(PAUL)
    win = MacrosWindow(tmp_path / "macros.toml")
    win.asked = []
    win.ask_unsaved = lambda name: win.asked.append(name) or win.answer
    win.answer = "cancel"
    yield win
    win.ask_unsaved = lambda name: "discard"
    win.close()


def names(win):
    return [win.list.item(i).text() for i in range(win.list.count())]


def test_the_macros_are_listed_and_shown(window):
    assert names(window) == ["prépare le TP", "demande à Paul {question}"]
    assert window.name_edit.text() == "prépare le TP"
    assert window.steps.steps() == TP.steps
    assert window.params_label.text() == "Paramètres : numéro"
    assert window.changes_box.isChecked()
    assert not window.save_button.isEnabled() and not window.dirty()
    window.list.setCurrentRow(1)
    assert window.name_edit.text() == "demande à Paul {question}" and not window.changes_box.isChecked()


def test_a_new_macro_takes_its_parameters_from_the_braces(window):
    window.new_macro()
    assert names(window)[-1] == NEW_LABEL and not window.dirty()
    assert window.changes_box.isChecked()  # by default: asked at its start
    window.name_edit.setText("dis à Jean {question}")
    window.steps.edits[0].setText("dire bonjour")
    assert "{question} dans les étapes" in window.message.text() and not window.save_button.isEnabled()
    window.steps.edits[0].setText("dire exactement : Jean, {question}")
    window.changes_box.setChecked(False)
    assert window.params_label.text() == "Paramètres : question"
    assert window.save_button.isEnabled()
    assert window.save()
    assert MacroBook(window.book.path).get("dis à Jean") == Macro(
        "dis à Jean {question}", ["dire exactement : Jean, {question}"], ["question"], False
    )
    assert names(window)[-1] == "dis à Jean {question}" and not window.dirty()


def test_the_form_is_checked_as_it_is_typed(window):
    window.name_edit.setText("Demande à Paul")
    assert window.message.text() == "⚠ Une autre macro s'appelle déjà « demande à Paul {question} »."
    window.name_edit.setText("")
    assert window.message.text().startswith("⚠ Nom de la macro manquant")
    window.name_edit.setText("prépare le TP")
    for edit in window.steps.edits:
        edit.setText("")
    assert window.message.text() == "⚠ Aucune étape (steps)."
    assert not window.save_button.isEnabled()
    window.revert()
    assert window.steps.steps() == TP.steps and not window.dirty()


def test_renamed_in_place(window):
    window.name_edit.setText("prépare la séance {numéro}")
    assert window.save()
    assert [m.name for m in MacroBook(window.book.path).macros()] == [
        "prépare la séance {numéro}",
        "demande à Paul {question}",
    ]


def test_steps_added_moved_and_removed(window):
    steps = window.steps
    steps.current = 0
    steps.add_after()
    steps.edits[1].setText("copier le modèle")
    assert steps.steps() == ["créer le dossier ~/TP {numéro}", "copier le modèle", "ouvrir ~/TP {numéro}"]
    assert [label.text() for label in steps.labels] == ["1.", "2.", "3."]
    steps.current = 1
    steps.move_current(-1)
    assert steps.steps()[:2] == ["copier le modèle", "créer le dossier ~/TP {numéro}"]
    assert steps.current == 0
    steps.remove_current()
    assert steps.steps() == TP.steps
    assert not window.dirty()
    for _ in range(20):
        steps.add_after()
    assert len(steps.edits) == 12 and not window.add_button.isEnabled()


def test_paths_and_parameters_inserted(window, monkeypatch):
    window.ask_path = lambda folder: str(Path.home() / "Documents" / "Modèle TP.odt")
    window.steps.edits[0].setText("copier")
    window.steps.edits[0].setCursorPosition(len("copier"))
    window._last_edit = window.steps.edits[0]
    window.insert_path(folder=False)
    assert window.steps.edits[0].text() == "copier « ~/Documents/Modèle TP.odt »"
    window.insert_param("numéro")
    assert window.steps.edits[0].text() == "copier « ~/Documents/Modèle TP.odt »{numéro}"
    window.ask_param = lambda: "{classe}"
    window._last_edit = window.name_edit
    window.name_edit.setCursorPosition(len(window.name_edit.text()))
    window.insert_param("")
    assert window.name_edit.text() == "prépare le TP{classe}"
    assert home_path("/elsewhere/x") == "/elsewhere/x"


def test_changes_not_saved_are_asked_about(window):
    window.name_edit.setText("prépare le cours")
    window.list.setCurrentRow(1)  # cancel: stays on the macro being changed
    assert window.asked == ["prépare le cours"]
    assert window.list.currentRow() == 0 and window.name_edit.text() == "prépare le cours"
    window.answer = "discard"
    window.list.setCurrentRow(1)
    assert window.name_edit.text() == "demande à Paul {question}"
    assert MacroBook(window.book.path).get("prépare le TP") == TP
    window.list.setCurrentRow(0)
    window.name_edit.setText("prépare le cours")
    window.answer = "save"
    window.list.setCurrentRow(1)
    assert window.name_edit.text() == "demande à Paul {question}"
    assert names(window) == ["prépare le cours", "demande à Paul {question}"]


def test_an_empty_new_macro_is_left_without_asking(window):
    window.new_macro()
    window.list.setCurrentRow(0)
    assert window.asked == [] and NEW_LABEL not in names(window)


def test_the_file_is_followed(window):
    book = MacroBook(window.book.path)
    window.name_edit.setText("prépare le cours")
    book.put(Macro("range", ["fermer les fenêtres"], [], False))  # saved by voice meanwhile
    window.refresh()
    assert names(window) == ["prépare le TP", "demande à Paul {question}", "range"]
    assert window.name_edit.text() == "prépare le cours" and window.list.currentRow() == 0
    book.delete("prépare le TP")  # deleted elsewhere while changed here: kept, as a new one
    window.refresh()
    assert names(window) == ["demande à Paul {question}", "range", NEW_LABEL]
    assert window.name_edit.text() == "prépare le cours" and window.save_button.isEnabled()


def test_deleted_once_confirmed(window):
    window.ask_delete = lambda name: False
    window.delete_current()
    assert len(MacroBook(window.book.path).macros()) == 2
    window.ask_delete = lambda name: name == "prépare le TP"
    window.delete_current()
    assert [m.name for m in MacroBook(window.book.path).macros()] == ["demande à Paul {question}"]
    assert names(window) == ["demande à Paul {question}"]
    window.ask_delete = lambda name: True
    window.delete_current()
    assert names(window) == [] and not window.form.isEnabled()
    assert window.message.text() == "Aucune macro : « Nouvelle » pour en créer une."


def test_an_unreadable_file_is_never_overwritten(window):
    window.book.path.write_text("[[macro]\nname = ", encoding="utf-8")
    window.refresh()
    window.new_macro()
    window.name_edit.setText("x")
    window.steps.edits[0].setText("y")
    assert "illisible" in window.message.text() and not window.save_button.isEnabled()
    assert not window.save()
    assert window.book.path.read_text(encoding="utf-8") == "[[macro]\nname = "
    with pytest.raises(OSError):
        MacroBook(window.book.path).put(Macro("x", ["y"]))


def test_many_macros_scroll_in_the_list(qapp, tmp_path):
    book = MacroBook(tmp_path / "many.toml")
    for i in range(60):
        book.put(Macro(f"macro {i}", ["dire bonjour"], [], False))
    win = MacrosWindow(book.path)
    win.show()
    qapp.processEvents()
    assert win.list.count() == 60
    assert win.list.verticalScrollBar().isVisible()
    win.close()


def test_the_file_opens_in_the_text_editor(window, monkeypatch):
    from orapheo.ui import macros

    opened = []
    monkeypatch.setattr(macros.QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()))
    window.book.path.unlink()
    window.open_file()
    assert [Path(p) for p in opened] == [window.book.path]
    assert window.book.path.read_text(encoding="utf-8").startswith("# Macros de l'assistant vocal")


def indents(win):
    return [lab.parentWidget().layout().contentsMargins().left() > 0 for lab in win.steps.labels]


def test_steps_under_a_condition(window):
    window.new_macro()
    window.name_edit.setText("regarde les bugs")
    window.steps.edits[0].setText("ouvrir la page")
    window.steps._focus(0)
    window.condition_button.click()
    assert window.steps.steps() == ["ouvrir la page", "SI ", "", "SINON", "", "FIN SI"]
    assert window.steps.current == 1 and "sans condition" in window.message.text()
    window.steps.edits[1].setText("SI la page affiche un bug")
    window.steps.edits[2].setText("envoyer un mail")
    window.steps._focus(5)
    window.steps.add_after()
    window.steps.edits[6].setText("fermer l'onglet")
    assert indents(window) == [False, False, True, False, True, False, False]
    # as the plan counts them
    assert [lab.text() for lab in window.steps.labels] == ["1.", "2.", "3.", "", "4.", "", "5."]
    window.steps.edits[5].setText("FIN")
    assert "sans « FIN SI »" in window.message.text() and not window.save_button.isEnabled()
    window.steps.edits[5].setText("FIN SI")
    assert window.save()
    assert MacroBook(window.book.path).get("regarde les bugs").steps == [
        "ouvrir la page", "SI la page affiche un bug", "envoyer un mail", "SINON", "FIN SI",
        "fermer l'onglet",
    ]  # fmt: skip
