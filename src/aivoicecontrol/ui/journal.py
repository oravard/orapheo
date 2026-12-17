"""Journal window: the voice commands, the actions each one led to, and their outcome.

Reloads by itself when the journal file changes (commands may come from ``aivc ask`` as well
as from the tray application).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from PySide6.QtCore import QFileSystemWatcher, Qt, QTimer
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from aivoicecontrol.agent.journal import (
    DECISION_LABELS,
    TOOL_LABELS,
    application_of,
    default_journal_path,
    describe_tokens,
    heard_differently,
    read_journal,
    short_model,
)
from aivoicecontrol.translations import tr

MAX_REQUESTS = 200
REFUSED_COLOR = QColor("#c92a2a")
FALLBACK_COLOR = QColor("#e8590c")

DATE, REQUEST, MODEL, DECISION, RESULT = range(5)


def _one_line(text: str, limit: int = 160) -> str:
    line = " ".join(text.split())
    return line if len(line) <= limit else line[: limit - 1] + "…"


class JournalWindow(QDialog):
    def __init__(self, path: Path | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.path = path or default_journal_path()
        self.setWindowTitle(tr("AIVoiceControl — Journal des actions"))
        self.resize(1080, 520)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(5)
        self.tree.setHeaderLabels(
            [tr("Date"), tr("Demande / action"), tr("Modèle"), tr("Décision"), tr("Résultat")]
        )
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)

        self.summary = QLabel()
        reload_button = QPushButton(tr("Actualiser"))
        reload_button.clicked.connect(self.reload)
        close_button = QPushButton(tr("Fermer"))
        close_button.clicked.connect(self.close)
        bottom = QHBoxLayout()
        bottom.addWidget(self.summary, 1)
        bottom.addWidget(reload_button)
        bottom.addWidget(close_button)

        layout = QVBoxLayout(self)
        layout.addWidget(self.tree)
        layout.addLayout(bottom)

        # The file may not exist yet: watch its folder too. Several writes in a row: one reload.
        self._debounce = QTimer(self, singleShot=True, interval=300)
        self._debounce.timeout.connect(self.reload)
        self._watcher = QFileSystemWatcher(self)
        self._watcher.fileChanged.connect(lambda _: self._debounce.start())
        self._watcher.directoryChanged.connect(lambda _: self._debounce.start())
        self.reload()

    def _watch(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        wanted = [str(self.path.parent)] + ([str(self.path)] if self.path.exists() else [])
        missing = [p for p in wanted if p not in self._watcher.files() + self._watcher.directories()]
        if missing:
            self._watcher.addPaths(missing)

    def reload(self) -> None:
        self._watch()
        records = read_journal(self.path, limit=MAX_REQUESTS)
        self.tree.clear()
        for record in records:
            self.tree.addTopLevelItem(self._request_item(record))
        if records:
            self.tree.topLevelItem(0).setExpanded(True)  # the latest request
        for column, width in enumerate((140, 360, 250, 160)):
            self.tree.setColumnWidth(column, width)
        actions = sum(len(r.get("actions") or []) for r in records)
        self.summary.setText(
            tr("{requests} demande(s), {actions} action(s) — {path}").format(
                requests=len(records), actions=actions, path=self.path
            )
        )

    def _request_item(self, record: dict[str, Any]) -> QTreeWidgetItem:
        actions = record.get("actions") or []
        outcome = record.get("error") or record.get("answer") or ""
        models = record.get("models") or []
        fallbacks = record.get("fallbacks") or []
        model_text = ", ".join(short_model(m) for m in models) or "-"
        if fallbacks:
            model_text += tr(" (repli)")
        item = QTreeWidgetItem(
            [
                record.get("time", "").replace("T", " "),
                f"« {_one_line(record.get('request', ''), 120)} »",
                model_text,
                tr("{count} action(s)").format(count=len(actions)) if actions else tr("aucune action"),
                _one_line(outcome),
            ]
        )
        tip = record.get("request", "")
        if voice := record.get("voice"):
            if heard := heard_differently(record):
                tip += "\n\n" + tr("Entendu : {heard}").format(heard=heard)
            tip += "\n\n" + tr("Dictée de {audio} s (parole {speech} s), transcrite en {stt} s").format(
                audio=f"{voice.get('audio_s', 0):.1f}",
                speech=f"{voice.get('speech_s', 0):.1f}",
                stt=f"{voice.get('stt_s', 0):.2f}",
            )
        if context := record.get("context"):
            tip += "\n\n" + tr("Comprise avec les {count} demande(s) précédente(s)").format(count=context)
        item.setToolTip(REQUEST, tip)
        tip = tr("Modèle(s) : ") + (", ".join(models) or "-")
        if turns := record.get("llm_s"):
            tip += "\n" + tr("Temps de réponse du modèle : ") + ", ".join(f"{t:.1f} s" for t in turns)
        if apps := record.get("apps"):
            tip += "\n" + tr("Outils d'application offerts : ") + ", ".join(apps)
        if tokens := describe_tokens(record):
            tip += "\n" + tr("Jetons : ") + tokens
        if fallbacks:
            tip += "\n\n" + tr("Modèles en échec avant la réponse :") + "\n" + "\n".join(fallbacks)
            item.setForeground(MODEL, QBrush(FALLBACK_COLOR))
        item.setToolTip(MODEL, tip)
        item.setToolTip(RESULT, outcome)
        if record.get("error"):
            item.setForeground(RESULT, QBrush(REFUSED_COLOR))
        for action in actions:
            item.addChild(self._action_item(action, application_of(action, record)))
        return item

    def _action_item(self, action: dict[str, Any], application: str = "") -> QTreeWidgetItem:
        """``application``: the application whose own tool did it (agent/connectors.py)."""
        tool = action.get("tool", "")
        args = json.dumps(action.get("arguments"), ensure_ascii=False)
        decision = action.get("decision", "")
        mark = "✓" if action.get("ok") else "✗"
        model = action.get("model", "")
        item = QTreeWidgetItem(
            [
                "",
                f"{mark} {'🧩 ' + application + ' › ' if application else ''}"
                f"{tr(TOOL_LABELS.get(tool, tool))}  "
                f"{_one_line(args, 100)}",
                short_model(model),
                tr(DECISION_LABELS.get(decision, decision)),
                _one_line(action.get("result", "")),
            ]
        )
        item.setToolTip(REQUEST, f"{tool}\n{args}")
        item.setToolTip(MODEL, model or "-")
        item.setToolTip(RESULT, action.get("result", ""))
        if not action.get("ok"):
            for column in (REQUEST, DECISION):
                item.setForeground(column, QBrush(REFUSED_COLOR))
        item.setData(0, Qt.ItemDataRole.UserRole, action)
        return item
