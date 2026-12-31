"""Screen control works on the first (primary) monitor only. Fakes only: no input, no picture."""

from __future__ import annotations

import sys
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from nox.desktop.computer_use import ComputerUse, ComputerUseError, Win32Sender
from nox.desktop.tools import register_desktop_tools
from nox.desktop.win32 import WindowInfo
from nox.hands import senses as senses_mod
from nox.tools.registry import ToolRegistry

LEFT = {"left": -1920, "top": 0, "width": 1920, "height": 1080}
MAIN = {"left": 0, "top": 0, "width": 2560, "height": 1440}
EVERYTHING = {"left": -1920, "top": 0, "width": 4480, "height": 1440}


class Fake:
    """A sender whose pointer follows the move events, like the real one."""

    def __init__(self) -> None:
        self.events: list[tuple[Any, ...]] = []
        self.position = (500, 500)
        self.on_primary = True
        self.stuck = False

    def screen(self) -> tuple[int, int, int, int]:
        return (0, 0, 2560, 1440)

    def window_at(self, x: int, y: int) -> tuple[int, str]:
        return (100, "Editor")

    def foreground(self) -> tuple[int, str]:
        return (100, "Editor")

    def front_on_primary(self) -> bool:
        return self.on_primary

    def cursor(self) -> tuple[int, int]:
        return self.position

    def stop_pressed(self) -> bool:
        return False

    def mouse(self, dx: int, dy: int, flags: int, data: int = 0) -> None:
        self.events.append(("mouse", dx, dy, flags))
        if flags & 0x8000 and not self.stuck:
            self.position = (round(dx * 2559 / 65535), round(dy * 1439 / 65535))

    def key(self, vk: int, *, up: bool) -> None:
        self.events.append(("key", vk, up))


def make(sender: Any, **kwargs: Any) -> ComputerUse:
    computer = ComputerUse(
        enabled=lambda: True,
        game_running=lambda: False,
        game_in_foreground=lambda: False,
        nox_pids=lambda: {4242},
        sender=lambda: sender,
        audit=lambda *_a: None,
        process_name=lambda _pid: "editor.exe",
        runs_shell=lambda _pid: False,
        **kwargs,
    )
    computer.start_session(minutes=5, max_actions=10, program="editor")
    return computer


@pytest.mark.parametrize("point", [(-10, 100), (2600, 100), (100, 1500)])
def test_a_point_beyond_the_primary_monitor_gets_nothing(point: tuple[int, int]) -> None:
    sender = Fake()
    with pytest.raises(ComputerUseError, match="primary"):
        make(sender).pointer("click", *point)
    assert sender.events == []


def test_a_pointer_resting_on_another_monitor_is_not_clicked() -> None:
    sender = Fake()
    sender.position = (-300, 200)
    with pytest.raises(ComputerUseError, match="primary"):
        make(sender).pointer("click")
    assert sender.events == []


def test_no_key_goes_to_a_front_window_on_another_monitor() -> None:
    sender = Fake()
    sender.on_primary = False
    computer = make(sender)
    for action in (lambda: computer.keys("tab"), lambda: computer.pointer("scroll", amount=1)):
        with pytest.raises(ComputerUseError, match="primary"):
            action()
    assert sender.events == []


def test_a_pointer_that_does_not_arrive_is_moved_once_more_and_nothing_is_clicked() -> None:
    sender = Fake()
    sender.stuck = True
    with pytest.raises(ComputerUseError, match="did not get"):
        make(sender).pointer("click", 40, 40)
    assert [flags & 0x8000 for _, _, _, flags in sender.events] == [0x8000, 0x8000]


def test_a_pointer_that_arrives_is_clicked_once() -> None:
    sender = Fake()
    make(sender).pointer("click", 1234, 567)
    assert sender.position == (1234, 567)
    assert [flags for _, _, _, flags in sender.events][1:] == [0x0002, 0x0004]


