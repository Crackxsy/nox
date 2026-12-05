"""A left click on the tray icon opens the dashboard and leaves the figure alone."""

from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import QSystemTrayIcon

from nox.shell.tray import TrayController


def test_a_left_click_opens_the_dashboard_and_hides_nothing(qapp: Any) -> None:
    pressed: list[str] = []

    def record(name: str) -> Any:
        return lambda *_args: pressed.append(name)

    tray = TrayController(
        on_toggle_pet=record("pet"),
        on_privacy=record("privacy"),
        on_mute=record("mute"),
        on_dashboard=record("dashboard"),
        on_kill=record("kill"),
        on_quit=record("quit"),
        on_click_through=record("click-through"),
    )
    tray.tray.activated.emit(QSystemTrayIcon.ActivationReason.Trigger)
    assert pressed == ["dashboard"]
    tray.action_toggle_pet.trigger()
    assert pressed == ["dashboard", "pet"]
