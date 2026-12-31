"""Every computer step is checked for its effect. Fake sender, fake pictures, no real screen."""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel

from nox.core.config import NoxConfig
from nox.core.config.hands import ComputerUseConfig
from nox.core.state import PrivacyMode
from nox.desktop import install as install_mod
from nox.desktop.computer_tools import register_computer_tools
from nox.desktop.computer_use import ComputerUse
from nox.desktop.effect import Frame, LookUnavailable, StepCheck, Steps
from nox.desktop.game_guard import GameGuard
from nox.desktop.tools import register_desktop_tools
from nox.desktop.win32 import WindowInfo
from nox.hands import senses as senses_mod
from nox.security.model import Decision, Risk
from nox.shell.logic import screen_check_line
from nox.tools.registry import ToolRegistry, ToolSpec

WIDTH, HEIGHT = 320, 192


def frame(seed: int = 0) -> Frame:
    rgb = bytearray(WIDTH * HEIGHT * 3)
    rgb[: seed * 300] = b"\xff" * (seed * 300)
    return Frame(bytes(rgb), WIDTH, HEIGHT)


@dataclass
class Desk:
    """The made-up machine: what was sent, what is on screen, what happens."""

    events: list[tuple[Any, ...]] = field(default_factory=list)
    position: tuple[int, int] = (500, 500)
    seed: int = 0
    #: Whether what is sent shows on screen.
    reacts: bool = False
    looks: int = 0
    stop_key: bool = False
    killed: bool = False
    shown: bool = True
    revoked: list[str] = field(default_factory=list)
    notices: list[tuple[bool, str]] = field(default_factory=list)
    on_look: Any = None
    #: Whether resting the pointer somewhere changes the picture.
    hover: bool = False
    #: Screen pictures the model has looked at.
    seen: int = 0

    def mark(self) -> Any:
        before = self.seen
        return lambda: self.seen > before

    def screen(self) -> tuple[int, int, int, int]:
        return (0, 0, 1920, 1080)

    def window_at(self, x: int, y: int) -> tuple[int, str]:
        return (100, "Editor")

    def foreground(self) -> tuple[int, str]:
        return (100, "Editor")

    def cursor(self) -> tuple[int, int]:
        return self.position

    def stop_pressed(self) -> bool:
        return self.stop_key

    def mouse(self, dx: int, dy: int, flags: int, data: int = 0) -> None:
        self.events.append(("mouse", flags))
        if flags & 0x8000:
            there = (round(dx * 1919 / 65535), round(dy * 1079 / 65535))
            # Hovering shows when the pointer comes somewhere else, not when it stays.
            self.seed += 1 if self.hover and there != self.position else 0
            self.position = there
        elif self.reacts and flags in (0x0004, 0x0010, 0x0800):
            self.seed += 1

    def key(self, vk: int, *, up: bool) -> None:
        self.events.append(("key", vk, up))
        if self.reacts and up:
            self.seed += 1

    async def look(self) -> Frame:
        self.looks += 1
        if self.on_look is not None:
            self.on_look()
        return frame(self.seed)


async def instant(_seconds: float) -> None:
    await asyncio.sleep(0)


