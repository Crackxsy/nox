"""A window is Nox's by its title only when the title says Nox as a word."""

from __future__ import annotations

import pytest

from nox.desktop.tools import _TitleGuard
from tests.unit.desktop.test_computer_use import Recorder, World, make

OWN = (
    "Nox",
    "Nox - Google Chrome",
    "Darf Nox das?",
    "(nox) Dashboard",
    "Nox-Node",
    "nox_config.yaml - Editor",
    "Nox OS",
    "NoxOS Einrichtung",
)
FOREIGN = (
    "Equinox 2030 - Kalender",
    "Knoxville Reiseplan.odt",
    "Noxious Weeds - Browser",
    "Obnoxious.txt - Editor",
)


@pytest.mark.parametrize("title", OWN)
def test_a_title_naming_nox_is_left_alone(title: str) -> None:
    assert _TitleGuard().typing_refusal(1, title) is not None


@pytest.mark.parametrize("title", FOREIGN)
def test_a_word_that_merely_holds_the_letters_is_not(title: str) -> None:
    assert _TitleGuard().typing_refusal(1, title) is None


def test_computer_use_clicks_a_foreign_window_with_the_letters_in_its_title() -> None:
    title = (1, "Equinox 2030 - Kalender")
    world, rec = World(), Recorder(front=title, at=title)
    cu = make(world, rec)
    cu.start_session(minutes=5, max_actions=10, program="editor")
    cu.pointer("click", 100, 100)
    assert rec.events
