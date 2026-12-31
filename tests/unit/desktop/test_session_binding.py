"""A computer-use session is for the program it named: nothing goes into another one, and a
switch after the first action ends it. Fakes only - no real mouse or keyboard event is sent."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest
from pydantic import ValidationError

from nox.core.config.hands import ComputerUseConfig
from nox.desktop.computer_tools import register_computer_tools
from nox.desktop.computer_use import KEYS, ComputerUse, ComputerUseError, DryRunSender
from nox.tools.registry import ToolRegistry

EDITOR = (100, "liste.txt - Editor", "Notepad")
PAINT = (200, "Unbenannt - Paint", "MSPaintApp")
MAIL = (300, "Posteingang - Mail", "Chrome_WidgetWin_1")
PROCESSES = {100: "Notepad.exe", 200: "mspaint.exe", 300: "chrome.exe"}


@dataclass
class Recorder:
    front: tuple[Any, ...] = EDITOR
    under_cursor: tuple[Any, ...] = EDITOR
    at_target: tuple[Any, ...] = EDITOR
    events: list[tuple[Any, ...]] = field(default_factory=list)
    after_event: Any = None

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

    def mouse(self, dx: int, dy: int, flags: int, data: int = 0) -> None:
        self.events.append(("mouse", flags))
        if self.after_event:
            self.after_event()

    def key(self, vk: int, *, up: bool) -> None:
        self.events.append(("key", vk, up))
        if self.after_event:
            self.after_event()


def make(rec: Any, **kwargs: Any) -> ComputerUse:
    return ComputerUse(
        enabled=lambda: True,
        game_running=lambda: False,
        game_in_foreground=lambda: False,
        nox_pids=lambda: {4242},
        sender=lambda: rec,
        audit=lambda *_a: None,
        process_name=lambda pid: PROCESSES.get(pid, ""),
        runs_shell=lambda _pid: False,
        **kwargs,
    )


def session(rec: Any, program: str = "notepad.exe") -> ComputerUse:
    computer = make(rec)
    computer.start_session(minutes=5, max_actions=50, program=program)
    return computer


@pytest.mark.parametrize("program", ["notepad", "Notepad.EXE", " notepad.exe "])
def test_the_program_is_matched_by_its_executable_name(program: str) -> None:
    rec = Recorder()
    session(rec, program).keys("tab")
    assert rec.events


@pytest.mark.parametrize("program", ["", "  ", "C:\\Windows\\notepad.exe", "a/b", "*"])
def test_a_session_needs_one_named_program(program: str) -> None:
    with pytest.raises(ComputerUseError, match="program"):
        session(Recorder(), program)


def test_before_the_first_action_another_window_only_pauses() -> None:
    rec = Recorder(front=PAINT, under_cursor=PAINT)
    computer = session(rec)

    for action in (lambda: computer.keys("tab"), lambda: computer.pointer("click")):
        with pytest.raises(ComputerUseError, match="notepad.exe"):
            action()

    assert rec.events == [] and computer.active
    rec.front = rec.under_cursor = EDITOR
    computer.keys("tab")
    assert rec.events


@pytest.mark.parametrize("window", [PAINT, MAIL, (4242, "Nox", "Qt6"), (999, "?", "X")])
@pytest.mark.parametrize("action", ["keys", "pointer"])
def test_a_window_switch_ends_the_session(window: tuple[Any, ...], action: str) -> None:
    rec = Recorder()
    computer = session(rec)
    computer.keys("tab")
    sent = list(rec.events)
    rec.front = rec.under_cursor = window

    with pytest.raises(ComputerUseError):
        computer.keys("tab") if action == "keys" else computer.pointer("click")

    assert rec.events == sent and not computer.active
    rec.front = rec.under_cursor = EDITOR  # switching back does not bring the session back
    with pytest.raises(ComputerUseError, match="no computer-use session"):
        computer.keys("tab")


def test_a_switch_in_the_middle_of_a_click_ends_the_session() -> None:
    rec = Recorder()
    computer = session(rec)
    rec.after_event = lambda: setattr(rec, "front", PAINT)

    with pytest.raises(ComputerUseError):
        computer.pointer("click")

    assert len(rec.events) == 1 and not computer.active


def test_a_switch_in_the_middle_of_a_combination_sends_no_further_key() -> None:
    rec = Recorder()
    computer = session(rec)
    rec.after_event = lambda: setattr(rec, "front", PAINT)

    with pytest.raises(ComputerUseError):
        computer.keys("ctrl+s")

    assert KEYS["s"] not in [event[1] for event in rec.events]
    assert not computer.active


@pytest.mark.parametrize("where", ["at_target", "under_cursor"])
def test_the_pointer_stays_in_the_bound_program(where: str) -> None:
    rec = Recorder()
    computer = session(rec)
    setattr(rec, where, PAINT)

    with pytest.raises(ComputerUseError, match="notepad.exe"):
        if where == "at_target":
            computer.pointer("click", 10, 10)
        else:
            computer.pointer("click")

    assert rec.events == []


def test_the_dry_run_has_no_program_to_compare() -> None:
    sender = DryRunSender()
    computer = session(sender)
    computer.keys("tab")
    computer.pointer("click", 10, 10)
    assert sender.events


async def test_the_tool_asks_for_the_program_and_shows_it_in_the_dialog() -> None:
    rec, revoked = Recorder(), []
    registry = ToolRegistry()
    register_computer_tools(
        registry,
        make(rec),
        lambda: ComputerUseConfig(enabled=True),
        grant=lambda _minutes: "grant-1",
        revoke=revoked.append,
    )
    start = registry.get("computer.session_start")
    keys = registry.get("computer.keys")
    assert start is not None and keys is not None and start.targets is not None

    with pytest.raises(ValidationError, match="program"):
        start.input_model.model_validate({"purpose": "Liste ordnen"})
    arguments = {"purpose": "Liste ordnen", "program": "notepad.exe"}
    assert start.targets(arguments) == "notepad.exe: Liste ordnen"

    assert (await start.handler(arguments))["ok"]
    assert (await keys.handler({"combo": "tab"}))["ok"]
    rec.front = PAINT
    refused = await keys.handler({"combo": "tab"})
    assert refused["ok"] is False and "ended" in refused["error"]
    assert revoked == ["grant-1"]
