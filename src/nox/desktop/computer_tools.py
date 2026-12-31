"""`computer.*` tools: a confirmed session, then pointer and key actions inside it.

`computer.session_start` is `high` and is never remembered across sessions: it asks every time.
The call names the one program the session is for; the confirmation shows it
(`nox.desktop.computer_use`). When the user allows it, a temporary grant for
`computer.pointer` and `computer.keys` (risk
`medium`) is issued for exactly the session's length, so the actions inside it do not ask again,
and it is revoked the moment the session ends - by time, by its action budget, by the stop hotkey,
by the kill switch or by `computer.session_end`. Every action is refused outright when no session
is open, whatever the permission engine said: the session is checked in `nox.desktop.computer_use`
itself. A session starts, and goes on, only while something can show the notice on screen.

**Every step is checked** (`nox.desktop.effect`) and the answer says which it was: `changed`,
`unchanged` (reported as a failure), `arrived` (a pointer move) or `unknown` (no picture may be
taken, or nothing is there to see - never reported as success). Nox repeats no click or key by
itself. The same step is sent at most twice without an effect, and after a few useless steps in a
row the session ends.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from nox.core.config.hands import ComputerUseConfig
from nox.desktop.computer_use import (
    ComputerUse,
    ComputerUseError,
    PointerAction,
    parse_combo,
    program_name,
)
from nox.desktop.effect import IN_A_ROW, SAME_STEP, Baseline, Step, StepCheck, Steps
from nox.security.model import Risk
from nox.tools.registry import ToolRegistry, ToolSpec

__all__ = ["register_computer_tools"]

_NO_NOTICE = (
    "nothing on screen can show the notice that Nox controls mouse and keyboard; start the Nox "
    "window first"
)
_GIVEN_UP = (
    "this step had no visible effect twice, so it is not sent again; tell the user what you tried"
)
_UNCHECKED = "sent, but whether it worked was not checked; do not claim that it did"
#: Keys that change nothing on screen, and keys that may only move the text cursor.
_UNSEEN_KEYS = frozenset({"ctrl+c", "ctrl+insert", "ctrl+s"})
_CURSOR_KEYS = frozenset({"left", "right", "up", "down", "home", "end"})


class SessionStartInput(BaseModel):
    purpose: str = Field(
        min_length=5,
        max_length=200,
        description="What you will do with mouse and keyboard, in the user's words.",
    )
    program: str = Field(
        min_length=1,
        max_length=80,
        description=(
            "The one program you will work in, by executable name, e.g. 'notepad.exe'. Switching "
            "to another one ends the session."
        ),
    )
    minutes: int | None = Field(default=None, ge=1, le=120)

    @field_validator("program")
    @classmethod
    def _one_program(cls, value: str) -> str:
        try:
            return program_name(value)
        except ComputerUseError as exc:
            raise ValueError(str(exc)) from exc


class PointerInput(BaseModel):
    action: PointerAction = Field(description="move, click, double_click, right_click or scroll.")
    x: int | None = Field(default=None, description="Screen x in pixels (omit for 'here').")
    y: int | None = Field(default=None, description="Screen y in pixels (omit for 'here').")
    amount: int = Field(default=0, ge=-10, le=10, description="Scroll notches, + up / - down.")

    @model_validator(mode="after")
    def _both_or_neither(self) -> PointerInput:
        if (self.x is None) != (self.y is None):
            raise ValueError("give both x and y, or neither")
        return self


class KeysInput(BaseModel):
    combo: str = Field(
        min_length=1, max_length=40, description="A key or combination, e.g. 'ctrl+s', 'alt+tab'."
    )


class _Empty(BaseModel):
    pass


Grant = Callable[[int], str]
Revoke = Callable[[str], None]
#: Drops a "remember" the user may have ticked on `computer.session_start`: it asks every time.
Unremember = Callable[[], None]


def register_computer_tools(
    registry: ToolRegistry,
    computer: ComputerUse,
    config: Callable[[], ComputerUseConfig],
    *,
    grant: Grant,
    revoke: Revoke,
    unremember: Unremember = lambda: None,
    check: StepCheck | None = None,
    notice_visible: Callable[[], bool] = lambda: True,
) -> Callable[[str], None]:
    """Register the four tools; returns `end(reason)` for the kill switch and the settings.
    `check` looks whether a step had an effect (None: this device does not look);
    `notice_visible` says whether anything can show that a session is running."""
    state: dict[str, str] = {}
    timers: list[asyncio.TimerHandle] = []
    steps = Steps()
    #: One step at a time, or one step's effect would count for another.
    turn = asyncio.Lock()

    def end(reason: str) -> None:
        computer.halt()
        steps.clear()
        while timers:
            timers.pop().cancel()
        computer.end_session(reason)
        grant_id = state.pop("grant", None)
        if grant_id:
            revoke(grant_id)

    def expire() -> None:
        """The session's time is up: end it now, so that the notice on screen goes away
        without waiting for another action."""
        left = computer.seconds_left()
        if left > 0:
            timers[:] = [asyncio.get_running_loop().call_later(left, expire)]
        else:
            end("session over")

    def spent(result: dict[str, Any]) -> dict[str, Any]:
        if not computer.active:  # that was the last action of the budget
            end("session over")
        return result

    def checked(result: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        try:
            return result()
        except ComputerUseError as exc:
            if not computer.active:
                end(str(exc))
            return {"ok": False, "error": str(exc)}

    async def act(step: Step, seen: str, send: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        """Send one step and judge it. `seen`: how - "screen", "cursor-key" (too small to call a
        failure), "arrived" (the pointer itself was checked), or why nothing can be seen."""
        async with turn:
            if computer.active and not notice_visible():
                end("the notice cannot be shown")
                return {"ok": False, "sent": False, "error": _NO_NOTICE}
            if steps.used_up(step):
                return {
                    "ok": False,
                    "sent": False,
                    "effect": "unchanged",
                    "give_up": True,
                    "error": _GIVEN_UP,
                }
            session = computer.session

            def stopped() -> str | None:
                return "stopped" if session is None else computer.interrupted(session)

            def close(reason: str) -> None:
                if computer.session in (session, None):  # not a session opened since
                    end(reason)

            looks = seen in ("screen", "cursor-key")
            baseline = Baseline(why="this device does not check the screen")
            if looks and check is not None and computer.active:
                baseline = await check.before(stopped)
                if baseline.stopped:
                    close(baseline.stopped)
                    error = f"{baseline.stopped}; nothing was sent"
                    return {"ok": False, "sent": False, "error": error}
            result = checked(send)
            if not result["ok"]:
                return result
            result["sent"] = True
            if looks:
                await judge(result, step, seen, baseline, stopped, close)
            elif seen == "arrived":
                result["effect"] = "arrived"
            else:
                result.update(effect="unknown", why=seen, note=_UNCHECKED)
            return spent(result)

    async def judge(
        result: dict[str, Any],
        step: Step,
        seen: str,
        baseline: Baseline,
        stopped: Callable[[], str | None],
        close: Callable[[str], None],
    ) -> None:
        effect, why = "unknown", baseline.why
        if check is not None:
            verdict = await check.after(baseline, stopped)
            if verdict.stopped:
                close(verdict.stopped)
                error = f"{verdict.stopped}; the step had been sent, its effect was not checked"
                result.update(ok=False, effect="unknown", error=error)
                return
            effect, why = verdict.effect, verdict.why
        if effect == "unchanged" and seen == "cursor-key":
            effect, why = "unknown", "a moving text cursor is too small to see"
        if effect == "changed":
            steps.record(step, "changed")
            result.update(
                effect="changed", note="the screen changed; that alone does not prove success"
            )
        elif effect == "unknown":
            result.update(effect="unknown", why=why, note=_UNCHECKED)
        else:
            steps.record(step, "unchanged")
            tries = steps.failures(step)
            result.update(
                ok=False,
                effect="unchanged",
                attempts=tries,
                give_up=tries >= SAME_STEP,
                error=_GIVEN_UP
                if tries >= SAME_STEP
                else "sent, but nothing visibly changed; try once more at most, or do it "
                "differently",
            )
            if steps.in_a_row >= IN_A_ROW:
                result.update(
                    give_up=True,
                    session_ended=True,
                    error=f"{IN_A_ROW} steps in a row had no visible effect, so the session has "
                    "ended; tell the user what you tried",
                )
                close("nothing had a visible effect")

    async def start(arguments: dict[str, Any]) -> dict[str, Any]:
        payload = SessionStartInput.model_validate(arguments)
        unremember()
        if not notice_visible():
            return {"ok": False, "error": _NO_NOTICE}
        cfg = config()
        minutes = min(payload.minutes or cfg.session_minutes, cfg.session_minutes)

        def run() -> dict[str, Any]:
            end("a new session replaces it")
            computer.start_session(
                minutes=minutes,
                max_actions=cfg.max_actions_per_session,
                program=payload.program,
            )
            state["grant"] = grant(minutes)
            return {
                "ok": True,
                "program": payload.program,
                "minutes": minutes,
                "max_actions": cfg.max_actions_per_session,
                "stop": f"{cfg.stop_hotkey} stops it at once",
            }

        result = checked(run)
        if computer.active:
            timers.append(asyncio.get_running_loop().call_later(computer.seconds_left(), expire))
        return result

    async def pointer(arguments: dict[str, Any]) -> dict[str, Any]:
        payload = PointerInput.model_validate(arguments)
        wheel = "up" if payload.amount > 0 else "down" if payload.amount < 0 else ""
        seen = "screen"
        if payload.action == "move":
            seen = "arrived" if payload.x is not None else "nothing was moved"
        return await act(
            (payload.action, payload.x, payload.y, wheel),
            seen,
            lambda: {
                "ok": True,
                "done": computer.pointer(payload.action, payload.x, payload.y, payload.amount),
            },
        )

    async def keys(arguments: dict[str, Any]) -> dict[str, Any]:
        payload = KeysInput.model_validate(arguments)
        try:
            mods, key = parse_combo(payload.combo)
        except ComputerUseError as exc:
            return {"ok": False, "error": str(exc)}
        name = "+".join([*sorted(mods), key])
        seen = "cursor-key" if key in _CURSOR_KEYS else "screen"
        if name in _UNSEEN_KEYS:
            seen = "this key changes nothing that can be seen"
        return await act(
            ("keys", name),
            seen,
            lambda: {"ok": True, "pressed": computer.keys(payload.combo)},
        )

    async def stop(_arguments: dict[str, Any]) -> dict[str, Any]:
        was_open = computer.active
        end("ended by Nox")
        return {"ok": True, "was_open": was_open}

    registry.register(
        ToolSpec(
            name="computer.session_start",
            description=(
                "Ask for a short session with mouse and key combinations. Only if enabled, never "
                "in games; prefer other tools."
            ),
            input_model=SessionStartInput,
            risk=Risk.HIGH,
            handler=start,
            side_effects=True,
            local=True,
            targets=lambda payload: (
                f"{payload.get('program') or ''}: {payload.get('purpose') or ''}"[:200]
            ),
        )
    )
    registry.register(
        ToolSpec(
            name="computer.pointer",
            description="Inside a session: move, click, double-click, right-click or scroll.",
            input_model=PointerInput,
            risk=Risk.MEDIUM,
            handler=pointer,
            side_effects=True,
            local=True,
            targets=lambda payload: str(payload.get("action") or ""),
        )
    )
    registry.register(
        ToolSpec(
            name="computer.keys",
            description="Inside a session: press one key or combination such as ctrl+s.",
            input_model=KeysInput,
            risk=Risk.MEDIUM,
            handler=keys,
            side_effects=True,
            local=True,
            targets=lambda payload: str(payload.get("combo") or ""),
        )
    )
    registry.register(
        ToolSpec(
            name="computer.session_end",
            description="End the computer-use session now.",
            input_model=_Empty,
            risk=Risk.LOW,
            handler=stop,
            side_effects=True,
            local=True,
        )
    )
    return end