class Rig:
    def __init__(self, desk: Desk, *, check: bool = True, **register: Any) -> None:
        self.desk = desk
        self.computer = ComputerUse(
            enabled=lambda: True,
            game_running=lambda: False,
            game_in_foreground=lambda: False,
            nox_pids=lambda: {4242},
            sender=lambda: desk,
            audit=lambda *_a: None,
            notice=lambda active, reason: desk.notices.append((active, reason)),
            process_name=lambda _pid: "editor.exe",
            runs_shell=lambda _pid: False,
            stopped=lambda: desk.killed,
        )
        self.registry = ToolRegistry()
        self.end = register_computer_tools(
            self.registry,
            self.computer,
            lambda: ComputerUseConfig(enabled=True),
            grant=lambda _minutes: "grant-1",
            revoke=desk.revoked.append,
            check=StepCheck(desk.look, sleep=instant) if check else None,
            notice_visible=lambda: desk.shown,
            steps=register.pop("steps", None) or Steps(looks=desk.mark),
            **register,
        )

    async def call(self, name: str, **arguments: Any) -> dict[str, Any]:
        spec = self.registry.get(name)
        assert spec is not None
        return await spec.handler(arguments)

    async def start(self) -> dict[str, Any]:
        return await self.call(
            "computer.session_start", purpose="Notiz schreiben", program="editor"
        )

    async def click(self, x: int = 100, y: int = 100) -> dict[str, Any]:
        return await self.call("computer.pointer", action="click", x=x, y=y)

    def look(self) -> None:
        """The model takes a new picture of the screen and looks at it."""
        self.desk.seen += 1

    def keys_sent(self) -> int:
        return sum(1 for event in self.desk.events if event[0] == "key" and not event[2])

    def clicks(self) -> int:
        return sum(1 for event in self.desk.events if event == ("mouse", 0x0002))


async def session(desk: Desk, **register: Any) -> Rig:
    rig = Rig(desk, **register)
    assert (await rig.start())["ok"]
    return rig


async def test_a_step_with_an_effect_says_so() -> None:
    rig = await session(Desk(reacts=True))
    answer = await rig.click()
    assert answer["ok"] is True and answer["effect"] == "changed"


async def test_a_step_without_an_effect_is_reported_as_failed() -> None:
    rig = await session(Desk())
    answer = await rig.click()
    assert answer["ok"] is False and answer["effect"] == "unchanged" and answer["sent"] is True
    assert rig.clicks() == 1  # Nox never repeats a click on its own


async def test_after_four_useless_steps_the_session_ends() -> None:
    rig = await session(Desk())
    await rig.click()
    for _ in range(3):
        answer = await rig.call("computer.keys", combo="tab")
    assert answer["session_ended"] is True
    assert not rig.computer.active and rig.desk.revoked == ["grant-1"]
    assert (await rig.click(600, 100))["ok"] is False and rig.clicks() == 1


async def test_a_new_session_starts_counting_again() -> None:
    desk = Desk()
    rig = await session(desk)
    await rig.click()
    assert (await rig.start())["ok"]
    assert (await rig.click())["sent"] is True and rig.clicks() == 2


@pytest.mark.parametrize("how", ["stop", "hotkey", "killed"])
async def test_a_stop_during_the_check_ends_it_at_once(how: str) -> None:
    desk = Desk()
    rig = await session(desk)

    def interrupt() -> None:
        if rig.clicks() == 0:
            return
        if how == "stop":
            rig.end("stop")
        elif how == "hotkey":
            desk.stop_key = True
        else:
            desk.killed = True

    desk.on_look = interrupt
    answer = await rig.click()
    assert answer["ok"] is False and answer["effect"] == "unknown" and answer["sent"] is True
    assert desk.looks == 3  # two before the step, the one during which the stop came
    assert not rig.computer.active and desk.revoked == ["grant-1"]
    assert (await rig.click())["ok"] is False and rig.clicks() == 1


async def test_a_stop_before_the_step_sends_nothing() -> None:
    desk = Desk()
    rig = await session(desk)
    desk.on_look = lambda: rig.end("stop")
    answer = await rig.call("computer.keys", combo="tab")
    assert answer["ok"] is False and desk.events == []


async def test_no_picture_is_taken_without_a_session() -> None:
    rig = Rig(Desk())
    assert (await rig.click())["ok"] is False
    assert rig.desk.looks == 0 and rig.desk.events == []


async def test_a_move_is_confirmed_by_the_pointer_itself() -> None:
    rig = await session(Desk())
    answer = await rig.call("computer.pointer", action="move", x=30, y=40)
    assert answer["ok"] is True and answer["effect"] == "arrived" and rig.desk.looks == 0


async def test_a_move_does_not_hide_that_clicks_do_nothing() -> None:
    rig = await session(Desk())
    await rig.click()
    await rig.call("computer.pointer", action="move", x=30, y=40)
    assert (await rig.click())["sent"] is False and rig.clicks() == 1


