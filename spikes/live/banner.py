"""« Ne pas toucher au bureau » : shown while spikes/live_chain.py drives the real desktop.

Never takes the focus (the trials depend on the window in front). Closed by the harness
(SIGTERM), or by its button.

    uv run python spikes/live/banner.py ["texte de la deuxième ligne"]
"""

from __future__ import annotations

import signal
import sys

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont, QGuiApplication
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QVBoxLayout, QWidget

APP_ID = "orapheo-test-banner"


def main() -> int:
    QGuiApplication.setDesktopFileName(APP_ID)
    app = QApplication(sys.argv)
    signal.signal(signal.SIGTERM, lambda *_: app.quit())
    signal.signal(signal.SIGINT, lambda *_: app.quit())
    tick = QTimer()  # lets Python handle the signals while Qt runs
    tick.start(200)
    tick.timeout.connect(lambda: None)

    w = QWidget()
    w.setWindowTitle("Essai en cours — ne pas toucher au bureau")
    w.setWindowFlags(
        Qt.WindowType.Window | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus
    )
    w.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    w.setStyleSheet("background: #b3261e; color: white;")
    layout = QVBoxLayout(w)
    title = QLabel("NE PAS TOUCHER AU BUREAU")
    title.setFont(QFont("", 28, QFont.Weight.Bold))
    title.setAlignment(Qt.AlignmentFlag.AlignCenter)
    detail = QLabel(
        sys.argv[1] if len(sys.argv) > 1 else "Essai de l'assistant en cours : ni clavier ni souris."
    )
    detail.setFont(QFont("", 14))
    detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
    detail.setWordWrap(True)
    stop = QPushButton("Arrêter l'essai (fermer)")
    stop.setStyleSheet("background: white; color: #b3261e; padding: 6px;")
    stop.clicked.connect(app.quit)
    layout.addWidget(title)
    layout.addWidget(detail)
    layout.addWidget(stop)
    w.resize(620, 200)
    w.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