class _Metrics:
    """`GetSystemMetrics` of a desk with a second monitor left of the primary one."""

    values = {0: 2560, 1: 1440, 76: -1920, 77: 0, 78: 4480, 79: 1440}

    def GetSystemMetrics(self, index: int) -> int:  # noqa: N802 - the Win32 name
        return self.values[index]


def test_the_real_sender_measures_the_primary_monitor() -> None:
    sender = object.__new__(Win32Sender)
    sender._user32 = _Metrics()
    assert sender.screen() == (0, 0, 2560, 1440)


def test_typing_into_a_window_on_another_monitor_is_refused() -> None:
    computer = make(Fake(), on_primary=lambda handle: handle != 7)
    refusal = computer.typing_refusal(100, "Editor", 7)
    assert refusal is not None and "primary" in refusal


async def test_a_window_on_another_monitor_is_not_even_brought_to_the_front() -> None:
    focused: list[int] = []
    probe = SimpleNamespace(
        windows=lambda: [WindowInfo(7, "Editor", "editor.exe", 100, False)],
        focus=lambda handle: focused.append(handle) or True,
        minimize=bool,
        restore=bool,
        close=bool,
    )
    registry = ToolRegistry()
    computer = make(Fake(), on_primary=lambda _handle: False, window_class=lambda _h: "Notepad")
    register_desktop_tools(registry, probe, set, input_guard=computer)  # type: ignore[arg-type]
    spec = registry.get("desktop.type_text")
    assert spec is not None
    answer = await spec.handler({"handle": 7, "text": "hallo"})
    assert answer["ok"] is False and "primary" in answer["error"] and focused == []


# ---- pictures ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("monitors", "expected"),
    [
        # Windows lists monitors in its own order; the first one listed need not be primary.
        ([EVERYTHING, LEFT, MAIN], MAIN),
        ([EVERYTHING, LEFT, {**MAIN, "left": 10, "is_primary": True}], {**MAIN, "left": 10}),
        ([MAIN, MAIN], MAIN),
        ([MAIN], MAIN),
    ],
)
def test_the_primary_monitor_is_chosen(
    monitors: list[dict[str, Any]], expected: dict[str, Any]
) -> None:
    chosen = senses_mod.primary_monitor(monitors)
    assert {key: chosen[key] for key in expected} == expected


def fake_mss(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """A `mss` with the second monitor listed first; records which area was grabbed."""
    grabbed: list[dict[str, Any]] = []

    class Grabber:
        monitors = [EVERYTHING, LEFT, MAIN]

        def __enter__(self) -> Grabber:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

        def grab(self, monitor: dict[str, Any]) -> Any:
            grabbed.append(monitor)
            return SimpleNamespace(rgb=bytes(4 * 2 * 3), size=(4, 2))

    package = ModuleType("mss")
    tools = ModuleType("mss.tools")

    def to_png(_rgb: bytes, _size: tuple[int, int], output: str | None = None) -> bytes:
        return b"\x89PNG"

    package.mss = Grabber  # type: ignore[attr-defined]
    package.tools = tools  # type: ignore[attr-defined]
    tools.to_png = to_png  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "mss", package)
    monkeypatch.setitem(sys.modules, "mss.tools", tools)
    monkeypatch.setattr(senses_mod, "screen_support", lambda: None)
    monkeypatch.setattr(senses_mod, "visible_windows", list)
    return grabbed


async def test_the_screenshot_is_of_the_primary_monitor(monkeypatch: pytest.MonkeyPatch) -> None:
    grabbed = fake_mss(monkeypatch)
    await senses_mod.grab_screen()
    assert grabbed == [MAIN]


def test_the_creative_screenshot_is_of_the_primary_monitor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    from nox.creative.screenshot import CreativeScreenshotService

    grabbed = fake_mss(monkeypatch)
    paths = SimpleNamespace(runtime_dir=tmp_path)
    core = SimpleNamespace(config=SimpleNamespace(paths=paths))
    capturer = object.__new__(CreativeScreenshotService)
    capturer._core = core  # type: ignore[assignment]
    capturer._capture("editor")
    assert grabbed == [MAIN]
