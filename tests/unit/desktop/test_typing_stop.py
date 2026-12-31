"""Long typing can be stopped: it goes out in small blocks, and before each one the stop hotkey,
the kill switch, a game, the focus and the target window are looked at again.

Fakes only: `user32` is replaced, so no keystroke ever reaches Windows."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest

from nox.core.config.hands import ComputerUseConfig
from nox.desktop import keyboard
from nox.desktop.computer_tools import register_computer_tools
from nox.desktop.computer_use import (
    CONFIRMATION_QUIET_S,
    ComputerUse,
    ComputerUseError,
    DryRunSender,
)
from nox.desktop.tools import register_desktop_tools
from nox.desktop.win32 import WindowInfo
from nox.tools.registry import ToolRegistry

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Win32 input structures")

EDITOR = WindowInfo(
    handle=23, title="liste.txt - Editor", process_name="notepad.exe", pid=200, minimized=False
)
TEXT = "abcdefghij" * 100


@dataclass
class FakeUser32:
    """Records every `SendInput` block; nothing leaves the process."""

    front: int = EDITOR.handle
    blocks: list[str] = field(default_factory=list)
    sent_at: list[float] = field(default_factory=list)
    #: Called after each block, with the number of blocks sent so far.
    after: Callable[[int], None] = lambda _count: None

    def GetForegroundWindow(self) -> int:  # noqa: N802
        return self.front

    def SendInput(self, count: int, array: Any, _size: int) -> int:  # noqa: N802
        block = ""
        for index in range(count):
            ki = array[index].union.ki
            if ki.dwFlags & keyboard.KEYEVENTF_KEYUP:
                continue
            block += "\r" if ki.wVk == keyboard.VK_RETURN else chr(ki.wScan)
        self.blocks.append(block)
        self.sent_at.append(asyncio.get_running_loop().time())
        self.after(len(self.blocks))
        return count

    @property
    def typed(self) -> str:
        return "".join(self.blocks)


class Probe:
    window: WindowInfo = EDITOR

    def windows(self) -> list[WindowInfo]:
        return [self.window]

    def focus(self, handle: int) -> bool:
        return True

    def minimize(self, handle: int) -> bool:
        return True

    def restore(self, handle: int) -> bool:
        return True

    def close(self, handle: int) -> bool:
        return True


@dataclass
class World:
    stop: bool = False
    killed: bool = False
    game: bool = False
    games: set[int] = field(default_factory=set)
    pending: bool = False
    default: str | None = None
    now: float = 1000.0


@dataclass
class Rig:
    handler: Any
    computer: ComputerUse
    user32: FakeUser32
    world: World
    probe: Probe

    async def type(self, text: str = TEXT, **extra: Any) -> dict[str, Any]:
        return await self.handler({"handle": EDITOR.handle, "text": text, **extra})


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch) -> Rig:
    user32 = FakeUser32()
    monkeypatch.setattr("ctypes.windll", SimpleNamespace(user32=user32))
    world = World()

    def no_sender() -> Any:
        raise AssertionError("typing must not create a computer-use sender")

    computer = ComputerUse(
        enabled=lambda: True,
        game_running=lambda: world.game,
        game_in_foreground=lambda: False,
        nox_pids=set,
        sender=no_sender,
        audit=lambda *_a: None,
        clock=lambda: world.now,
        confirmation_pending=lambda: world.pending,
        process_name=lambda _pid: "notepad.exe",
        window_class=lambda _handle: "Notepad",
        focused_button=lambda: None,
        default_button=lambda: world.default,
        runs_shell=lambda _pid: False,
        on_primary=lambda _handle: True,
        stop_pressed=lambda: world.stop,
        stopped=lambda: world.killed,
    )
    registry = ToolRegistry()
    probe = Probe()
    register_desktop_tools(registry, probe, lambda: world.games, input_guard=computer)
    spec = registry.get("desktop.type_text")
    assert spec is not None
    return Rig(spec.handler, computer, user32, world, probe)


async def test_a_long_text_goes_out_in_small_blocks_and_arrives_whole(rig: Rig) -> None:
    answer = await rig.type(press_enter=True)

    assert answer["ok"] is True and answer["characters"] == len(TEXT)
    assert rig.user32.typed == TEXT + "\r"
    assert max(len(block) for block in rig.user32.blocks) <= keyboard.CHUNK_CHARS + 1


@pytest.mark.parametrize(
    "interrupt",
    [
        lambda rig: setattr(rig.world, "stop", True),
        lambda rig: setattr(rig.world, "killed", True),
        lambda rig: rig.computer.halt(),
        lambda rig: setattr(rig.world, "game", True),
        lambda rig: setattr(rig.world, "games", {4}),
        lambda rig: setattr(rig.world, "pending", True),
        lambda rig: setattr(rig.user32, "front", 99),
    ],
    ids=["stop-hotkey", "kill-switch", "stop", "game-guard", "game-list", "confirmation", "focus"],
)
async def test_nothing_more_is_typed_once_something_says_stop(
    rig: Rig, interrupt: Callable[[Rig], None]
) -> None:
    rig.user32.after = lambda count: interrupt(rig) if count == 2 else None

    answer = await rig.type()

    assert answer["ok"] is False
    assert len(rig.user32.blocks) == 2
    assert answer["characters"] == len(rig.user32.typed) < len(TEXT)


async def test_the_stop_hotkey_takes_effect_in_under_200_ms(rig: Rig) -> None:
    loop = asyncio.get_running_loop()
    pressed: list[float] = []

    def press() -> None:
        rig.world.stop = True
        pressed.append(loop.time())

    loop.call_later(0.05, press)
    answer = await rig.type(TEXT * 2)

    assert answer["ok"] is False and pressed
    assert max(rig.user32.sent_at) - pressed[0] < 0.2


async def test_the_stop_hotkey_also_ends_an_open_session(rig: Rig) -> None:
    rig.computer.start_session(minutes=5, max_actions=5, program="notepad.exe")
    rig.user32.after = lambda _count: setattr(rig.world, "stop", True)

    await rig.type()

    assert rig.computer.active is False


async def test_a_stop_key_that_cannot_be_read_types_nothing(rig: Rig) -> None:
    def broken() -> bool:
        raise OSError("no key state")

    rig.computer._stop_pressed = broken

    assert (await rig.type())["ok"] is False
    assert rig.user32.blocks == []


async def test_cancelling_the_call_stops_the_typing_and_frees_the_keyboard(rig: Rig) -> None:
    task = asyncio.create_task(rig.type())
    rig.user32.after = lambda count: task.cancel() if count == 2 else None

    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.05)

    assert len(rig.user32.blocks) == 2
    assert (await rig.type("weiter"))["ok"] is True


async def test_a_time_limit_stops_the_typing(rig: Rig) -> None:
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(rig.type(TEXT * 2), 0.05)
    sent = len(rig.user32.blocks)
    await asyncio.sleep(0.1)

    assert len(rig.user32.blocks) == sent
    assert len(rig.user32.typed) < len(TEXT) * 2


async def test_only_one_text_is_typed_at_a_time(rig: Rig) -> None:
    first, second = await asyncio.gather(rig.type(), rig.type("XYZ"))

    assert first["ok"] is True and second["ok"] is False
    assert "already typing" in second["error"]
    assert rig.user32.typed == TEXT


async def test_computer_use_waits_until_the_typing_is_done(rig: Rig) -> None:
    rig.computer.start_session(minutes=5, max_actions=5, program="notepad.exe")
    rig.computer._make_sender = DryRunSender
    refusals: list[str] = []

    def act(count: int) -> None:
        if count != 1:
            return
        for action in (lambda: rig.computer.keys("tab"), lambda: rig.computer.pointer("click")):
            with pytest.raises(ComputerUseError, match="typing") as refused:
                action()
            refusals.append(str(refused.value))

    rig.user32.after = act
    assert (await rig.type())["ok"] is True
    assert len(refusals) == 2


async def test_no_confirmation_counts_while_a_long_text_is_typed(rig: Rig) -> None:
    locked: list[bool] = []

    def later(_count: int) -> None:
        locked.append(rig.computer.blocks_confirmation())
        rig.world.now += CONFIRMATION_QUIET_S + 1.0

    rig.user32.after = later
    await rig.type()

    assert locked and all(locked)


async def test_a_default_button_that_appears_meanwhile_gets_no_enter(rig: Rig) -> None:
    rig.user32.after = lambda count: (
        setattr(rig.world, "default", "&Senden") if count == 1 else None
    )

    answer = await rig.type(press_enter=True)

    assert answer["ok"] is False and "yourself" in answer["error"]
    assert "\r" not in rig.user32.typed


async def test_ending_computer_use_from_outside_stops_the_typing_too(rig: Rig) -> None:
    # The kill switch, a stop on a node and switching it off all call this `end`.
    end = register_computer_tools(
        ToolRegistry(),
        rig.computer,
        lambda: ComputerUseConfig(enabled=True),
        grant=lambda _minutes: "grant",
        revoke=lambda _grant: None,
    )
    rig.user32.after = lambda count: end("kill switch") if count == 2 else None

    answer = await rig.type()

    assert answer["ok"] is False and len(rig.user32.blocks) == 2


def retitle(rig: Rig, title: Callable[[str], str], **other: Any) -> None:
    """After each block the window is titled from what has been typed so far."""

    def after(_count: int) -> None:
        rig.probe.window = EDITOR._replace(title=title(rig.user32.typed), **other)

    rig.user32.after = after


@pytest.mark.parametrize(
    ("first_line", "title"),
    [
        ("Meine Bank und das Depot", lambda typed: f"*{typed.splitlines()[0]} - Editor"),
        ("Nox soll das Passwort nie sehen", lambda typed: f"{typed.splitlines()[0]} - Editor"),
        ("Kasse machen am Freitag im Verein", lambda typed: f"{typed[:22]}\u2026 - Editor"),
    ],
)
async def test_a_title_made_from_the_typed_text_does_not_stop_the_typing(
    rig: Rig, first_line: str, title: Callable[[str], str]
) -> None:
    text = first_line + "\n" + TEXT[:200]
    retitle(rig, title)

    answer = await rig.type(text)

    assert answer["ok"] is True and rig.user32.typed == text


@pytest.mark.parametrize(
    "title",
    ["Online-Banking - Editor", "Posteingang - Mail", "Kasse - Beispielshop", "Nox - Editor"],
)
async def test_a_title_that_did_not_come_from_the_text_is_still_judged(
    rig: Rig, title: str
) -> None:
    retitle(rig, lambda _typed: title)

    answer = await rig.type()

    assert answer["ok"] is False and len(rig.user32.blocks) == 1


async def test_a_window_that_changes_its_process_gets_nothing_more(rig: Rig) -> None:
    retitle(rig, lambda _typed: EDITOR.title, pid=999)

    answer = await rig.type()

    assert answer["ok"] is False and len(rig.user32.blocks) == 1


async def test_a_protected_program_is_still_refused_whatever_the_title_says(rig: Rig) -> None:
    def after(_count: int) -> None:
        rig.computer._process_name = lambda _pid: "keepassxc.exe"

    rig.user32.after = after

    answer = await rig.type()

    assert answer["ok"] is False and "privacy zone" in answer["error"]
    assert len(rig.user32.blocks) == 1
