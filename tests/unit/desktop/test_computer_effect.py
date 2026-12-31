"""Every computer step is checked for its effect. Fake sender, fake pictures, no real screen."""

from __future__ import annotations

import asyncio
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
from nox.desktop.effect import Frame, LookUnavailable, StepCheck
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
            self.position = (round(dx * 1919 / 65535), round(dy * 1079 / 65535))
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
    assert answer["ok"] is False and answer["effect"] == "unchanged"
    assert answer["sent"] is True and answer["attempts"] == 1
    assert rig.clicks() == 1  # Nox never repeats a click on its own


async def test_the_same_step_is_given_up_after_two_tries() -> None:
    rig = await session(Desk())
    await rig.click()
    second = await rig.click(102, 101)
    assert second["give_up"] is True and second["attempts"] == 2
    looks = rig.desk.looks
    third = await rig.click()
    assert third["ok"] is False and third["give_up"] is True and third["sent"] is False
    assert rig.clicks() == 2 and rig.desk.looks == looks


async def test_after_four_useless_steps_the_session_ends() -> None:
    rig = await session(Desk())
    answers = [await rig.click(x, 100) for x in (100, 200, 300, 400)]
    assert answers[-1]["session_ended"] is True
    assert not rig.computer.active and rig.desk.revoked == ["grant-1"]
    assert (await rig.click(600, 100))["ok"] is False and rig.clicks() == 4


async def test_a_new_session_starts_counting_again() -> None:
    desk = Desk()
    rig = await session(desk)
    await rig.click()
    await rig.click()
    assert (await rig.start())["ok"]
    assert (await rig.click())["attempts"] == 1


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
    answer = await rig.click()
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
    assert (await rig.click())["give_up"] is True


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


# ---- typing --------------------------------------------------------------------------------------


def typing_rig(monkeypatch: pytest.MonkeyPatch, desk: Desk) -> Any:
    async def fake_type(text: str, **_kwargs: Any) -> int:
        desk.events.append(("typed", text))
        desk.seed += 1 if desk.reacts else 0
        return len(text)

    monkeypatch.setattr("nox.desktop.tools.type_text", fake_type)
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
        check=StepCheck(desk.look, sleep=instant),
    )
    spec = registry.get("desktop.type_text")
    assert spec is not None
    return lambda: spec.handler({"handle": 7, "text": "hallo"}), computer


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
