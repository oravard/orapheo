"""Macros window: the user's macros listed, each edited in a form rather than in the TOML file.

The phrase, the steps one per line (added, moved, removed), the parameters taken from the
braces, and whether the macro changes something. Checked as it is typed with the rules the
file is read with (agent/macros.py): « Enregistrer » stays greyed while something is wrong.
Follows the file when it changes (a macro saved by voice, the file edited by hand).

A second tab holds the quick commands (agent/quick_book.py): their phrase can be changed and
they can be deleted; their calls are shown in plain words only (changing them needs knowing
the tools: they are made again by voice).
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, QFileSystemWatcher, QObject, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from orapheo.agent import conditions
from orapheo.agent.macros import (
    Macro,
    MacroBook,
    check,
    clean_name,
    found_params,
    macro_key,
)
from orapheo.agent.plan import MAX_STEPS
from orapheo.agent.quick_book import QuickBook, QuickCommand, quick_key
from orapheo.translations import N_, tr
from orapheo.userdirs import display_path

NEW_LABEL = N_("(nouvelle macro)")
ERROR_STYLE = "color: #c92a2a;"
HINT_STYLE = "color: palette(mid);"
STEP_INDENT = 28  # pixels, a step under a condition


def home_path(path: str) -> str:
    """« /home/u/Documents/a.odt » -> « ~/Documents/a.odt », as the steps write paths."""
    return display_path(Path(path))


class StepRows(QWidget):
    """The steps, one line each, numbered: the line last in focus is the one acted on. Those
    between « SI », « SINON » and « FIN SI » (agent/conditions.py) are shown indented."""

    def __init__(self, on_change, on_focus, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._on_change = on_change
        self._on_focus = on_focus
        self.edits: list[QLineEdit] = []
        self.labels: list[QLabel] = []
        self.current = -1
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.addStretch(1)

    def steps(self) -> list[str]:
        return [e.text() for e in self.edits]

    def set_steps(self, steps: list[str]) -> None:
        while self.edits:
            self._remove_row(len(self.edits) - 1)
        for step in steps or [""]:
            self._add_row(len(self.edits), step)
        self.current = 0 if self.edits else -1

    def _add_row(self, at: int, text: str = "") -> QLineEdit:
        row = QWidget(self)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        label = QLabel(row)
        label.setMinimumWidth(24)
        label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        edit = QLineEdit(text, row)
        edit.setPlaceholderText(tr("ex. créer le dossier « ~/Documents/TP {numéro} »"))
        edit.textChanged.connect(lambda _: self._text_changed())
        edit.returnPressed.connect(lambda e=edit: self.add_after(self.edits.index(e)))
        edit.installEventFilter(self)
        layout.addWidget(label)
        layout.addWidget(edit, 1)
        self._layout.insertWidget(at, row)
        self.edits.insert(at, edit)
        self.labels.insert(at, label)
        self._renumber()
        return edit

    def _remove_row(self, at: int) -> None:
        edit = self.edits.pop(at)
        self.labels.pop(at)
        row = edit.parentWidget()
        self._layout.removeWidget(row)
        row.setParent(None)
        row.deleteLater()
        self._renumber()

    def _text_changed(self) -> None:
        self._renumber()  # a line may have become a condition
        self._on_change()

    def _renumber(self) -> None:
        """Numbered as the plan will be: « SINON » and « FIN SI » are no steps."""
        lines, number = self.steps(), 0
        for label, line, depth in zip(self.labels, lines, conditions.depths(lines), strict=True):
            step = conditions.kind(line)[0] not in (conditions.ELSE, conditions.END)
            number += step
            label.setText(f"{number}." if step else "")
            label.parentWidget().layout().setContentsMargins(STEP_INDENT * depth, 0, 0, 0)

    def count(self) -> int:
        """The steps as they count for ``MAX_STEPS``: the empty ones too."""
        return sum(conditions.kind(s)[0] not in (conditions.ELSE, conditions.END) for s in self.steps())

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.FocusIn and watched in self.edits:
            self.current = self.edits.index(watched)
            self._on_focus(watched)
        return super().eventFilter(watched, event)

    def _focus(self, at: int) -> None:
        self.current = at
        if 0 <= at < len(self.edits):
            self.edits[at].setFocus()

    def add_after(self, at: int | None = None) -> None:
        if self.count() >= MAX_STEPS:
            return
        at = (self.current if at is None else at) + 1
        at = max(0, min(at, len(self.edits)))
        self._add_row(at)
        self._focus(at)
        self._on_change()

    def add_condition(self) -> None:
        """« SI … », a step, « SINON », a step, « FIN SI » after the current line (in its place
        when it is empty)."""
        if self.count() + 3 > MAX_STEPS:
            return
        at = self.current
        if 0 <= at < len(self.edits) and not self.edits[at].text().strip() and len(self.edits) > 1:
            self._remove_row(at)
            at -= 1
        words = {what: tr(word) for what, word in conditions.WORDS.items()}
        lines = [words[conditions.IF] + " ", "", words[conditions.ELSE], "", words[conditions.END]]
        for i, line in enumerate(lines, at + 1):
            self._add_row(i, line)
        self._focus(at + 1)
        self.edits[at + 1].end(False)
        self._on_change()

    def remove_current(self) -> None:
        at = self.current
        if not 0 <= at < len(self.edits):
            return
        if len(self.edits) == 1:
            self.edits[0].clear()
        else:
            self._remove_row(at)
        self._focus(min(at, len(self.edits) - 1))
        self._on_change()

    def move_current(self, by: int) -> None:
        at, to = self.current, self.current + by
        if not (0 <= at < len(self.edits) and 0 <= to < len(self.edits)):
            return
        a, b = self.edits[at], self.edits[to]
        text_a, text_b = a.text(), b.text()
        a.setText(text_b)
        b.setText(text_a)
        self._focus(to)
        self._on_change()


class MacrosWindow(QDialog):
    def __init__(
        self, path: Path | None = None, parent: QWidget | None = None, quick_path: Path | None = None
    ) -> None:
        """``quick_path``: the quick commands' file (by default next to ``path`` when given)."""
        super().__init__(parent)
        self.book = MacroBook(path)
        if quick_path is None and path is not None:
            quick_path = path.with_name("quick.toml")
        self.setWindowTitle(tr("Orapheo — Macros et commandes rapides"))
        self.resize(980, 560)
        self._macros: list[Macro] = []  # as in the file
        self._new: Macro | None = None  # a new macro not saved yet, listed last
        self._loaded: Macro | None = None  # the one in the form, as it was loaded
        self._row = -1
        self._last_edit: QLineEdit | None = None

        # --- left: the macros ---
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._row_changed)
        new_button = self._button(tr("Nouvelle"), self.new_macro)
        self.copy_button = self._button(tr("Dupliquer"), self.duplicate)
        self.delete_button = self._button(tr("Supprimer"), self.delete_current)
        left_buttons = QHBoxLayout()
        for b in (new_button, self.copy_button, self.delete_button):
            left_buttons.addWidget(b)
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.addWidget(self.list, 1)
        left_layout.addLayout(left_buttons)

        # --- right: the form ---
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText(tr("ex. prépare le TP"))
        self.name_edit.textChanged.connect(lambda _: self._changed())
        self.name_edit.installEventFilter(self)
        name_hint = QLabel(
            tr(
                "Ce qui change d'une fois à l'autre s'écrit entre accolades : {numéro}. Une phrase entière "
                "dite à la suite se met à la fin du nom : « demande à Paul {question} »."
            )
        )
        name_hint.setWordWrap(True)
        name_hint.setStyleSheet(HINT_STYLE)
        self.params_label = QLabel()

        self.steps = StepRows(self._changed, self._remember_edit)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.steps)
        self.add_button = self._button(tr("+ Ajouter"), lambda: self.steps.add_after())
        step_buttons = QHBoxLayout()
        step_buttons.addWidget(self.add_button)
        self.condition_button = self._button(tr("+ Condition"), self.steps.add_condition)
        self.condition_button.setToolTip(
            tr(
                "Ajoute SI, SINON et FIN SI : les étapes placées entre ces lignes ne se font que si la "
                "réponse le permet. Retirer SINON si rien n'est à faire dans l'autre cas."
            )
        )
        step_buttons.addWidget(self.condition_button)
        step_buttons.addWidget(self._button(tr("Monter"), lambda: self.steps.move_current(-1)))
        step_buttons.addWidget(self._button(tr("Descendre"), lambda: self.steps.move_current(1)))
        step_buttons.addWidget(self._button(tr("Retirer"), self.steps.remove_current))
        step_buttons.addStretch(1)
        insert_buttons = QHBoxLayout()
        self.path_button = QToolButton()
        self.path_button.setText(tr("Insérer un chemin…"))
        self.path_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        path_menu = QMenu(self.path_button)
        path_menu.addAction(tr("Un fichier…")).triggered.connect(lambda: self.insert_path(folder=False))
        path_menu.addAction(tr("Un dossier…")).triggered.connect(lambda: self.insert_path(folder=True))
        self.path_button.setMenu(path_menu)
        self.param_button = QToolButton()
        self.param_button.setText(tr("Insérer {paramètre}"))
        self.param_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.param_menu = QMenu(self.param_button)
        self.param_menu.aboutToShow.connect(self._fill_param_menu)
        self.param_button.setMenu(self.param_menu)
        insert_buttons.addWidget(self.path_button)
        insert_buttons.addWidget(self.param_button)
        insert_buttons.addStretch(1)
        steps_hint = QLabel(tr("À l'infinitif et précises : dossiers, fichiers, destinataires."))
        steps_hint.setStyleSheet(HINT_STYLE)

        self.changes_box = QCheckBox(tr("Elle crée, modifie, envoie ou supprime quelque chose"))
        self.changes_box.toggled.connect(lambda _: self._changed())
        changes_hint = QLabel(tr("Une confirmation est alors demandée au lancement."))
        changes_hint.setStyleSheet(HINT_STYLE)

        self.form = QWidget()
        form = QVBoxLayout(self.form)
        form.setContentsMargins(0, 0, 0, 0)
        form.addWidget(QLabel(tr("<b>Phrase qui la lance</b>")))
        form.addWidget(self.name_edit)
        form.addWidget(name_hint)
        form.addWidget(self.params_label)
        form.addSpacing(8)
        form.addWidget(QLabel(tr("<b>Étapes</b>")))
        form.addWidget(steps_hint)
        form.addWidget(scroll, 1)
        form.addLayout(step_buttons)
        form.addLayout(insert_buttons)
        form.addSpacing(8)
        form.addWidget(self.changes_box)
        form.addWidget(changes_hint)

        splitter = QSplitter()
        splitter.addWidget(left)
        splitter.addWidget(self.form)
        splitter.setSizes([280, 700])

        # --- bottom ---
        self.message = QLabel()
        self.message.setWordWrap(True)
        self.revert_button = self._button(tr("Annuler les modifications"), self.revert)
        self.save_button = self._button(tr("Enregistrer"), self.save)
        file_button = self._button(tr("Ouvrir le fichier…"), self.open_file)
        file_button.setToolTip(
            tr("Le fichier des macros dans l'éditeur de texte : {path}").format(path=self.book.path)
        )
        bottom = QHBoxLayout()
        bottom.addWidget(file_button)
        bottom.addWidget(self.message, 1)
        bottom.addWidget(self.revert_button)
        bottom.addWidget(self.save_button)
        bottom.addWidget(self._button(tr("Fermer"), self.close))

        macros_page = QWidget()
        page = QVBoxLayout(macros_page)
        page.addWidget(splitter, 1)
        page.addLayout(bottom)
        self.quick = QuickPanel(QuickBook(quick_path), self)
        self.tabs = QTabWidget()
        self.tabs.addTab(macros_page, tr("Macros"))
        self.tabs.addTab(self.quick, tr("Commandes rapides"))
        layout = QVBoxLayout(self)
        layout.addWidget(self.tabs, 1)

        # The file may change (a macro saved by voice, edited by hand): followed. Several
        # writes in a row: one reload.
        self._debounce = QTimer(self, singleShot=True, interval=300)
        self._debounce.timeout.connect(self.refresh)
        self._watcher = QFileSystemWatcher(self)
        self._watcher.fileChanged.connect(lambda _: self._debounce.start())
        self._watcher.directoryChanged.connect(lambda _: self._debounce.start())
        self.refresh()

    def _button(self, text: str, slot) -> QPushButton:
        button = QPushButton(text)
        button.setAutoDefault(False)  # Enter in a step adds a step, never saves
        button.clicked.connect(lambda _=False: slot())
        return button

    # --- asked to the user (replaced in tests) ---

    def ask_unsaved(self, name: str) -> str:
        """« save », « discard » or « cancel »."""
        buttons = QMessageBox.StandardButton
        answer = QMessageBox.question(
            self,
            tr("Macro modifiée"),
            tr("Enregistrer les modifications de « {name} » ?").format(name=name or tr(NEW_LABEL)),
            buttons.Save | buttons.Discard | buttons.Cancel,
            buttons.Save,
        )
        return {buttons.Save: "save", buttons.Discard: "discard"}.get(answer, "cancel")

    def ask_delete(self, name: str, quick: bool = False) -> bool:
        buttons = QMessageBox.StandardButton
        answer = QMessageBox.question(
            self,
            tr("Supprimer la commande rapide") if quick else tr("Supprimer la macro"),
            (
                tr("Supprimer la commande rapide « {name} » ?")
                if quick
                else tr("Supprimer la macro « {name} » ?")
            ).format(name=name),
            buttons.Yes | buttons.No,
            buttons.No,
        )
        return answer == buttons.Yes

    def ask_param(self) -> str:
        name, ok = QInputDialog.getText(
            self, tr("Nouveau paramètre"), tr("Nom du paramètre (ex. numéro, question) :")
        )
        return name if ok else ""

    def ask_path(self, folder: bool) -> str:
        if folder:
            return QFileDialog.getExistingDirectory(self, tr("Choisir un dossier"), str(Path.home()))
        return QFileDialog.getOpenFileName(self, tr("Choisir un fichier"), str(Path.home()))[0]

    # --- the list ---

    def _watch(self) -> None:
        self.book.path.parent.mkdir(parents=True, exist_ok=True)
        wanted = [str(self.book.path.parent)] + ([str(self.book.path)] if self.book.path.exists() else [])
        missing = [p for p in wanted if p not in self._watcher.files() + self._watcher.directories()]
        if missing:
            self._watcher.addPaths(missing)

    def refresh(self) -> None:
        """The list as in the file; the form kept when it holds changes not saved."""
        self._watch()
        keep, was_new = self.dirty(), self._is_new()
        current = self._loaded.name if self._loaded is not None and not was_new else None
        self._macros = self.book.macros()
        row = -1
        if current is not None:
            row = next((i for i, m in enumerate(self._macros) if macro_key(m.name) == macro_key(current)), -1)
            if row < 0 and keep:  # deleted elsewhere while being changed here: kept as a new one
                self._new = self._loaded
                was_new = True
        if was_new:
            row = len(self._macros)
        self.list.blockSignals(True)
        self.list.clear()
        for macro in self._macros:
            self.list.addItem(QListWidgetItem(macro.name))
        if self._new is not None:
            self.list.addItem(QListWidgetItem(tr(NEW_LABEL)))
        if row < 0 and self.list.count():
            row = 0
        self.list.setCurrentRow(row)
        self.list.blockSignals(False)
        if keep:
            self._row = row
            if was_new:
                self._loaded = self._new
            self._changed()
        else:
            self._load(row)

    def _is_new(self) -> bool:
        return self._new is not None and self._row == len(self._macros)

    def _macro_at(self, row: int) -> Macro | None:
        if 0 <= row < len(self._macros):
            return self._macros[row]
        if row == len(self._macros) and self._new is not None:
            return self._new
        return None

    def _row_changed(self, row: int) -> None:
        if row == self._row:
            return
        if self.dirty():
            answer = self.ask_unsaved(self.edited().name)
            if answer == "cancel" or (answer == "save" and not self.save(reload=False)):
                self.list.blockSignals(True)
                self.list.setCurrentRow(self._row)
                self.list.blockSignals(False)
                return
            if answer == "discard" and self._is_new():
                self._drop_new()
                row = min(row, len(self._macros) - 1)
            self.refresh_keep_row(row)
            return
        if self._is_new() and row != self._row:
            self._drop_new()
            self.refresh_keep_row(row)
            return
        self._load(row)

    def refresh_keep_row(self, row: int) -> None:
        self._loaded, self._row = None, -1
        self.refresh()
        if 0 <= row < self.list.count():
            self.list.blockSignals(True)
            self.list.setCurrentRow(row)
            self.list.blockSignals(False)
            self._load(row)

    def _drop_new(self) -> None:
        self._new = None

    def _load(self, row: int) -> None:
        self._row = row
        macro = self._macro_at(row)
        self._loaded = macro
        self.form.setEnabled(macro is not None)
        for widget in (self.name_edit, self.steps, self.changes_box):
            widget.blockSignals(True)
        self.name_edit.setText(macro.name if macro else "")
        self.steps.set_steps(list(macro.steps) if macro else [])
        self.changes_box.setChecked(macro.changes if macro else True)
        for widget in (self.name_edit, self.steps, self.changes_box):
            widget.blockSignals(False)
        self._last_edit = None
        self._changed()

    # --- the form ---

    def edited(self) -> Macro:
        """The macro as the form shows it, empty steps left out."""
        name = clean_name(self.name_edit.text())
        steps = [" ".join(s.split()) for s in self.steps.steps() if s.strip()]
        return Macro(name, steps, found_params(name, steps), self.changes_box.isChecked())

    def dirty(self) -> bool:
        if self._loaded is None:
            return False
        if self._is_new():  # something written in it
            return self.edited() != Macro("", [], [], True)
        return self.edited() != self._loaded

    def problem(self) -> str:
        """Why the form cannot be saved ("" when it can)."""
        if self.book.problem:
            return tr("Fichier des macros illisible, à corriger à la main : {problem}").format(
                problem=self.book.problem
            )
        macro = self.edited()
        if why := check(macro.name, macro.steps, macro.params):
            return why
        original = "" if self._is_new() or self._loaded is None else self._loaded.name
        for other in self._macros:
            if macro_key(other.name) == macro_key(macro.name) and macro_key(other.name) != macro_key(
                original
            ):
                return tr("Une autre macro s'appelle déjà « {name} ».").format(name=other.name)
        return ""

    def _changed(self) -> None:
        loaded = self._loaded is not None
        macro = self.edited()
        self.params_label.setText(
            tr("Paramètres : ") + ", ".join(macro.params) if macro.params else tr("Paramètres : aucun")
        )
        self.add_button.setEnabled(loaded and self.steps.count() < MAX_STEPS)
        self.condition_button.setEnabled(loaded and self.steps.count() + 3 <= MAX_STEPS)
        dirty = self.dirty()
        why = self.problem() if loaded and dirty else (self.book.problem and self.problem())
        if why:
            self.message.setStyleSheet(ERROR_STYLE)
            self.message.setText("⚠ " + why)
        elif not loaded:
            self.message.setStyleSheet(HINT_STYLE)
            self.message.setText(tr("Aucune macro : « Nouvelle » pour en créer une."))
        else:
            self.message.setStyleSheet(HINT_STYLE)
            self.message.setText(tr("Modifications non enregistrées.") if dirty else "")
        self.save_button.setEnabled(loaded and dirty and not why)
        self.revert_button.setEnabled(loaded and dirty and not self._is_new())
        self.copy_button.setEnabled(loaded and not self._is_new())
        self.delete_button.setEnabled(loaded)

    def _remember_edit(self, edit: QLineEdit) -> None:
        self._last_edit = edit

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.FocusIn and watched is self.name_edit:
            self._last_edit = self.name_edit
        return super().eventFilter(watched, event)

    def _step_edit(self) -> QLineEdit | None:
        """The step a path goes into: the one in focus last, else the first empty, else a new one."""
        if self._last_edit in self.steps.edits:
            return self._last_edit
        empty = next((e for e in self.steps.edits if not e.text().strip()), None)
        if empty is not None:
            return empty
        if self.steps.count() >= MAX_STEPS:
            return None
        self.steps.add_after(len(self.steps.edits) - 1)
        return self.steps.edits[-1]

    def insert_path(self, folder: bool) -> None:
        path = self.ask_path(folder)
        edit = self._step_edit() if path else None
        if edit is None:
            return
        text = f"« {home_path(path)} »"
        before = edit.text()[: edit.cursorPosition()]
        if before and not before.endswith(" "):
            text = " " + text
        edit.insert(text)
        edit.setFocus()

    def _fill_param_menu(self) -> None:
        self.param_menu.clear()
        for param in self.edited().params:
            self.param_menu.addAction("{" + param + "}").triggered.connect(
                lambda _=False, p=param: self.insert_param(p)
            )
        if self.edited().params:
            self.param_menu.addSeparator()
        self.param_menu.addAction(tr("Nouveau paramètre…")).triggered.connect(lambda: self.insert_param(""))

    def insert_param(self, name: str) -> None:
        name = (name or self.ask_param()).strip().strip("{}").strip()
        edit = self._last_edit or (self.steps.edits[0] if self.steps.edits else None)
        if not name or edit is None:
            return
        edit.insert("{" + name + "}")
        edit.setFocus()

    # --- actions ---

    def new_macro(self, macro: Macro | None = None) -> None:
        if self.dirty():
            answer = self.ask_unsaved(self.edited().name)
            if answer == "cancel" or (answer == "save" and not self.save(reload=False)):
                return
        self._new = macro or Macro("", [""], [], True)
        self._loaded, self._row = None, -1
        self.refresh()
        self.list.blockSignals(True)
        self.list.setCurrentRow(len(self._macros))
        self.list.blockSignals(False)
        self._load(len(self._macros))
        self.name_edit.setFocus()

    def duplicate(self) -> None:
        macro = self.edited()
        copy_name = tr("{name} (copie)").format(name=macro.name)
        self.new_macro(Macro(copy_name, list(macro.steps), list(macro.params), macro.changes))

    def delete_current(self) -> None:
        if self._is_new():
            self._drop_new()
            self.refresh_keep_row(max(0, len(self._macros) - 1))
            return
        if self._loaded is None or not self.ask_delete(self._loaded.name):
            return
        row = self._row
        try:
            self.book.delete(self._loaded.name)
        except OSError as exc:
            self._error(tr("Macro non supprimée : {error}").format(error=exc))
            return
        self._loaded = None
        self.refresh_keep_row(min(row, len(self.book.macros()) - 1))

    def open_file(self) -> None:
        """The file in the user's text editor (made first, with its explanations, if missing):
        followed here once saved."""
        if not self.book.path.exists():
            self.book.save_empty()
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.book.path)))

    def revert(self) -> None:
        self._load(self._row)

    def save(self, reload: bool = True) -> bool:
        if self._loaded is None or self.problem():
            return False
        macro = self.edited()
        replacing = "" if self._is_new() else self._loaded.name
        try:
            self.book.put(macro, replacing=replacing)
        except OSError as exc:
            self._error(tr("Macro non enregistrée : {error}").format(error=exc))
            return False
        self._new = None
        self._macros = self.book.macros()
        self._loaded = next((m for m in self._macros if macro_key(m.name) == macro_key(macro.name)), macro)
        self._row = self._macros.index(self._loaded) if self._loaded in self._macros else -1
        if reload:
            self.refresh()
            self.message.setStyleSheet(HINT_STYLE)
            self.message.setText(tr("Macro « {name} » enregistrée.").format(name=macro.name))
        return True

    def _error(self, text: str) -> None:
        self.message.setStyleSheet(ERROR_STYLE)
        self.message.setText("⚠ " + text)

    def closeEvent(self, event) -> None:
        if not self.quick.leave():
            event.ignore()
            return
        if self.dirty():
            answer = self.ask_unsaved(self.edited().name)
            if answer == "cancel" or (answer == "save" and not self.save()):
                event.ignore()
                return
            if answer == "discard":
                self._new, self._loaded = None, None
                self.refresh()
        elif self._is_new():
            self._new, self._loaded = None, None
            self.refresh()
        super().closeEvent(event)


