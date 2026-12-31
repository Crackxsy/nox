"""Clicks next to the figure reach the program underneath: the window is only solid where the
page says something is painted."""

from __future__ import annotations

import json
import time
from typing import Any

import pytest
from PySide6.QtCore import QPoint

from nox.shell import win32
from nox.shell.pet_hit import HIT_SCRIPT, parse_regions, solid_at
from nox.shell.pet_layout import Monitor, Rect
from nox.shell.pet_window import PetWindow
from nox.shell.runtime import ShellState

SCREEN = Monitor(Rect(0, 0, 1920, 1040), primary=True)
#: The figure and a chip, in the page's own pixels.
REGIONS = [[80, 40, 100, 220], [6, 6, 60, 20]]


def test_only_painted_regions_are_solid() -> None:
    regions = parse_regions(json.dumps(REGIONS))  # as the page sends it
    assert regions is not None
    assert solid_at(80, 40, regions, 1.0)
    assert solid_at(20, 10, regions, 1.0)
    assert not solid_at(80 - 10, 150, regions, 1.0)  # 10 px beside the figure
    assert not solid_at(130, 290, regions, 1.0)


def test_regions_grow_with_the_figure_size() -> None:
    regions = parse_regions(REGIONS)
    assert regions is not None
    assert solid_at(200, 300, regions, 1.4)
    assert not solid_at(90, 150, regions, 1.4)


@pytest.mark.parametrize(
    "answer", [None, [], "rects", [[1, 2, 3]], [[1, 2, "3", 4]], [[1, 2, float("nan"), 4]]]
)
def test_an_answer_that_is_not_a_list_of_boxes_counts_as_unknown(answer: object) -> None:
    assert parse_regions(answer) is None


class Hover:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, **state: Any) -> None:
        self.styles: list[bool] = []
        self.at = QPoint(0, 0)

        def apply(_hwnd: int, enabled: bool) -> bool:
            self.styles.append(enabled)
            return True

        monkeypatch.setattr(win32, "set_click_through", apply)
        self.window = PetWindow(
            ShellState(x=100, y=100, **state),
            monitors=lambda: [SCREEN],
            cursor=lambda: self.at,
        )

    def move_to(self, x: int, y: int) -> None:
        self.at = self.window.mapToGlobal(QPoint(x, y))
        self.window.hover_tick()


def test_the_window_lets_clicks_through_beside_the_figure(
    qapp: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    hover = Hover(monkeypatch)
    hover.window.set_hit_regions(REGIONS)
    hover.move_to(70, 150)
    assert hover.styles == [True]
    hover.move_to(75, 150)
    assert hover.styles == [True]  # applied on a change only
    hover.move_to(100, 150)
    assert hover.styles == [True, False]


def test_the_window_stays_solid_while_the_page_says_nothing(
    qapp: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    hover = Hover(monkeypatch)
    hover.move_to(70, 150)
    assert hover.styles == []
    hover.window.set_hit_regions(REGIONS)
    hover.move_to(70, 150)
    hover.window.set_hit_regions(None)  # an older or an offline page
    hover.move_to(70, 150)
    assert hover.styles == [True, False]


def test_the_click_through_setting_is_left_alone(
    qapp: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    hover = Hover(monkeypatch)
    hover.window.set_hit_regions(REGIONS)
    hover.window.set_click_through(True)
    hover.move_to(100, 150)
    assert hover.styles == [True]  # still through, over the figure too
    hover.window.set_click_through(False)
    hover.move_to(70, 150)
    assert hover.styles == [True, False, True]


def test_the_pointer_is_watched_only_while_the_figure_is_shown(
    qapp: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    hover = Hover(monkeypatch)
    assert not hover.window.hover_timer.isActive()
    hover.window.show()
    assert hover.window.hover_timer.isActive()
    hover.window.hide()
    assert not hover.window.hover_timer.isActive()


def test_a_hidden_window_comes_back_solid(qapp: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    hover = Hover(monkeypatch)
    hover.window.show()
    hover.window.set_hit_regions(REGIONS)
    hover.move_to(70, 150)
    hover.window.hide()
    assert hover.styles == [True, False]


def test_the_boxes_arrive_from_a_real_page(qapp: Any) -> None:
    window = PetWindow(ShellState(), monitors=lambda: [SCREEN])
    loaded: list[bool] = []
    answers: list[object] = []
    window.view.loadFinished.connect(loaded.append)
    window.view.setHtml("<script>window.__noxPetHit = () => [[80, 40, 100.5, 220]]</script>")

    def pump(done: list[Any]) -> None:
        end = time.monotonic() + 30
        while not done and time.monotonic() < end:
            qapp.processEvents()
            time.sleep(0.01)

    pump(loaded)
    if loaded != [True]:
        pytest.skip("QtWebEngine cannot load a page on this machine")
    window.view.page().runJavaScript(HIT_SCRIPT, 0, answers.append)
    pump(answers)
    assert parse_regions(answers[0]) == [(80.0, 40.0, 100.5, 220.0)]
