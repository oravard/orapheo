"""Scheduled tasks window: each task listed, told in full beside, and cancelled from here.

Replaces the tray submenu (COSMIC's tray opens no submenu of a submenu and cuts long lines):
here a task says what it does, when it runs next, until when, how a missed occurrence is
caught up, how often it already ran and, for a check or a watch, its last result. Tasks are
made by voice only; nothing is changed here but cancelling. Follows the tasks' file (a task
made, run or cancelled by voice) and the clock (« demain » becomes « aujourd'hui »).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import QFileSystemWatcher, Qt, QTimer
from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from aivoicecontrol.agent.tasks import Task, details, headline, kind_text
from aivoicecontrol.translations import tr

if TYPE_CHECKING:
    from aivoicecontrol.agent.tasks import Scheduler

HINT_STYLE = "color: palette(mid);"
REFRESH_MS = 30000  # the times said (« demain à 9:00 ») move on with the clock


class TasksWindow(QDialog):
    def __init__(
        self,
        scheduler: Callable[[], Scheduler | None],
        parent: QWidget | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        """``scheduler``: the running one, asked again at each refresh (a restart makes another)."""
        super().__init__(parent)
        self._scheduler = scheduler
        self._clock = clock
        self._tasks: list[Task] = []
        self.setWindowTitle(tr("AIVoiceControl — Tâches programmées"))
        self.resize(900, 480)

        # --- left: the tasks ---
        self.list = QListWidget()
        self.list.setWordWrap(True)
        self.list.currentRowChanged.connect(lambda _: self._show())
        explain = QLabel(
            tr(
                "Les tâches se programment à la voix : « dans 20 minutes, rappelle-moi de sortir le linge », "
                "« tous les jours à 9 h, vérifie mes mails ». Elles s'annulent ici ou à la voix : « annule "
                "la tâche 2 »."
            )
        )
        explain.setWordWrap(True)
        explain.setStyleSheet(HINT_STYLE)
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.addWidget(self.list, 1)
        left_layout.addWidget(explain)

        # --- right: the task told in full ---
        self.title = QLabel()
        self.title.setWordWrap(True)
        self.facts = QFormLayout()
        self.facts.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.facts.setRowWrapPolicy(QFormLayout.RowWrapPolicy.DontWrapRows)
        self.result_label = QLabel(tr("<b>Dernier résultat</b>"))
        self.result = QPlainTextEdit()
        self.result.setReadOnly(True)
        self.cancel_button = self._button(tr("Annuler la tâche"), self.cancel_current)
        self.detail = QWidget()
        detail = QVBoxLayout(self.detail)
        detail.setContentsMargins(0, 0, 0, 0)
        detail.addWidget(self.title)
        detail.addSpacing(6)
        detail.addLayout(self.facts)
        detail.addSpacing(6)
        detail.addWidget(self.result_label)
        detail.addWidget(self.result, 1)
        detail.addStretch(0)
        cancel_row = QHBoxLayout()
        cancel_row.addWidget(self.cancel_button)
        cancel_row.addStretch(1)
        detail.addLayout(cancel_row)

        splitter = QSplitter()
        splitter.addWidget(left)
        splitter.addWidget(self.detail)
        splitter.setSizes([340, 560])

        # --- bottom ---
        self.message = QLabel()
        self.message.setWordWrap(True)
        self.cancel_all_button = self._button(tr("Tout annuler"), self.cancel_all)
        bottom = QHBoxLayout()
        bottom.addWidget(self.message, 1)
        bottom.addWidget(self.cancel_all_button)
        bottom.addWidget(self._button(tr("Fermer"), self.close))
        layout = QVBoxLayout(self)
        layout.addWidget(splitter, 1)
        layout.addLayout(bottom)

        # The file changes when a task is made, runs or ends: followed. Several writes in a
        # row: one refresh. The clock too, while the window is shown.
        self._debounce = QTimer(self, singleShot=True, interval=300)
        self._debounce.timeout.connect(self.refresh)
        self._watcher = QFileSystemWatcher(self)
        self._watcher.fileChanged.connect(lambda _: self._debounce.start())
        self._watcher.directoryChanged.connect(lambda _: self._debounce.start())
        self._timer = QTimer(self, interval=REFRESH_MS)
        self._timer.timeout.connect(self.refresh)
        self.refresh()

    def _button(self, text: str, slot) -> QPushButton:
        button = QPushButton(text)
        button.setAutoDefault(False)
        button.clicked.connect(lambda _=False: slot())
        return button

    # --- asked to the user (replaced in tests) ---

    def ask_cancel(self, text: str) -> bool:
        buttons = QMessageBox.StandardButton
        answer = QMessageBox.question(self, tr("Annuler"), text, buttons.Yes | buttons.No, buttons.No)
        return answer == buttons.Yes

    # --- the list ---

    def _watch(self, scheduler: Scheduler) -> None:
        path = scheduler.path
        path.parent.mkdir(parents=True, exist_ok=True)
        wanted = [str(path.parent)] + ([str(path)] if path.exists() else [])
        missing = [p for p in wanted if p not in self._watcher.files() + self._watcher.directories()]
        if missing:
            self._watcher.addPaths(missing)

    def refresh(self) -> None:
        """The tasks as the scheduler holds them, the one shown kept."""
        scheduler = self._scheduler()
        if scheduler is not None:
            self._watch(scheduler)
        current = self.current()
        self._tasks = scheduler.tasks() if scheduler is not None else []
        now = self._clock()
        self.list.blockSignals(True)
        self.list.clear()
        for task in self._tasks:
            self.list.addItem(QListWidgetItem(headline(task, now)))
        row = next((i for i, t in enumerate(self._tasks) if current is not None and t.id == current.id), -1)
        if row < 0 and self._tasks:
            row = 0
        self.list.setCurrentRow(row)
        self.list.blockSignals(False)
        if scheduler is None:
            self._say(tr("Commandes vocales non démarrées : les tâches tournent avec elles."))
        elif not self._tasks:
            self._say(tr("Aucune tâche programmée."))
        else:
            self._say("")
        self.cancel_all_button.setEnabled(len(self._tasks) > 1)
        self._show()

    def current(self) -> Task | None:
        row = self.list.currentRow()
        return self._tasks[row] if 0 <= row < len(self._tasks) else None

    def _show(self) -> None:
        task = self.current()
        self.detail.setEnabled(task is not None)
        while self.facts.rowCount():
            self.facts.removeRow(0)
        if task is None:
            self.title.setText("")
            self.result_label.hide()
            self.result.hide()
            self.result.clear()
            return
        now = self._clock()
        self.title.setText(
            "<b>" + tr("Tâche n° {id} : {kind}").format(id=task.id, kind=kind_text(task).lower()) + "</b>"
        )
        for label, value in details(task, now):
            text = QLabel(value)
            text.setWordWrap(True)
            text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.facts.addRow(tr("{label} :").format(label=label), text)
        shown = task.kind == "tool"
        self.result_label.setVisible(shown)
        self.result.setVisible(shown)
        if shown:
            self.result.setPlainText(
                task.last_result if task.last_result is not None else tr("(pas encore lu)")
            )

    def facts_text(self) -> list[tuple[str, str]]:
        """The lines shown beside the list (for the tests)."""
        rows = []
        for row in range(self.facts.rowCount()):
            label = self.facts.itemAt(row, QFormLayout.ItemRole.LabelRole).widget()
            value = self.facts.itemAt(row, QFormLayout.ItemRole.FieldRole).widget()
            rows.append((label.text(), value.text()))
        return rows

    # --- cancelling ---

    def cancel_current(self) -> None:
        task, scheduler = self.current(), self._scheduler()
        if task is None or scheduler is None:
            return
        if not self.ask_cancel(tr("Annuler la tâche {id} ?\n{task}").format(id=task.id, task=headline(task))):
            return
        row = self.list.currentRow()
        scheduler.cancel(task.id)
        self.refresh()
        if self._tasks:
            self.list.setCurrentRow(min(row, len(self._tasks) - 1))
        self._say(tr("Tâche {id} annulée.").format(id=task.id))

    def cancel_all(self) -> None:
        scheduler = self._scheduler()
        if scheduler is None or not self._tasks:
            return
        count = len(self._tasks)
        if not self.ask_cancel(tr("Annuler les {count} tâches programmées ?").format(count=count)):
            return
        scheduler.cancel_all()
        self.refresh()
        self._say(tr("{count} tâches annulées.").format(count=count))

    def _say(self, text: str) -> None:
        self.message.setStyleSheet(HINT_STYLE)
        self.message.setText(text)

    # --- shown or not: the clock followed only while shown ---

    def showEvent(self, event) -> None:
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)
