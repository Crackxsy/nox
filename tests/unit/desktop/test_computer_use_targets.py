"""Where computer use never acts: privacy zones, terminals, and steps that cannot be taken back.
Fakes only - no real mouse or keyboard event is ever sent by these tests."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from nox.desktop.computer_use import (
    ComputerUse,
    ComputerUseError,
    DryRunSender,
    commit_refusal,
    is_button_class,
)
from nox.security.privacy import PrivacyService

EDITOR = (100, "Unbenannt - Editor", "Notepad")
PROCESSES = {
    100: "notepad.exe",
    200: "chrome.exe",
    300: "keepassxc.exe",
    400: "python.exe",
    600: "code.exe",
}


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

    def focused_button(self) -> str | None:
        return self.button or None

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


@pytest.mark.parametrize(
    "window",
    [(200, "Editor", ""), (0, "Editor", "Notepad"), (999, "Editor", "Notepad")],
)
def test_a_window_that_cannot_be_identified_gets_nothing(window: tuple[Any, ...]) -> None:
    rec = Recorder(front=window, under_cursor=window)
    refused(make(rec), rec)


@pytest.mark.parametrize(
    ("klass", "refusal"),
    [("", "cannot be read"), ("ConsoleWindowClass", "terminal"), ("#32770", "deletes")],
)
def test_typing_looks_at_the_window_class(klass: str, refusal: str) -> None:
    computer = make(Recorder(), window_class=lambda _handle: klass)

    assert refusal in (computer.typing_refusal(100, "Datei löschen", 7) or "")


@pytest.mark.parametrize(
    "klass",
    ["Button", "TButton", "TBitBtn", "TcxButton", "WindowsForms10.BUTTON.app.0.141b42a_r6_ad1"],
)
def test_native_delphi_and_winforms_buttons_are_recognised(klass: str) -> None:
    assert is_button_class(klass)


@pytest.mark.parametrize("klass", ["Edit", "TEdit", "WindowsForms10.EDIT.app.0.1", "Notepad"])
def test_other_controls_are_no_buttons(klass: str) -> None:
    assert not is_button_class(klass)


@pytest.mark.parametrize("label", ["&Senden", "&Speichern", ""])
def test_nothing_is_typed_into_a_focused_button(label: str) -> None:
    computer = make(Recorder(), window_class=lambda _h: "Notepad", focused_button=lambda: label)

    assert computer.typing_refusal(100, "Editor", 7) is None  # not yet in front
    assert "button" in (computer.typing_refusal(100, "Editor", 7, in_front=True) or "")


def test_typing_into_any_other_control_goes_on() -> None:
    computer = make(Recorder(), window_class=lambda _h: "Notepad", focused_button=lambda: None)

    assert computer.typing_refusal(100, "Editor", 7, in_front=True) is None


@pytest.mark.parametrize("combo", ["a", "7", "shift+s"])
def test_no_character_key_goes_into_a_focused_button(combo: str) -> None:
    rec = Recorder(button="&Speichern")
    with pytest.raises(ComputerUseError, match="button"):
        make(rec).keys(combo)
    assert rec.events == []


def test_the_focused_button_is_checked_before_space_and_enter_are_typed() -> None:
    rec = Recorder(button="Jetzt bezahlen")
    computer = make(rec)
    for combo in ("space", "enter", "shift+space"):
        with pytest.raises(ComputerUseError, match="yourself"):
            computer.keys(combo)
    assert rec.events == []


@pytest.mark.parametrize(
    ("title", "process"),
    [
        ("payment.py - shop - Visual Studio Code", "Code.exe"),
        ("Run actions/checkout@v4 · Workflow", "chrome.exe"),
    ],
)
def test_a_file_in_an_editor_or_a_ci_step_is_no_checkout(title: str, process: str) -> None:
    assert commit_refusal(title, "Chrome_WidgetWin_1", process=process) is None


@pytest.mark.parametrize(
    ("title", "process"),
    [
        ("payment.js - Example Store", "chrome.exe"),
        ("payment.js - Example Store", "firefox.exe"),
        ("payment.js - Example Store", "msedge.exe"),
        ("payment.js - Example Store", ""),
        ("actions/checkout - Example Store", "chrome.exe"),
        ("Actions/Checkout@v4 - Example Store", "chrome.exe"),
    ],
)
def test_a_page_title_cannot_excuse_itself(title: str, process: str) -> None:
    assert commit_refusal(title, "Chrome_WidgetWin_1", process=process) is not None


@pytest.mark.parametrize(("pid", "allowed"), [(600, True), (200, False)])
def test_the_program_of_the_window_decides_about_a_file_name(pid: int, allowed: bool) -> None:
    window = (pid, "payment.py - shop", "Chrome_WidgetWin_1")
    rec = Recorder(front=window, under_cursor=window)
    computer = make(rec, window_class=lambda _h: "Chrome_WidgetWin_1")

    assert (computer.typing_refusal(pid, window[1], 7) is None) is allowed
    for action in (lambda: computer.pointer("click"), lambda: computer.keys("enter")):
        if allowed:
            action()
        else:
            with pytest.raises(ComputerUseError, match="yourself"):
                action()


@pytest.mark.parametrize("title", ["Payment - Example Store", "shop.example/checkout", "Kasse"])
def test_a_checkout_is_still_one(title: str) -> None:
    assert commit_refusal(title, "Chrome_WidgetWin_1") is not None


def test_the_dry_run_sender_still_works() -> None:
    computer = make(Recorder())
    sender = DryRunSender()
    computer._make_sender = lambda: sender

    computer.pointer("click")
    computer.keys("enter")

    assert len(sender.events) == 4
