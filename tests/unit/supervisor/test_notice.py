"""The native notice of the supervisor (BEF-kern-K034, K035): a dead core without a window, or a
window that stays gone, is said - and no stop ever waits for the box."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from nox.supervisor import main as supervisor_main
from nox.supervisor import notice as notice_module
from nox.supervisor.main import Supervisor, SupervisorState
from tests.unit.supervisor.test_supervisor import settings

GONE = SimpleNamespace(alive=lambda: False, proc=SimpleNamespace(returncode=1), pid=0)


class Box:
    """Stands in for the message box: records what was said; `answer` is the button."""

    def __init__(self, answer: bool = False) -> None:
        self.said: list[str] = []
        self.answer = answer
        self.closed = threading.Event()
        self.closed.set()

    def __call__(self, kind: str) -> bool:
        self.said.append(kind)
        self.closed.wait(10)
        return self.answer


@pytest.fixture
async def make(tmp_path: Path) -> AsyncIterator[Callable[..., Supervisor]]:
    created: list[Supervisor] = []

    def factory(box: Box, **overrides: object) -> Supervisor:
        sup = Supervisor(settings(tmp_path, **overrides), notice=box)
        created.append(sup)
        return sup

    yield factory
    for sup in created:
        await sup.stop()


async def _until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(5):
        while not condition():  # noqa: ASYNC110 - a thread sets it
            await asyncio.sleep(0.01)


def _children(sup: Supervisor, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    spawned: list[str] = []

    def spawn(name: str, _command: list[str], **_kwargs: object) -> object:
        spawned.append(name)
        return GONE

    monkeypatch.setattr(sup, "_spawn", spawn)
    return spawned


async def test_a_core_that_is_given_up_without_a_window_is_said_once(
    make: Callable[..., Supervisor], monkeypatch: pytest.MonkeyPatch
) -> None:
    box = Box()
    sup = make(box, restart_limit=0)
    _children(sup, monkeypatch)

    await sup._restart_core(reason="core exited", hard=True)

    assert sup.state == SupervisorState.SAFE_MODE
    await _until(lambda: box.said == ["core"])


async def test_a_kill_switch_is_not_reported_as_a_failure(
    make: Callable[..., Supervisor], monkeypatch: pytest.MonkeyPatch
) -> None:
    box = Box()
    sup = make(box)
    _children(sup, monkeypatch)
    sup._state = SupervisorState.RUNNING

    await sup.kill_switch(by="hotkey")
    await asyncio.sleep(0.05)

    assert box.said == []


async def test_a_window_that_stays_gone_can_be_started_again_from_the_notice(
    make: Callable[..., Supervisor], monkeypatch: pytest.MonkeyPatch
) -> None:
    box = Box(answer=True)
    box.closed.clear()
    sup = make(box, shell_command=["shell"], restart_limit=1)
    spawned = _children(sup, monkeypatch)
    sup._shell = cast("Any", GONE)
    sup._state = SupervisorState.SAFE_MODE

    for _ in range(4):
        await sup._tick()
    await _until(lambda: box.said == ["shell"])
    assert spawned == ["shell"]  # nothing more while the question is open

    box.closed.set()
    await _until(lambda: spawned == ["shell", "shell"])
    assert sup.status().shell_gave_up is False


async def test_a_window_that_cannot_be_started_at_all_is_said(
    make: Callable[..., Supervisor], monkeypatch: pytest.MonkeyPatch
) -> None:
    box = Box()
    sup = make(box, shell_command=["shell"], restart_limit=2)
    monkeypatch.setattr(sup, "_spawn", lambda *_a, **_kw: None)
    sup._shell = cast("Any", GONE)
    sup._state = SupervisorState.SAFE_MODE

    for _ in range(3):
        await sup._tick()

    await _until(lambda: box.said == ["shell"])
    assert sup.status().shell_gave_up is True


async def test_an_open_notice_delays_no_stop_and_answering_late_starts_nothing(
    make: Callable[..., Supervisor], monkeypatch: pytest.MonkeyPatch
) -> None:
    box = Box(answer=True)
    box.closed.clear()
    sup = make(box, shell_command=["shell"], restart_limit=0)
    spawned = _children(sup, monkeypatch)
    sup._shell = cast("Any", GONE)
    sup._state = SupervisorState.SAFE_MODE
    await sup._tick()
    await _until(lambda: box.said == ["shell"])

    async with asyncio.timeout(1):  # both come back while the box is still open
        await sup.kill_switch(by="hotkey")
        await sup.graceful_stop(by="shell")

    spawned.clear()  # the kill switch itself shows the safe mode in a window
    box.closed.set()
    await asyncio.sleep(0.1)
    assert spawned == []


def test_the_entry_point_hands_the_supervisor_the_native_notice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    given: dict[str, Any] = {}

    class Recorded:
        def __init__(self, _settings: object, **kwargs: Any) -> None:
            given.update(kwargs)

        async def run(self) -> None:
            return None

    monkeypatch.setattr(supervisor_main, "Supervisor", Recorded)
    monkeypatch.setattr(supervisor_main, "configure_logging", lambda *_a, **_kw: None)
    monkeypatch.setattr(supervisor_main, "shutdown_logging", lambda: None)

    assert supervisor_main.main() == 0
    assert callable(given["notice"])


@pytest.mark.parametrize(
    ("kind", "button", "restart"), [("shell", 4, True), ("shell", 2, False), ("core", 1, False)]
)
def test_the_windows_box_offers_a_restart_only_for_the_window(
    monkeypatch: pytest.MonkeyPatch, kind: str, button: int, restart: bool
) -> None:
    shown: list[tuple[str, int]] = []

    def box(text: str, flags: int) -> int:
        shown.append((text, flags))
        return button

    monkeypatch.setattr(notice_module.sys, "platform", "win32")
    monkeypatch.setattr(notice_module, "_message_box", box)

    assert notice_module.native_notice(kind, german=True) is restart
    ((text, flags),) = shown
    assert "Nox" in text
    assert (flags & 0xF) == (5 if kind == "shell" else 0)  # retry/cancel, or only OK


async def test_a_restart_from_the_notice_that_cannot_start_the_window_says_so_again(
    make: Callable[..., Supervisor], monkeypatch: pytest.MonkeyPatch
) -> None:
    box = Box()
    sup = make(box, shell_command=["shell"])
    monkeypatch.setattr(sup, "_spawn", lambda *_a, **_kw: None)
    sup._state = SupervisorState.SAFE_MODE

    assert await sup.restart_shell() is False

    assert sup.status().shell_gave_up is True
    await _until(lambda: box.said == ["shell"])
