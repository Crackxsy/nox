"""The notice on screen while Nox controls mouse and keyboard, with a stop button.

It belongs to the shell, not to the pet page: the pet can be hidden, click-through or out of the
way of a full-screen program, and this has to stay readable. It lies on top of other windows and
never takes the keyboard focus. Nox does not click it: computer use refuses every window of Nox.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

BANNER_NAME = "noxControlBanner"
_MARGIN_PX = 16
_STYLE = (
    f"#{BANNER_NAME}{{background:#ffb454;border:3px solid #0b0b12;border-radius:8px}}"
    f"#{BANNER_NAME} QLabel{{color:#0b0b12;font-weight:600}}"
    f"#{BANNER_NAME} QPushButton{{background:#0b0b12;color:#ffffff;border:0;border-radius:6px;"
    "padding:6px 14px;font-weight:600}"
)

_TEXT = {
    "de": {
        "here": "Nox steuert Maus und Tastatur.",
        "node": "Nox steuert Maus und Tastatur auf einem anderen PC.",
        "both": "Nox steuert Maus und Tastatur – hier und auf einem anderen PC.",
        "stop": "Stopp (überall)",
    },
    "en": {
        "here": "Nox is controlling mouse and keyboard.",
        "node": "Nox is controlling mouse and keyboard on another PC.",
        "both": "Nox is controlling mouse and keyboard here and on another PC.",
        "stop": "Stop (everywhere)",
    },
}


class ControlBanner(QWidget):
    def __init__(self, *, on_stop: Callable[[], None], language: str = "de") -> None:
        super().__init__()
        self._text = _TEXT["de" if language.startswith("de") else "en"]
        self.setObjectName(BANNER_NAME)
        self.setWindowTitle("Nox")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(_STYLE)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 10, 10, 10)
        layout.setSpacing(14)
        self.label = QLabel()
        layout.addWidget(self.label)
        self.stop_button = QPushButton(self._text["stop"])
        self.stop_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.stop_button.clicked.connect(lambda _checked=False: on_stop())
        layout.addWidget(self.stop_button)

    def set_control(self, *, here: bool, node: bool) -> None:
        """Show what is being controlled, or hide the notice when nothing is."""
        if not (here or node):
            self.hide()
            return
        self.label.setText(self._text["both" if here and node else "here" if here else "node"])
        self.adjustSize()
        self._place()
        self.show()
        self.raise_()

    def _place(self) -> None:
        """Bottom centre of the primary screen, above the task bar."""
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        self.move(
            area.x() + (area.width() - self.width()) // 2,
            area.y() + area.height() - self.height() - _MARGIN_PX,
        )
