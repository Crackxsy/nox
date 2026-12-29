"""Where computer use never acts: privacy zones, terminals, and steps that cannot be taken back.
Fakes only - no real mouse or keyboard event is ever sent by these tests."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from nox.desktop.computer_use import ComputerUse, ComputerUseError
from nox.security.privacy import PrivacyService

EDITOR = (100, "Unbenannt - Editor", "Notepad")
PROCESSES = {100: "notepad.exe", 200: "chrome.exe", 300: "keepassxc.exe", 400: "python.exe"}


@dataclass
class Recorder:
    events: list[tuple[Any, ...]] = field(default_factory=list)
    front: tuple[Any, ...] = EDITOR
    under_cursor: tuple[Any, ...] = EDITOR
    at_target: tuple[Any, ...] = EDITOR
    button: str = ""

    def screen(self) -> tuple[int, int, int, int]:
        return (0, 0, 1920, 1080)

    def window_at(self, x: int, y: int) -> tuple[Any, ...]:
        return self.under_cursor if (x, y) == (500, 500) else self.at_target

    def foreground(self) -> tuple[Any, ...]:
        return self.front

    def cursor(self) -> tuple[int, int]:
        return (500, 500)

    def stop_pressed(self) -> bool:
        return False

    def button_at(self, x: int, y: int) -> str:
        return self.button

    def focused_button(self) -> str:
        return self.button

    def mouse(self, dx: int, dy: int, flags: int, data: int = 0) -> None:
        self.events.append(("mouse", flags))

    def key(self, vk: int, *, up: bool) -> None:
        self.events.append(("key", vk, up))


def make(rec: Recorder, **kwargs: Any) -> ComputerUse:
    computer = ComputerUse(
        enabled=lambda: True,
        game_running=lambda: False,
        game_in_foreground=lambda: False,
        nox_pids=set,
        sender=lambda: rec,
        audit=lambda *_a: None,
        process_name=lambda pid: PROCESSES.get(pid, ""),
        **kwargs,
    )
    computer.start_session(minutes=5, max_actions=50)
    return computer


def refused(computer: ComputerUse, rec: Recorder) -> None:
    for action in (
        lambda: computer.keys("a"),
        lambda: computer.pointer("click"),
        lambda: computer.pointer("scroll", amount=1),
    ):
        with pytest.raises(ComputerUseError):
            action()
    assert rec.events == []


@pytest.mark.parametrize(
    "window",
    [
        (200, "Online-Banking - Beispielbank", "Chrome_WidgetWin_1"),
        (300, "Tresor", "Qt5"),
        (200, "Posteingang - Mail", "Chrome_WidgetWin_1"),
        (200, "WhatsApp", "Chrome_WidgetWin_1"),
    ],
)
def test_nothing_is_sent_into_a_privacy_zone(window: tuple[Any, ...]) -> None:
    rec = Recorder(front=window, under_cursor=window)
    refused(make(rec), rec)
    assert make(rec).typing_refusal(window[0], window[1]) is not None


@pytest.mark.parametrize("where", ["front", "under_cursor", "at_target"])
def test_the_target_window_counts_as_much_as_the_front_one(where: str) -> None:
    rec = Recorder()
    setattr(rec, where, (200, "Posteingang - Mail", "Chrome_WidgetWin_1"))

    with pytest.raises(ComputerUseError, match="privacy zone"):
        make(rec).pointer("click", 10, 10) if where == "at_target" else make(rec).pointer("click")

    assert rec.events == []


def test_the_configured_zones_decide() -> None:
    privacy = PrivacyService(zones=[{"id": "geheim", "window_titles": ["*editor*"]}])
    rec = Recorder()
    refused(make(rec, zone_of=privacy.match_zone), rec)


@pytest.mark.parametrize(
    "window",
    [
        (400, "C:", "ConsoleWindowClass"),
        (400, "Start", "CASCADIA_HOSTING_WINDOW_CLASS"),
        (500, "Start", "Fenster"),
    ],
)
def test_nothing_is_sent_into_a_terminal(window: tuple[Any, ...]) -> None:
    PROCESSES[500] = "pwsh.exe"
    rec = Recorder(front=window, under_cursor=window)
    refused(make(rec), rec)


def test_nothing_is_typed_into_a_shell_window() -> None:
    PROCESSES[500] = "cmd.exe"
    assert make(Recorder()).typing_refusal(500, "Start") is not None


def test_a_program_that_cannot_be_identified_is_off_limits() -> None:
    def unreadable(_pid: int) -> str:
        raise PermissionError

    rec = Recorder()
    computer = make(rec)
    computer._process_name = unreadable
    refused(computer, rec)


@pytest.mark.parametrize(
    "combo",
    [
        "shift+delete",
        "Shift+Del",
        "umschalt+entf",
        "SHIFT + Entf",
        "ctrl+shift+delete",
        "alt+shift+delete",
        "ctrl+enter",
    ],
)
def test_deleting_for_good_and_send_shortcuts_are_never_pressed(combo: str) -> None:
    rec = Recorder()
    with pytest.raises(ComputerUseError):
        make(rec).keys(combo)
    assert rec.events == []


@pytest.mark.parametrize(
    "label", ["&Senden", "Jetzt bezahlen", "Zahlungspflichtig bestellen", "&Delete", "Löschen"]
)
def test_a_button_that_sends_pays_or_deletes_is_left_to_the_user(label: str) -> None:
    rec = Recorder(button=label)
    computer = make(rec)
    for action in (lambda: computer.pointer("click"), lambda: computer.keys("enter")):
        with pytest.raises(ComputerUseError, match="yourself"):
            action()
    assert rec.events == []


@pytest.mark.parametrize(
    "window",
    [
        (200, "Kasse - Beispielshop", "Chrome_WidgetWin_1"),
        (200, "Checkout | Example Store", "Chrome_WidgetWin_1"),
        (400, "Datei löschen", "#32770"),
    ],
)
def test_a_checkout_or_delete_dialog_is_not_confirmed(window: tuple[Any, ...]) -> None:
    rec = Recorder(front=window, under_cursor=window)
    computer = make(rec)
    for action in (lambda: computer.pointer("click"), lambda: computer.keys("enter")):
        with pytest.raises(ComputerUseError, match="yourself"):
            action()
    assert rec.events == []


def test_ordinary_buttons_and_keys_still_work() -> None:
    rec = Recorder(button="&Speichern")
    computer = make(rec)
    computer.pointer("click")
    computer.keys("enter")
    computer.keys("delete")
    assert len(rec.events) == 6
