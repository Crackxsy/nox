"""The figure's size: three steps, chosen on the figure or in the tray, kept and applied at once."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import QPoint, Qt

from nox.shell.app import ShellApp
from nox.shell.pet_layout import Monitor, Rect
from nox.shell.pet_window import PetWindow
from nox.shell.runtime import ShellState, load_shell_state

SCREEN = Monitor(Rect(0, 0, 1920, 1040), primary=True)


def screens() -> list[Monitor]:
    return [SCREEN]


def test_the_usual_size_is_unchanged(qapp: Any) -> None:
    window = PetWindow(ShellState(), monitors=screens)
    assert (window.width(), window.height()) == (260, 300)
    assert window.view.zoomFactor() == 1.0


def test_a_saved_size_is_used_from_the_start(qapp: Any) -> None:
    window = PetWindow(ShellState(size="large"), monitors=screens)
    assert (window.width(), window.height()) == (364, 420)
    assert (window.view.width(), window.view.height()) == (364, 420)
    assert window.view.zoomFactor() == 1.4


def test_an_unknown_size_is_the_usual_one(qapp: Any) -> None:
    window = PetWindow(ShellState(size="huge"), monitors=screens)
    assert (window.width(), window.height()) == (260, 300)


def test_a_new_size_keeps_the_figure_standing_where_it_was(qapp: Any) -> None:
    moved: list[tuple[int, int]] = []
    window = PetWindow(
        ShellState(x=500, y=400), on_moved=lambda x, y: moved.append((x, y)), monitors=screens
    )
    window.set_size("small")
    assert (window.width(), window.height()) == (208, 240)
    assert (window.x() + window.width() // 2, window.y() + window.height()) == (630, 700)
    assert window.view.zoomFactor() == 0.8
    assert moved == [(window.x(), window.y())]


def test_a_larger_figure_from_the_default_corner_stays_on_its_screen(qapp: Any) -> None:
    moved: list[tuple[int, int]] = []
    window = PetWindow(
        ShellState(), on_moved=lambda x, y: moved.append((x, y)), monitors=screens
    )
    window.set_size("large")
    assert window.x() + window.width() == SCREEN.area.right
    assert window.y() + window.height() <= SCREEN.area.bottom
    assert moved == [(window.x(), window.y())]


def test_a_right_click_on_the_figure_asks_for_nox_menu_not_the_browsers(qapp: Any) -> None:
    asked: list[QPoint] = []
    window = PetWindow(ShellState(), monitors=screens, on_menu=asked.append)
    at = QPoint(30, 40)
    assert window.view.contextMenuPolicy() == Qt.ContextMenuPolicy.CustomContextMenu
    # QtWebEngine emits this once the page has handled the click; no page is loaded here
    window.view.customContextMenuRequested.emit(at)
    assert asked == [window.view.mapToGlobal(at)]


def make_app(tmp_path: Path, factory: Any) -> ShellApp:
    return ShellApp(
        runtime_dir=tmp_path,
        config={"identity": {"ui_language": "de"}},
        bridge_factory=factory,
        enable_hotkeys=False,
        open_url=lambda _url: None,
    )


def test_the_size_chosen_in_the_menu_applies_at_once_and_is_kept(
    qapp: Any, tmp_path: Path, fake_bridge_factory: Any
) -> None:
    factory, _ = fake_bridge_factory
    app = make_app(tmp_path, factory)
    assert app.pet is not None
    actions = app.tray.size_actions
    assert [a.text() for a in actions.values()] == ["Klein", "Mittel", "Groß"]
    assert actions["medium"].isChecked()

    actions["large"].trigger()

    assert app.pet.width() == 364 and actions["large"].isChecked()
    assert load_shell_state(tmp_path).size == "large"
    again = make_app(tmp_path, factory)
    assert again.pet is not None and again.pet.width() == 364
    assert again.tray.size_actions["large"].isChecked()
