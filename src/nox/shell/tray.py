"""System tray icon and menu: capture-tinted icon, privacy, mute, dashboard."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QBrush,
    QColor,
    QIcon,
    QPainter,
    QPen,
    QPixmap,
    QPolygon,
)
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from nox.core.state import PrivacyMode, SystemLevel
from nox.shell.logic import TRAY_COLOURS, ShellModel, TrayTint, tray_tint, tray_tooltip
from nox.shell.pet_layout import DEFAULT_SIZE

#: Privacy modes as words, `(de, en)`. The menu used to show `mode.value.capitalize()`, i.e. the raw
#: enum values "Full / Balanced / Private / Offline", while the dashboard said "Offline – keine
#: Cloud" for the same setting. These are the dashboard's wording, so one concept has one name.
PRIVACY_LABELS: dict[PrivacyMode, tuple[str, str]] = {
    PrivacyMode.FULL: ("Alles erlaubt", "Everything allowed"),
    PrivacyMode.BALANCED: ("Standard", "Standard"),
    PrivacyMode.PRIVATE: ("Nur lokal", "Local only"),
    PrivacyMode.OFFLINE: ("Keine Cloud", "No cloud"),
}


#: The figure's size steps (`nox.shell.pet_layout.SIZES`), `(de, en)`.
SIZE_LABELS: dict[str, tuple[str, str]] = {
    "small": ("Klein", "Small"),
    "medium": ("Mittel", "Medium"),
    "large": ("Groß", "Large"),
}


def make_tray_icon(tint: TrayTint, size: int = 32) -> QIcon:
    """Filled circle in the tint colour; inner glyph differs per tint, not colour-only."""
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    colour = QColor(TRAY_COLOURS[tint])
    painter.setBrush(QBrush(colour))
    painter.setPen(QPen(QColor("#0b0b12"), 2))
    margin = size // 6
    painter.drawEllipse(QRect(margin, margin, size - 2 * margin, size - 2 * margin))
    painter.setBrush(QBrush(QColor("#0b0b12")))
    painter.setPen(Qt.PenStyle.NoPen)
    if tint in (TrayTint.CAPTURING, TrayTint.CLOUD):
        painter.drawEllipse(QRect(size // 2 - 4, size // 2 - 4, 8, 8))  # dot = capture running
    elif tint == TrayTint.SAFE_MODE:
        painter.drawRect(QRect(size // 2 - 5, size // 2 - 5, 10, 10))  # square = stopped
    elif tint == TrayTint.CONTROLLING:
        c = size // 2
        painter.drawPolygon(  # arrow = Nox uses the pointer
            QPolygon([QPoint(c - 5, c - 8), QPoint(c - 5, c + 7), QPoint(c + 6, c + 2)])
        )
    elif tint == TrayTint.OFFLINE:
        painter.drawRect(QRect(size // 2 - 7, size // 2 - 2, 14, 4))  # bar = no connection
    elif tint == TrayTint.MUTED:
        painter.drawRect(QRect(size // 2 - 2, size // 2 - 7, 4, 14))  # vertical bar = muted
    painter.end()
    return QIcon(pix)


class TrayController:
    """Owns the QSystemTrayIcon; all actions call back into the ShellApp."""

    def __init__(
        self,
        *,
        on_toggle_pet: Callable[[], None],
        on_privacy: Callable[[PrivacyMode], None],
        on_mute: Callable[[], None],
        on_dashboard: Callable[[], object],
        on_kill: Callable[[], None],
        on_quit: Callable[[], None],
        on_click_through: Callable[[bool], None],
        on_obs_overlay: Callable[[], None] | None = None,
        on_resume: Callable[[], None] | None = None,
        on_size: Callable[[str], None] | None = None,
        language: str = "de",
    ) -> None:
        self._language = language
        de = language.startswith("de")
        self.tray = QSystemTrayIcon()
        self.menu = QMenu()
        self._tint: TrayTint | None = None

        self.action_toggle_pet = QAction("Nox anzeigen/verbergen" if de else "Show/hide Nox")
        self.action_toggle_pet.triggered.connect(on_toggle_pet)
        self.menu.addAction(self.action_toggle_pet)

        self.action_click_through = QAction("Klick-durchlässig" if de else "Click-through")
        self.action_click_through.setCheckable(True)
        self.action_click_through.toggled.connect(on_click_through)
        self.menu.addAction(self.action_click_through)

        # The figure's size; the same menu opens on a right click on the figure.
        self.size_menu = QMenu("Größe der Figur" if de else "Figure size")
        self._size_group = QActionGroup(self.size_menu)
        self.size_actions: dict[str, QAction] = {}
        for name, labels in SIZE_LABELS.items():
            act = QAction(labels[0 if de else 1])
            act.setCheckable(True)
            act.setChecked(name == DEFAULT_SIZE)
            if on_size is not None:
                act.triggered.connect(lambda _checked=False, n=name: on_size(n))
            self._size_group.addAction(act)
            self.size_menu.addAction(act)
            self.size_actions[name] = act
        if on_size is not None:
            self.menu.addMenu(self.size_menu)

        privacy_menu = self.menu.addMenu("Privatsphäre" if de else "Privacy")
        self._privacy_group = QActionGroup(self.menu)
        self._privacy_group.setExclusive(True)
        self.privacy_actions: dict[PrivacyMode, QAction] = {}
        for mode in PrivacyMode:
            act = QAction(PRIVACY_LABELS[mode][0 if de else 1])
            act.setCheckable(True)
            act.setData(mode.value)
            act.triggered.connect(lambda _checked=False, m=mode: on_privacy(m))
            self._privacy_group.addAction(act)
            privacy_menu.addAction(act)
            self.privacy_actions[mode] = act

        self.action_mute = QAction("Stumm" if de else "Mute")
        self.action_mute.setCheckable(True)
        self.action_mute.triggered.connect(lambda _checked=False: on_mute())
        self.menu.addAction(self.action_mute)

        # Nox on stream without screen-capturing the desktop pet: one click, then one confirmation.
        self.action_obs_overlay = QAction("OBS-Overlay einrichten" if de else "Set up OBS overlay")
        if on_obs_overlay is not None:
            self.action_obs_overlay.triggered.connect(on_obs_overlay)
            self.menu.addAction(self.action_obs_overlay)

        self.menu.addSeparator()
        self.action_dashboard = QAction("Dashboard öffnen" if de else "Open dashboard")
        self.action_dashboard.triggered.connect(on_dashboard)
        self.menu.addAction(self.action_dashboard)

        self.menu.addSeparator()
        # "Stopp" everywhere, like the dashboard's button: one name for
        # one control - it stops Nox everywhere.
        self.action_kill = QAction("Stopp (überall)" if de else "Stop (everywhere)")
        self.action_kill.triggered.connect(on_kill)
        self.menu.addAction(self.action_kill)

        # Only while stopped. The one way back that works when the dashboard cannot be reached.
        self.action_resume = QAction("Fortsetzen" if de else "Resume")
        self.action_resume.setVisible(False)
        if on_resume is not None:
            self.action_resume.triggered.connect(on_resume)
            self.menu.addAction(self.action_resume)

        self.action_quit = QAction("Beenden" if de else "Quit")
        self.action_quit.triggered.connect(on_quit)  # ShellApp.quit: sup.stop,, not a kill
        self.menu.addAction(self.action_quit)

        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self._on_activated)
        self._on_dashboard = on_dashboard

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        # A plain click opens, it never hides: someone looking for Nox must not lose the figure
        # by clicking its icon. Showing and hiding stays in the menu.
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self._on_dashboard()

    def show(self) -> None:
        self.tray.show()

    def hide(self) -> None:
        self.tray.hide()

    def refresh(self, model: ShellModel) -> TrayTint:
        """Re-tint icon, tooltip and checked states from the model. Returns the tint applied."""
        tint = tray_tint(model)
        self.action_resume.setVisible(model.system_level == SystemLevel.SAFE_MODE)
        if tint != self._tint:
            self.tray.setIcon(make_tray_icon(tint))
            self._tint = tint
        self.tray.setToolTip(tray_tooltip(model, self._language))
        for mode, act in self.privacy_actions.items():
            act.blockSignals(True)
            act.setChecked(mode == model.privacy_mode)
            act.setEnabled(model.connected)
            act.blockSignals(False)
        self.action_mute.blockSignals(True)
        self.action_mute.setChecked(model.muted)
        self.action_mute.setEnabled(model.connected)
        self.action_mute.blockSignals(False)
        self.action_click_through.blockSignals(True)
        self.action_click_through.setChecked(model.click_through)
        self.action_click_through.blockSignals(False)
        self.action_dashboard.setEnabled(model.connected)
        return tint

    def show_size(self, name: str) -> None:
        """Tick the size step in force (an unknown one counts as the usual size)."""
        self.size_actions.get(name, self.size_actions[DEFAULT_SIZE]).setChecked(True)

    def notify(self, title: str, text: str, critical: bool = False) -> None:
        icon = (
            QSystemTrayIcon.MessageIcon.Critical
            if critical
            else QSystemTrayIcon.MessageIcon.Information
        )
        self.tray.showMessage(title, text, icon, 4000)