@pytest.mark.parametrize("combo", ["ctrl+c", "ctrl+s"])
async def test_a_key_with_nothing_to_see_is_not_called_a_failure(combo: str) -> None:
    rig = await session(Desk())
    answer = await rig.call("computer.keys", combo=combo)
    assert answer["ok"] is True and answer["effect"] == "unknown" and rig.desk.looks == 0


async def test_a_cursor_key_that_shows_nothing_is_unknown() -> None:
    rig = await session(Desk())
    answer = await rig.call("computer.keys", combo="down")
    assert answer["ok"] is True and answer["effect"] == "unknown"


async def test_a_key_is_checked_like_a_click() -> None:
    rig = await session(Desk())
    answer = await rig.call("computer.keys", combo="tab")
    assert answer["ok"] is False and answer["effect"] == "unchanged"


async def test_without_a_picture_nox_does_not_claim_success_or_failure() -> None:
    rig = Rig(Desk(), check=False)
    await rig.start()
    answer = await rig.click()
    assert answer["ok"] is True and answer["effect"] == "unknown" and "why" in answer


async def test_a_session_needs_something_that_shows_the_notice() -> None:
    rig = Rig(Desk(shown=False))
    answer = await rig.start()
    assert answer["ok"] is False and "notice" in answer["error"]
    assert not rig.computer.active and rig.desk.notices == []


async def test_a_session_ends_when_the_notice_is_gone() -> None:
    desk = Desk()
    rig = await session(desk)
    desk.shown = False
    answer = await rig.click()
    assert answer["ok"] is False and desk.events == []
    assert not rig.computer.active and desk.revoked == ["grant-1"]


# ---- never advise or allow a blind repeat ------------------------------------------------------


Step = tuple[str, dict[str, Any]]

#: What sets something off: a click, Enter, Space, delete, paste, a typed character.
ACTING: list[Step] = [
    ("computer.pointer", {"action": "click", "x": 100, "y": 100}),
    ("computer.pointer", {"action": "click", "x": 600, "y": 400}),
    ("computer.pointer", {"action": "double_click", "x": 600, "y": 400}),
    ("computer.pointer", {"action": "right_click", "x": 600, "y": 400}),
    ("computer.keys", {"combo": "enter"}),
    ("computer.keys", {"combo": "shift+enter"}),
    ("computer.keys", {"combo": "space"}),
    ("computer.keys", {"combo": "delete"}),
    ("computer.keys", {"combo": "backspace"}),
    ("computer.keys", {"combo": "ctrl+v"}),
    ("computer.keys", {"combo": "shift+insert"}),
    ("computer.keys", {"combo": "a"}),
    # Any other Ctrl or Alt combination and any function key may delete, redo or send.
    ("computer.keys", {"combo": "ctrl+d"}),
    ("computer.keys", {"combo": "ctrl+y"}),
    ("computer.keys", {"combo": "ctrl+z"}),
    ("computer.keys", {"combo": "ctrl+s"}),
    ("computer.keys", {"combo": "ctrl+delete"}),
    ("computer.keys", {"combo": "ctrl+alt+a"}),
    ("computer.keys", {"combo": "alt+f4"}),
    ("computer.keys", {"combo": "f9"}),
    ("computer.keys", {"combo": "shift+f10"}),
]
FREE: list[Step] = [
    ("computer.keys", {"combo": "tab"}),
    ("computer.keys", {"combo": "down"}),
    ("computer.pointer", {"action": "scroll", "amount": -3}),
    ("computer.pointer", {"action": "move", "x": 600, "y": 400}),
    # Only reading.
    ("computer.keys", {"combo": "ctrl+c"}),
    ("computer.keys", {"combo": "ctrl+insert"}),
    ("computer.keys", {"combo": "ctrl+f"}),
]


def _name(step: Step) -> str:
    return "-".join(str(value) for value in step[1].values())


