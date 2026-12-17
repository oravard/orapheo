"""Confirmation window: may the agent perform an action needing the user's approval?

Refusing is the default (Escape, closing the window, no answer in time).
"""

from __future__ import annotations

import json

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QPushButton, QVBoxLayout, QWidget

from aivoicecontrol.agent.agent import Action
from aivoicecontrol.agent.journal import action_request
from aivoicecontrol.agent.runner import CONFIRM_TIMEOUT_S
from aivoicecontrol.agent.tools import Tool
from aivoicecontrol.translations import tr

YES, SESSION, NO = "yes", "session", "no"


def _format_arguments(arguments: dict | None) -> str:
    lines = []
    for key, value in (arguments or {}).items():
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        lines.append(f"{key} : {text}")
    return "\n".join(lines)


class ConfirmDialog(QDialog):
    def __init__(self, request: str, action: Action, tool: Tool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("AIVoiceControl — Confirmation"))
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
        self.setMinimumWidth(460)
        self.answer = NO

        layout = QVBoxLayout(self)
        if request:
            heard = QLabel(tr("Commande : « {request} »").format(request=request))
            heard.setWordWrap(True)
            layout.addWidget(heard)
        label = action_request(action)
        what = QLabel(f"<b>{_escape(label[:1].upper() + label[1:])}</b> ?")
        what.setWordWrap(True)
        layout.addWidget(what)
        if details := _format_arguments(action.arguments):
            args = QLabel(details)
            args.setWordWrap(True)
            args.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            args.setStyleSheet("font-family: monospace;")
            layout.addWidget(args)
        if action.why:  # why it is asked: the setting deciding it, a fallback model
            why = QLabel(action.why)
            why.setWordWrap(True)
            layout.addWidget(why)
        kind = (
            tr("Action à risque demandée par le modèle {model} (outil {tool}).")
            if tool.risky
            else tr("Demandé par le modèle {model} (outil {tool}).")
        )
        note = QLabel(
            kind.format(model=action.model or "?", tool=tool.name)
            + " "
            + tr("Sans réponse dans {minutes} min, c'est refusé.").format(
                minutes=f"{CONFIRM_TIMEOUT_S / 60:.0f}"
            )
        )
        note.setWordWrap(True)
        note.setEnabled(False)  # secondary text
        layout.addWidget(note)

        buttons = QDialogButtonBox()
        self.refuse_button = buttons.addButton(tr("Refuser"), QDialogButtonBox.ButtonRole.RejectRole)
        self.session_button = self._add(buttons, tr("Autoriser pour la session"), SESSION)
        self.session_button.setVisible(action.for_session)  # else it holds for this time only
        self.allow_button = self._add(buttons, tr("Autoriser"), YES)
        self.refuse_button.setDefault(True)
        self.refuse_button.setFocus()
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _add(self, buttons: QDialogButtonBox, text: str, answer: str) -> QPushButton:
        button = buttons.addButton(text, QDialogButtonBox.ButtonRole.AcceptRole)
        button.setAutoDefault(False)
        button.clicked.connect(lambda: self._answer(answer))
        return button

    def _answer(self, answer: str) -> None:
        self.answer = answer
        self.accept()

    def reject(self) -> None:
        self.answer = NO
        super().reject()


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
