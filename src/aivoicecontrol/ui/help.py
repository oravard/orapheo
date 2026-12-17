"""Cheat sheet window: the voice commands and keys, one short line each, with a search field.

Built from :class:`aivoicecontrol.help.HelpCatalog` (the language's lines, the assistant's
name, the configured keys, the tools the model is offered).
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from aivoicecontrol.help import HelpCatalog
from aivoicecontrol.translations import tr

STEMS = Qt.ItemDataRole.UserRole


class HelpWindow(QDialog):
    def __init__(self, catalog: HelpCatalog, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("AIVoiceControl — Aide-mémoire"))
        self.resize(620, 680)

        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("Chercher : effacer, finir, mail…"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(2)
        self.tree.setHeaderHidden(True)
        self.tree.setRootIsDecorated(False)
        self.tree.setItemsExpandable(False)
        self.tree.setSelectionMode(QTreeWidget.SelectionMode.NoSelection)
        self.tree.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.header().setStretchLastSection(True)

        self.hint = QLabel()
        self.hint.setWordWrap(True)
        close_button = QPushButton(tr("Fermer"))
        close_button.clicked.connect(self.close)
        bottom = QHBoxLayout()
        bottom.addWidget(self.hint, 1)
        bottom.addWidget(close_button)

        layout = QVBoxLayout(self)
        layout.addWidget(self.search)
        layout.addWidget(self.tree)
        layout.addLayout(bottom)
        self.set_catalog(catalog)

    def set_catalog(self, catalog: HelpCatalog) -> None:
        """Fill the window (again: the name, the keys or the model may have changed)."""
        self.tree.clear()
        bold = QFont(self.font())
        bold.setBold(True)
        title = QFont(bold)
        title.setPointSizeF(bold.pointSizeF() * 1.15)
        for name, rows in catalog.sections():
            section = QTreeWidgetItem([name])
            section.setFont(0, title)
            section.setFirstColumnSpanned(True)
            section.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.tree.addTopLevelItem(section)
            for phrase, explain, stems in rows:
                item = QTreeWidgetItem([phrase, explain])
                item.setFont(0, bold)
                item.setData(0, STEMS, stems)
                item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                section.addChild(item)
            section.setExpanded(True)
        self.hint.setText(
            tr(
                "Vous pouvez aussi demander : « {name}, comment faire pour… ? », même pendant une dictée."
            ).format(name=catalog.name)
        )
        self._filter(self.search.text())

    def _filter(self, text: str) -> None:
        for i in range(self.tree.topLevelItemCount()):
            section = self.tree.topLevelItem(i)
            shown = 0
            for j in range(section.childCount()):
                item = section.child(j)
                found = HelpCatalog.found(text, item.text(0), item.text(1), item.data(0, STEMS) or ())
                item.setHidden(not found)
                shown += found
            section.setHidden(not shown)

    def present(self) -> None:
        self.search.clear()
        self.show()
        self.raise_()
        self.activateWindow()
        self.search.setFocus()