@pytest.mark.parametrize("what", ["click", "enter", "delete", "ctrl+v"])
async def test_nox_never_advises_to_repeat_what_sets_something_off(what: str) -> None:
    rig = await session(Desk())
    answer = await rig.click() if what == "click" else await rig.call("computer.keys", combo=what)
    assert "do not repeat" in answer["error"] and "look at the screen" in answer["error"]
    assert "once more" not in answer["error"]


@pytest.mark.parametrize("step", ACTING, ids=_name)
async def test_after_no_effect_nothing_is_set_off_without_a_look(step: Step) -> None:
    rig = await session(Desk())
    await rig.click()
    sent = len(rig.desk.events)
    name, arguments = step
    answer = await rig.call(name, **arguments)
    assert answer["ok"] is False and answer["sent"] is False and answer["look_first"] is True
    assert len(rig.desk.events) == sent  # not even the pointer moved
    rig.look()
    assert (await rig.call(name, **arguments))["sent"] is True


@pytest.mark.parametrize("first", ["enter", "delete", "ctrl+v", "a", "ctrl+z", "f9"])
async def test_a_key_that_showed_nothing_blocks_the_click_too(first: str) -> None:
    rig = await session(Desk())
    await rig.call("computer.keys", combo=first)
    assert (await rig.click(600, 400))["look_first"] is True and rig.clicks() == 0


@pytest.mark.parametrize("step", FREE, ids=_name)
async def test_moving_around_stays_free(step: Step) -> None:
    rig = await session(Desk())
    await rig.click()
    name, arguments = step
    answer = await rig.call(name, **arguments)
    assert "look_first" not in answer and (answer["ok"] or answer["sent"])


async def test_a_free_step_that_showed_nothing_blocks_nothing() -> None:
    rig = await session(Desk())
    await rig.call("computer.keys", combo="tab")
    assert (await rig.click())["sent"] is True


async def test_a_visible_effect_frees_again() -> None:
    desk = Desk()
    rig = await session(desk)
    await rig.click()
    desk.reacts = True
    assert (await rig.call("computer.keys", combo="tab"))["effect"] == "changed"
    assert (await rig.click())["sent"] is True and rig.clicks() == 2


async def test_every_look_starts_all_counts_again() -> None:
    rig = await session(Desk())
    for _ in range(6):  # more than any count allows without a look in between
        assert (await rig.click())["sent"] is True
        rig.look()
    assert rig.clicks() == 6 and rig.computer.active


# ---- where nothing can be checked ----------------------------------------------------------------


async def unchecked() -> Rig:
    rig = Rig(Desk(), check=False)
    assert (await rig.start())["ok"]
    return rig


@pytest.mark.parametrize("step", [ACTING[0], ACTING[4], ACTING[7], ACTING[9]], ids=_name)
async def test_unchecked_the_same_thing_is_sent_twice_in_a_row_and_no_more(step: Step) -> None:
    rig = await unchecked()
    name, arguments = step
    for _ in range(2):
        assert (await rig.call(name, **arguments))["sent"] is True
    await rig.call("computer.pointer", action="move", x=30, y=40)  # a move changes nothing
    third = await rig.call(name, **arguments)
    assert third["ok"] is False and third["sent"] is False and third["give_up"] is True
    rig.look()
    assert (await rig.call(name, **arguments))["sent"] is True


@pytest.mark.parametrize("between", [FREE[0], FREE[2], ACTING[1], ACTING[4]], ids=_name)
async def test_unchecked_another_step_in_between_keeps_work_going(between: Step) -> None:
    rig = await unchecked()
    for _ in range(4):
        assert (await rig.click())["sent"] is True
        assert (await rig.call(between[0], **between[1]))["sent"] is True


async def test_unchecked_typing_characters_is_not_limited() -> None:
    rig = await unchecked()
    for combo in ("a", "a", "a", "backspace", "backspace", "backspace"):
        assert (await rig.call("computer.keys", combo=combo))["sent"] is True


