"""A computer-use session is for the program it named: nothing goes into another one, and a
switch after the first action ends it. Fakes only - no real mouse or keyboard event is sent."""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from nox.core.config.hands import ComputerUseConfig
from nox.desktop.computer_tools import register_computer_tools
from nox.desktop.computer_use import (
    KEYS,
    ComputerUse,
    ComputerUseError,
    DryRunSender,
    Win32Sender,
)
from nox.desktop.win32 import RealWindowProbe
from nox.tools.registry import ToolRegistry

EDITOR = (100, "liste.txt - Editor", "Notepad")
PAINT = (200, "Unbenannt - Paint", "MSPaintApp")
MAIL = (300, "Posteingang - Mail", "Chrome_WidgetWin_1")
PROCESSES = {100: "Notepad.exe", 200: "mspaint.exe", 300: "chrome.exe"}
FRAME_HOST, CALCULATOR = 50, 60


@dataclass
class Recorder:
    front: tuple[Any, ...] = EDITOR
    under_cursor: tuple[Any, ...] = EDITOR
    at_target: tuple[Any, ...] = EDITOR
    events: list[tuple[Any, ...]] = field(default_factory=list)
    after_event: Any = None
    stop: bool = False

    def screen(self) -> tuple[int, int, int, int]:
        return (0, 0, 1920, 1080)

    def window_at(self, x: int, y: int) -> tuple[Any, ...]:
        return self.under_cursor if (x, y) == (500, 500) else self.at_target

    def foreground(self) -> tuple[Any, ...]:
        return self.front

    def cursor(self) -> tuple[int, int]:
        return (500, 500)

    def stop_pressed(self) -> bool:
        return self.stop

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

    assert [event[1] for event in rec.events] == [0x0002, 0x0004] and not computer.active


@pytest.mark.parametrize(("action", "down", "up"), [("click", 2, 4), ("right_click", 8, 16)])
@pytest.mark.parametrize("cause", ["stop", "switched off", "zone"])
def test_a_pressed_button_is_released_when_the_action_is_cut_short(
    action: str, down: int, up: int, cause: str
) -> None:
    rec = Recorder()
    enabled = [True]
    computer = make(rec)
    computer._enabled = lambda: enabled[0]
    computer.start_session(minutes=5, max_actions=50, program="notepad.exe")

    def cut() -> None:
        if cause == "stop":
            rec.stop = True
        elif cause == "switched off":
            enabled[0] = False
        else:
            rec.under_cursor = MAIL

    rec.after_event = cut
    with pytest.raises(ComputerUseError):
        computer.pointer(action)  # type: ignore[arg-type]

    assert [event[1] for event in rec.events] == [down, up]


@pytest.mark.parametrize("where", ["running", "in front"])
def test_a_pressed_button_is_not_released_into_a_game(where: str) -> None:
    rec = Recorder()
    game = [False]
    computer = make(rec)
    if where == "running":
        computer._game_running = lambda: game[0]
    else:
        computer._game_in_foreground = lambda: game[0]
    computer.start_session(minutes=5, max_actions=50, program="notepad.exe")
    rec.after_event = lambda: game.__setitem__(0, True)

    with pytest.raises(ComputerUseError):
        computer.pointer("click")

    assert [event[1] for event in rec.events] == [2] and not computer.active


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


@pytest.mark.parametrize("program", ["ApplicationFrameHost", "applicationframehost.exe"])
def test_the_windows_frame_host_is_no_program_to_bind_to(program: str) -> None:
    with pytest.raises(ComputerUseError, match="app itself"):
        session(Recorder(), program)


class FrameUser32:
    """A store app's window: owned by the frame host, the app's own window inside; reads only."""

    def __init__(self, child: int) -> None:
        self.child = child

    def GetForegroundWindow(self) -> int:  # noqa: N802
        return 1

    def GetAncestor(self, handle: int, _flag: int) -> int:  # noqa: N802
        return handle

    def FindWindowExW(self, _parent: int, after: int, klass: str, _title: Any) -> int:  # noqa: N802
        assert klass == "Windows.UI.Core.CoreWindow"
        return 0 if after else self.child

    def GetWindowThreadProcessId(self, handle: int, pid: Any) -> int:  # noqa: N802
        pid._obj.value = FRAME_HOST if handle == 1 else CALCULATOR
        return 1

    def GetWindowTextW(self, _handle: int, buffer: Any, _size: int) -> int:  # noqa: N802
        buffer.value = "Rechner"
        return 7

    def GetClassNameW(self, _handle: int, buffer: Any, _size: int) -> int:  # noqa: N802
        buffer.value = "ApplicationFrameWindow"
        return 22


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 types")
@pytest.mark.parametrize(("child", "pid"), [(2, CALCULATOR), (0, FRAME_HOST)])
def test_a_store_app_counts_as_its_own_process(
    monkeypatch: pytest.MonkeyPatch, child: int, pid: int
) -> None:
    monkeypatch.setattr("ctypes.windll", SimpleNamespace(user32=FrameUser32(child)))
    names = {FRAME_HOST: "ApplicationFrameHost.exe", CALCULATOR: "CalculatorApp.exe"}
    monkeypatch.setattr("nox.desktop.computer_use._process_name", names.__getitem__)

    assert Win32Sender([]).foreground()[0] == pid


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 types")
def test_typing_judges_a_store_app_by_its_own_process(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ctypes.windll", SimpleNamespace(user32=FrameUser32(2)))
    names = {FRAME_HOST: "ApplicationFrameHost.exe", CALCULATOR: "whatsapp.exe"}
    computer = make(Recorder(), window_class=lambda _h: "ApplicationFrameWindow", on_primary=bool)
    computer._process_name = lambda pid: names[pid]

    assert "privacy zone" in (computer.typing_refusal(FRAME_HOST, "Rechner", 1) or "")


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 types")
def test_the_window_list_names_the_store_app_not_its_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class ListedUser32(FrameUser32):
        def EnumWindows(self, collect: Any, param: Any) -> None:  # noqa: N802
            collect(1, None)

        def IsWindowVisible(self, _handle: int) -> bool:  # noqa: N802
            return True

        def GetWindowTextLengthW(self, _handle: int) -> int:  # noqa: N802
            return 7

        def IsIconic(self, _handle: int) -> bool:  # noqa: N802
            return False

    monkeypatch.setattr("ctypes.windll", SimpleNamespace(user32=ListedUser32(2)))
    names = {FRAME_HOST: "ApplicationFrameHost.exe", CALCULATOR: "CalculatorApp.exe"}
    monkeypatch.setattr("nox.desktop.win32._process_name", names.__getitem__)

    (window,) = RealWindowProbe().windows()

    assert (window.pid, window.process_name) == (CALCULATOR, "CalculatorApp.exe")


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 types")
def test_nothing_is_typed_into_a_front_frame_whose_app_cannot_be_told(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("ctypes.windll", SimpleNamespace(user32=FrameUser32(0)))
    computer = make(Recorder(), window_class=lambda _h: "ApplicationFrameWindow", on_primary=bool)
    computer._process_name = lambda _pid: "ApplicationFrameHost.exe"

    refusal = computer.typing_refusal(FRAME_HOST, "Rechner", 1, in_front=True)

    assert "which app" in (refusal or "")