class QuickPanel(QWidget):
    """The quick commands: the phrase renamed, the calls shown, deleted once confirmed."""

    def __init__(self, book: QuickBook, window: MacrosWindow) -> None:
        super().__init__()
        self.book = book
        self.window_ = window  # asks the user (replaced in tests)
        self._commands: list[QuickCommand] = []
        self._loaded: QuickCommand | None = None
        self._row = -1

        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._row_changed)
        self.delete_button = self._button(tr("Supprimer"), self.delete_current)
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.addWidget(self.list, 1)
        left_layout.addWidget(self.delete_button)

        self.name_edit = QLineEdit()
        self.name_edit.textChanged.connect(lambda _: self._changed())
        self.steps = QLabel()
        self.steps.setWordWrap(True)
        self.steps.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.steps.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        steps_scroll = QScrollArea()
        steps_scroll.setWidgetResizable(True)
        steps_scroll.setWidget(self.steps)
        explain = QLabel(
            tr(
                "Une commande rapide refait ces appels tels quels, tout de suite et sans le modèle. Pour les "
                "changer, refaites la demande puis dites « retiens ça comme commande rapide » sous le même "
                "nom."
            )
        )
        explain.setWordWrap(True)
        explain.setStyleSheet(HINT_STYLE)
        self.form = QWidget()
        form = QVBoxLayout(self.form)
        form.setContentsMargins(0, 0, 0, 0)
        form.addWidget(QLabel(tr("<b>Phrase qui la lance</b>")))
        form.addWidget(self.name_edit)
        form.addSpacing(8)
        form.addWidget(QLabel(tr("<b>Ce qu'elle fait</b>")))
        form.addWidget(steps_scroll, 1)
        form.addWidget(explain)

        splitter = QSplitter()
        splitter.addWidget(left)
        splitter.addWidget(self.form)
        splitter.setSizes([280, 700])

        self.message = QLabel()
        self.message.setWordWrap(True)
        self.revert_button = self._button(tr("Annuler les modifications"), self.revert)
        self.save_button = self._button(tr("Enregistrer"), self.save)
        file_button = self._button(tr("Ouvrir le fichier…"), self.open_file)
        file_button.setToolTip(
            tr("Le fichier des commandes rapides dans l'éditeur de texte : {path}").format(
                path=self.book.path
            )
        )
        bottom = QHBoxLayout()
        bottom.addWidget(file_button)
        bottom.addWidget(self.message, 1)
        bottom.addWidget(self.revert_button)
        bottom.addWidget(self.save_button)
        bottom.addWidget(self._button(tr("Fermer"), window.close))
        layout = QVBoxLayout(self)
        layout.addWidget(splitter, 1)
        layout.addLayout(bottom)

        self._debounce = QTimer(self, singleShot=True, interval=300)
        self._debounce.timeout.connect(self.refresh)
        self._watcher = QFileSystemWatcher(self)
        self._watcher.fileChanged.connect(lambda _: self._debounce.start())
        self._watcher.directoryChanged.connect(lambda _: self._debounce.start())
        self.refresh()

    def _button(self, text: str, slot) -> QPushButton:
        button = QPushButton(text)
        button.setAutoDefault(False)
        button.clicked.connect(lambda _=False: slot())
        return button

    def _watch(self) -> None:
        self.book.path.parent.mkdir(parents=True, exist_ok=True)
        wanted = [str(self.book.path.parent)] + ([str(self.book.path)] if self.book.path.exists() else [])
        missing = [p for p in wanted if p not in self._watcher.files() + self._watcher.directories()]
        if missing:
            self._watcher.addPaths(missing)

    def refresh(self) -> None:
        """The list as in the file; a phrase being changed kept."""
        self._watch()
        keep = self.dirty()
        current = self._loaded.name if self._loaded is not None else None
        self._commands = self.book.commands()
        row = next(
            (i for i, c in enumerate(self._commands) if current and quick_key(c.name) == quick_key(current)),
            -1,
        )
        self.list.blockSignals(True)
        self.list.clear()
        for command in self._commands:
            self.list.addItem(QListWidgetItem(command.name))
        if row < 0 and self.list.count():
            row = 0
        self.list.setCurrentRow(row)
        self.list.blockSignals(False)
        if keep and row >= 0 and quick_key(self._commands[row].name) == quick_key(current):
            self._row, self._loaded = row, self._commands[row]
            self._show_steps()
            self._changed()
        else:
            self._load(row)

    def _row_changed(self, row: int) -> None:
        if row == self._row:
            return
        if not self.leave():
            self.list.blockSignals(True)
            self.list.setCurrentRow(self._row)
            self.list.blockSignals(False)
            return
        self._load(row)

    def leave(self) -> bool:
        """A phrase changed and not saved: asked about; False: stay."""
        if not self.dirty():
            return True
        answer = self.window_.ask_unsaved(self.edited())
        if answer == "cancel" or (answer == "save" and not self.save(reload=False)):
            return False
        if answer == "discard":
            self.revert()
        return True

    def _load(self, row: int) -> None:
        self._row = row
        self._loaded = self._commands[row] if 0 <= row < len(self._commands) else None
        self.form.setEnabled(self._loaded is not None)
        self.name_edit.blockSignals(True)
        self.name_edit.setText(self._loaded.name if self._loaded else "")
        self.name_edit.blockSignals(False)
        self._show_steps()
        self._changed()

    def _show_steps(self) -> None:
        command = self._loaded
        self.steps.setText(
            "\n".join(f"{i}. {s}" for i, s in enumerate(command.steps(), 1)) if command else ""
        )

    def edited(self) -> str:
        return clean_name(self.name_edit.text())

    def dirty(self) -> bool:
        return self._loaded is not None and self.edited() != self._loaded.name

    def problem(self) -> str:
        if self.book.problem:
            return tr("Fichier des commandes rapides illisible, à corriger à la main : {problem}").format(
                problem=self.book.problem
            )
        name = self.edited()
        if not quick_key(name):
            return "Phrase manquante."
        original = quick_key(self._loaded.name) if self._loaded else ""
        if any(quick_key(c.name) == quick_key(name) != original for c in self._commands):
            return tr("Une autre commande rapide s'appelle déjà « {name} ».").format(name=name)
        if self.window_.book.get(name) is not None:
            return tr("Une macro s'appelle déjà « {name} ».").format(name=name)
        return ""

    def _changed(self) -> None:
        loaded = self._loaded is not None
        dirty = self.dirty()
        why = self.problem() if dirty else (self.book.problem and self.problem())
        if why:
            self.message.setStyleSheet(ERROR_STYLE)
            self.message.setText("⚠ " + why)
        elif not loaded:
            self.message.setStyleSheet(HINT_STYLE)
            self.message.setText(
                tr("Aucune commande rapide. Après une demande, dites « retiens ça comme commande rapide ».")
            )
        else:
            self.message.setStyleSheet(HINT_STYLE)
            self.message.setText(tr("Modifications non enregistrées.") if dirty else "")
        self.save_button.setEnabled(dirty and not why)
        self.revert_button.setEnabled(dirty)
        self.delete_button.setEnabled(loaded)

    def revert(self) -> None:
        self._load(self._row)

    def save(self, reload: bool = True) -> bool:
        if self._loaded is None or self.problem():
            return False
        renamed = QuickCommand(self.edited(), list(self._loaded.calls))
        try:
            self.book.put(renamed, replacing=self._loaded.name)
        except OSError as exc:
            self._error(tr("Commande rapide non enregistrée : {error}").format(error=exc))
            return False
        self._loaded = renamed
        self._commands = self.book.commands()
        if reload:
            self.refresh()
            self.message.setStyleSheet(HINT_STYLE)
            self.message.setText(tr("Commande rapide « {name} » enregistrée.").format(name=renamed.name))
        return True

    def delete_current(self) -> None:
        if self._loaded is None or not self.window_.ask_delete(self._loaded.name, quick=True):
            return
        row = self._row
        try:
            self.book.delete(self._loaded.name)
        except OSError as exc:
            self._error(tr("Commande rapide non supprimée : {error}").format(error=exc))
            return
        self._loaded = None
        self._commands = self.book.commands()
        self.refresh()
        if self._commands:
            self.list.setCurrentRow(min(row, len(self._commands) - 1))

    def open_file(self) -> None:
        if not self.book.path.exists():
            self._error(tr("Aucune commande rapide enregistrée pour l'instant."))
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.book.path)))

    def _error(self, text: str) -> None:
        self.message.setStyleSheet(ERROR_STYLE)
        self.message.setText("⚠ " + text)