async def test_unchecked_a_click_without_a_point_counts_where_the_pointer_is() -> None:
    rig = await unchecked()

    async def move(x: int, y: int) -> None:
        await rig.call("computer.pointer", action="move", x=x, y=y)

    async def here() -> bool:
        return bool((await rig.call("computer.pointer", action="click"))["sent"])

    await move(100, 100)
    assert await here() and await here()
    assert (await rig.click(102, 101))["sent"] is False  # the same spot, named
    await move(400, 400)
    assert await here()  # another spot


# ---- the picture before is taken with the pointer in place --------------------------------------


async def test_hovering_is_not_an_effect() -> None:
    rig = await session(Desk(hover=True))
    answer = await rig.click()
    assert answer["effect"] == "unchanged" and rig.clicks() == 1


async def test_a_stop_after_the_pointer_moved_clicks_nothing() -> None:
    desk = Desk()
    rig = await session(desk)
    desk.on_look = lambda: rig.end("stop")
    answer = await rig.click()
    assert answer["ok"] is False and answer["sent"] is False
    assert desk.position == (100, 100) and rig.clicks() == 0


async def test_a_click_here_is_dropped_when_the_pointer_was_moved_meanwhile() -> None:
    desk = Desk()
    rig = await session(desk)

    def hand() -> None:
        desk.position = (800, 600)

    desk.on_look = hand
    answer = await rig.call("computer.pointer", action="click")
    assert answer["ok"] is False and "moved" in answer["error"] and rig.clicks() == 0


# ---- typing --------------------------------------------------------------------------------------


def typing_rig(
    monkeypatch: pytest.MonkeyPatch, desk: Desk, steps: Steps | None = None, *, check: bool = True
) -> Any:
    async def fake_type(text: str, **_kwargs: Any) -> int:
        desk.events.append(("typed", text))
        desk.seed += 1 if desk.reacts else 0
        return len(text)

    monkeypatch.setattr("nox.desktop.tools.type_text", fake_type)
    # Every question about the desktop is answered here: the real ones would read whatever is in
    # front of the machine the test runs on, and refuse everywhere but on Windows.
    computer = ComputerUse(
        enabled=lambda: False,
        game_running=lambda: False,
        game_in_foreground=lambda: False,
        nox_pids=lambda: {4242},
        sender=lambda: desk,
        audit=lambda *_a: None,
        process_name=lambda _pid: "editor.exe",
        window_class=lambda _handle: "Notepad",
        focused_button=lambda: None,
        focus_is_text=lambda: True,
        default_button=lambda: None,
        runs_shell=lambda _pid: False,
        stop_pressed=desk.stop_pressed,
        on_primary=lambda _handle: True,
    )
    probe = SimpleNamespace(
        windows=lambda: [WindowInfo(7, "Editor", "editor.exe", 100, False)],
        focus=lambda _handle: True,
        minimize=bool,
        restore=bool,
        close=bool,
    )
    registry = ToolRegistry()
    register_desktop_tools(
        registry,
        probe,  # type: ignore[arg-type]
        set,
        input_guard=computer,
        check=StepCheck(desk.look, sleep=instant) if check else None,
        steps=steps or Steps(looks=desk.mark),
    )
    spec = registry.get("desktop.type_text")
    assert spec is not None

    def type_it(text: str = "hallo", **more: Any) -> Any:
        return spec.handler({"handle": 7, "text": text, **more})

    return type_it, computer


async def test_typing_is_checked_too(monkeypatch: pytest.MonkeyPatch) -> None:
    desk = Desk(reacts=True)
    type_it, _computer = typing_rig(monkeypatch, desk)
    answer = await type_it()
    assert answer["ok"] is True and answer["effect"] == "changed"
    desk.reacts = False
    answer = await type_it()
    assert answer["ok"] is False and answer["effect"] == "unchanged"
    assert answer["characters"] == 5 and answer["sent"] is True


async def test_a_stop_during_the_check_of_typing_ends_it(monkeypatch: pytest.MonkeyPatch) -> None:
    desk = Desk()
    type_it, computer = typing_rig(monkeypatch, desk)
    desk.on_look = lambda: computer.halt() if ("typed", "hallo") in desk.events else None
    answer = await type_it()
    assert answer["ok"] is False and answer["effect"] == "unknown" and desk.looks == 3


def typed(desk: Desk) -> int:
    return sum(1 for event in desk.events if event[0] == "typed")


async def test_after_a_text_that_showed_nothing_nothing_is_typed_without_a_look(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk = Desk()
    type_it, _computer = typing_rig(monkeypatch, desk)
    assert "do not repeat" in (await type_it())["error"]
    for text in ("hallo", "anders"):
        blocked = await type_it(text)
        assert blocked["sent"] is False and blocked["look_first"] is True
    assert typed(desk) == 1
    desk.seen += 1
    assert (await type_it())["sent"] is True and typed(desk) == 2


async def test_typing_after_an_unchanged_click_needs_a_look(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk = Desk()
    steps = Steps(looks=desk.mark)
    rig = await session(desk, steps=steps)
    type_it, _computer = typing_rig(monkeypatch, desk, steps)
    await rig.click()
    assert (await type_it())["look_first"] is True and typed(desk) == 0


async def test_typing_counts_towards_the_steps_in_a_row(monkeypatch: pytest.MonkeyPatch) -> None:
    desk = Desk()
    steps = Steps(looks=desk.mark)
    rig = await session(desk, steps=steps)
    type_it, _computer = typing_rig(monkeypatch, desk, steps)
    for _ in range(3):
        await rig.call("computer.keys", combo="tab")
    answer = await type_it()
    assert answer["session_ended"] is True and answer["give_up"] is True
    assert not rig.computer.active and desk.revoked == ["grant-1"]


async def test_unchecked_the_same_text_with_enter_is_sent_twice_and_no_more(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk = Desk()
    type_it, _computer = typing_rig(monkeypatch, desk, Steps(looks=desk.mark), check=False)
    for _ in range(4):
        assert (await type_it())["ok"] is True  # without Enter nothing is set off
    for _ in range(2):
        assert (await type_it(press_enter=True))["ok"] is True
    third = await type_it(press_enter=True)
    assert third["sent"] is False and third["give_up"] is True and typed(desk) == 6
    assert (await type_it("anders", press_enter=True))["ok"] is True


async def test_old_typing_failures_are_forgotten(monkeypatch: pytest.MonkeyPatch) -> None:
    desk = Desk()
    now = [0.0]
    type_it, _computer = typing_rig(monkeypatch, desk, Steps(looks=desk.mark, clock=lambda: now[0]))
    await type_it()
    now[0] = 3600.0
    assert (await type_it())["sent"] is True and typed(desk) == 2


@pytest.mark.skipif(sys.platform != "win32", reason="the desktop tools are Windows only")
def test_computer_use_and_typing_share_one_count(monkeypatch: pytest.MonkeyPatch) -> None:
    given: list[Any] = []

    def computer_use(_core: Any, _check: Any, steps: Any) -> Any:
        given.append(steps)
        return None

    monkeypatch.setattr(install_mod, "RealWindowProbe", object)
    monkeypatch.setattr(install_mod, "_install_computer_use", computer_use)
    monkeypatch.setattr(
        install_mod, "register_desktop_tools", lambda *_a, **k: given.append(k["steps"])
    )
    monkeypatch.setenv(install_mod.DRY_RUN_ENV, "1")
    install_mod.install(SimpleNamespace(tool_registry=ToolRegistry(), security=SimpleNamespace()))
    assert given[0] is given[1] and isinstance(given[0], Steps)


def test_a_look_is_a_screen_picture_the_model_was_shown() -> None:
    mark = object()
    senses = SimpleNamespace(look_mark=lambda: mark)
    core = SimpleNamespace(extensions={})
    looks = install_mod.screen_looks(core)
    assert looks()() is False  # without the senses nothing was looked at
    core.extensions["hands"] = SimpleNamespace(senses=senses)
    assert looks() is mark


# ---- the picture used for checking ---------------------------------------------------------------


class Privacy:
    def __init__(self) -> None:
        self.mode = PrivacyMode.BALANCED
        self.active_zone: str | None = None
        self.capture = True

    def allows_capture(self, _kind: str) -> bool:
        return self.capture

    def match_zone(self, window_title: str = "", process_name: str = "") -> str | None:
        return "mail" if process_name == "outlook.exe" else None


def core_with(privacy: Privacy, decision: Decision, published: list[bool]) -> Any:
    async def publish(event: Any) -> None:
        published.append(bool(event.payload["screen"]))

    async def capture(_arguments: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True}

    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            name="screen.capture",
            description="A screenshot.",
            input_model=BaseModel,
            risk=Risk.MEDIUM,
            handler=capture,
            side_effects=False,
            local=True,
        )
    )
    state = SimpleNamespace(
        model_dump=lambda: {"screen": False},
        model_copy=lambda update: SimpleNamespace(model_dump=lambda: update),
    )
    privacy.effective_capture = lambda: state  # type: ignore[attr-defined]
    return SimpleNamespace(
        config=NoxConfig(),
        tool_registry=registry,
        security=SimpleNamespace(
            privacy=privacy,
            engine=SimpleNamespace(preview=lambda _r: SimpleNamespace(decision=decision)),
        ),
        bus=SimpleNamespace(publish=publish),
        state=SimpleNamespace(get=lambda _key: "idle"),
    )


@pytest.fixture
def grabs(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    seen: list[Any] = []

    def grab(protected: Any) -> tuple[bytes, tuple[int, int], float]:
        seen.append(protected)
        return bytes(12), (2, 2), 0.0

    monkeypatch.setattr(senses_mod, "grab_primary", grab)
    # Never the games of the machine the test runs on.
    monkeypatch.setattr(GameGuard, "running", lambda _self: False)
    monkeypatch.setattr(GameGuard, "in_front", lambda _self: False)
    return seen


@pytest.mark.parametrize("why", ["off", "zone", "private", "offline", "profile", "game"])
async def test_the_check_takes_no_picture_where_none_may_be_taken(
    grabs: list[Any], why: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    privacy = Privacy()
    decision = Decision.CONFIRM if why != "profile" else Decision.DENY
    if why == "off":
        privacy.capture = False
    elif why == "zone":
        privacy.active_zone = "banking"
    elif why in ("private", "offline"):
        privacy.mode = PrivacyMode(why)
    elif why == "game":
        monkeypatch.setattr(GameGuard, "running", lambda _self: True)
    look = install_mod.screen_look(core_with(privacy, decision, []))
    with pytest.raises(LookUnavailable):
        await look()
    assert grabs == []


async def test_the_check_picture_has_zones_and_nox_blanked_and_shows_it_is_taken(
    grabs: list[Any],
) -> None:
    published: list[bool] = []
    look = install_mod.screen_look(core_with(Privacy(), Decision.CONFIRM, published))
    taken = await look()
    assert (taken.width, taken.height) == (2, 2)
    match = grabs[0]
    assert match("Posteingang", "outlook.exe") == "mail"
    assert match("Nox", "python.exe") and match("", "nox.exe")
    assert match("notes.txt", "editor.exe") is None
    assert published == [True, False]


@pytest.mark.parametrize(
    ("roles", "shown"), [(("shell",), True), (("dashboard",), False), ((), False)]
)
def test_the_notice_needs_the_shell(roles: tuple[str, ...], shown: bool) -> None:
    hub = SimpleNamespace(clients=lambda: [SimpleNamespace(role=role) for role in roles])
    assert install_mod.notice_visible(SimpleNamespace(hub=hub)) is shown
    assert install_mod.notice_visible(SimpleNamespace(hub=None)) is False


def test_a_failed_look_names_its_reason() -> None:
    assert str(LookUnavailable("screen capture is off")) == "screen capture is off"


def test_the_session_question_says_that_the_screen_is_compared() -> None:
    asked = {"tool": "computer", "action": "session_start", "target": "editor.exe: Notiz"}
    assert "vergleicht" in screen_check_line(asked, "de")
    assert "compares" in screen_check_line(asked, "en")
    assert screen_check_line({"tool": "screen", "action": "capture"}) == ""
