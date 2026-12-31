"""Did a step of screen control have a visible effect?

Pictures of the primary monitor, taken before and after a step, are compared here, in memory:
nothing is written, nothing goes to a model and nothing leaves the machine - only the verdict does.
Whether a picture may be taken at all is the caller's `Look`, which answers `LookUnavailable` with
the reason; the verdict is then `unknown`, never a guess in either direction.

`changed` means that the screen changed, not that the step did what it was meant to do. What was
already moving between the two pictures before the step does not count, nor does a change no bigger
than a blinking text cursor.

The looking is bounded (`DELAYS_S`, `GRAB_TIMEOUT_S`) and asks `stopped` in short intervals, so a
stop ends it at once.

`Steps` bounds the trying, for computer use and typing together. A click, Enter or a text that
showed nothing may still have arrived (a "Send" that answers slowly), so it is never repeated
blindly: only after the model has looked at a newer picture of the screen, and until then no Enter
follows it either. A step that had no effect twice is not sent again at all, and after `IN_A_ROW`
such steps in a row the caller gives up.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Literal

from nox.core.logging import get_logger

log = get_logger(__name__)

__all__ = [
    "GIVEN_UP",
    "IN_A_ROW",
    "LOOK_FIRST",
    "SAME_STEP",
    "SETTLE_S",
    "Baseline",
    "Effect",
    "Frame",
    "Look",
    "LookUnavailable",
    "Looks",
    "StepCheck",
    "Steps",
    "Verdict",
    "compare",
]

Effect = Literal["changed", "unchanged", "unknown"]

TILE_PX = 32
#: A change that fits into this box is taken for the text cursor.
CURSOR_W, CURSOR_H = 4, 40
#: With more than this share of the screen moving by itself, or blanked, "nothing happened" cannot
#: be told.
MOVING_LIMIT = 0.5
HIDDEN_LIMIT = 0.25
#: Pauses before the looks after a step: a program may take a moment to react.
DELAYS_S = (0.25, 0.5, 1.0)
#: Between the two pictures before a step.
GAP_S = 0.15
#: After the pointer was moved, before the first picture: hover colours and tooltips are not the
#: click's effect.
SETTLE_S = 0.6
GRAB_TIMEOUT_S = 3.0
#: How often `stopped` is asked while waiting.
POLL_S = 0.05
#: Tries of one step without a visible effect, and such steps in a row, before giving up.
SAME_STEP = 2
IN_A_ROW = 4
#: After this long without another useless step the count in a row starts again.
ROW_LASTS_S = 600.0
#: Clicks this close to each other are the same step.
NEAR_PX = 8

_LOOK = "look at the screen again first (screen.capture, then vision.describe)"
GIVEN_UP = (
    "this step had no visible effect twice, so it is not sent again; tell the user what you tried"
)
LOOK_FIRST = f"not sent: the last try showed no visible effect and may still have arrived; {_LOOK}"
_WORN_OUT = "not sent: several steps in a row had no visible effect; tell the user what you tried"


@dataclass(frozen=True, slots=True)
class Frame:
    """One picture: RGB bytes, and the share of it that was blanked for privacy."""

    rgb: bytes
    width: int
    height: int
    hidden: float = 0.0


class LookUnavailable(Exception):  # noqa: N818 - a state, like CaptureUnavailable
    """No picture may or can be taken now; the message says why."""


#: One picture of the primary monitor, or `LookUnavailable`.
Look = Callable[[], Awaitable[Frame]]
#: Why everything stops now, or None.
Stopped = Callable[[], str | None]


@dataclass(frozen=True, slots=True)
class Baseline:
    """The pictures before a step, or why there are none."""

    frames: tuple[Frame, Frame] | None = None
    why: str = ""
    stopped: str = ""


@dataclass(frozen=True, slots=True)
class Verdict:
    effect: Effect
    why: str = ""
    #: Set when a stop ended the looking.
    stopped: str = ""


class _Stop(Exception):  # noqa: N818 - a signal, not an error
    pass


def _moving(first: Frame, second: Frame) -> set[tuple[int, int]]:
    """The tiles that differ between two pictures of the same size."""
    stride, tile = first.width * 3, TILE_PX * 3
    tiles: set[tuple[int, int]] = set()
    for y in range(first.height):
        a = first.rgb[y * stride : (y + 1) * stride]
        b = second.rgb[y * stride : (y + 1) * stride]
        if a == b:
            continue
        for start in range(0, stride, tile):
            if a[start : start + tile] != b[start : start + tile]:
                tiles.add((start // tile, y // TILE_PX))
    return tiles


def _differs(before: Frame, after: Frame, skip: set[tuple[int, int]]) -> bool:
    """Whether more than a text cursor's worth differs outside the tiles of `skip`."""
    stride, tile = before.width * 3, TILE_PX * 3
    left, right, top = before.width, -1, -1
    for y in range(before.height):
        a = before.rgb[y * stride : (y + 1) * stride]
        b = after.rgb[y * stride : (y + 1) * stride]
        if a == b:
            continue
        for start in range(0, stride, tile):
            old, new = a[start : start + tile], b[start : start + tile]
            if old == new or (start // tile, y // TILE_PX) in skip:
                continue
            first = next(i for i in range(len(old)) if old[i] != new[i])
            last = next(i for i in reversed(range(len(old))) if old[i] != new[i])
            left, right = min(left, (start + first) // 3), max(right, (start + last) // 3)
            top = y if top < 0 else top
            if right - left >= CURSOR_W or y - top >= CURSOR_H:
                return True
    return False


def compare(first: Frame, second: Frame, after: Frame) -> tuple[Effect, str]:
    """`first` and `second` were taken before the step, `after` after it."""
    size = (after.width, after.height)
    if size != (second.width, second.height):
        return "changed", ""
    moving = _moving(first, second) if size == (first.width, first.height) else set()
    tiles = -(-after.width // TILE_PX) * -(-after.height // TILE_PX)
    if len(moving) > tiles * MOVING_LIMIT:
        return "unknown", "too much of the screen is moving by itself"
    if _differs(second, after, moving):
        return "changed", ""
    if after.hidden > HIDDEN_LIMIT:
        return "unknown", "much of the screen is blanked for privacy"
    return "unchanged", ""


@dataclass(slots=True)
class StepCheck:
    """Looks before and after a step."""

    look: Look
    delays: tuple[float, ...] = DELAYS_S
    gap_s: float = GAP_S
    timeout_s: float = GRAB_TIMEOUT_S
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep

    async def before(self, stopped: Stopped, *, settle_s: float = 0.0) -> Baseline:
        try:
            await self._pause(settle_s, stopped)
            first = await self._grab(stopped)
            await self._pause(self.gap_s, stopped)
            return Baseline(frames=(first, await self._grab(stopped)))
        except _Stop as exc:
            return Baseline(why=str(exc), stopped=str(exc))
        except LookUnavailable as exc:
            return Baseline(why=str(exc))

    async def after(self, baseline: Baseline, stopped: Stopped) -> Verdict:
        """Look a few times until something changed; never longer than the delays."""
        if baseline.frames is None:
            return Verdict("unknown", baseline.why, baseline.stopped)
        verdict = Verdict("unknown")
        try:
            for delay in self.delays:
                await self._pause(delay, stopped)
                frame = await self._grab(stopped)
                effect, why = await asyncio.to_thread(compare, *baseline.frames, frame)
                verdict = Verdict(effect, why)
                if effect == "changed":
                    break
        except _Stop as exc:
            return Verdict("unknown", str(exc), str(exc))
        except LookUnavailable as exc:
            return Verdict("unknown", str(exc))
        return verdict

    async def _pause(self, seconds: float, stopped: Stopped) -> None:
        while True:
            reason = stopped()
            if reason is not None:
                raise _Stop(reason)
            if seconds <= 0:
                return
            await self.sleep(min(seconds, POLL_S))
            seconds -= POLL_S

    async def _grab(self, stopped: Stopped) -> Frame:
        await self._pause(0, stopped)
        task = asyncio.ensure_future(self.look())
        left = self.timeout_s
        try:
            while True:
                done, _ = await asyncio.wait({task}, timeout=POLL_S)
                reason = stopped()
                if reason is not None:
                    raise _Stop(reason)
                if done:
                    return task.result()
                left -= POLL_S
                if left <= 0:
                    raise LookUnavailable("the screen could not be looked at in time")
        except (_Stop, LookUnavailable):
            raise
        except Exception as exc:  # noqa: BLE001 - a broken grab is no verdict, not a crash
            log.warning("desktop.effect_look_failed", error=type(exc).__name__)
            raise LookUnavailable("the screen could not be looked at") from exc
        finally:
            if not task.done():
                task.cancel()


Step = tuple[object, ...]


def _same(a: Step, b: Step) -> bool:
    """Equal steps; numbers (a click's point) may be a few pixels apart."""
    return len(a) == len(b) and all(
        abs(x - y) <= NEAR_PX if isinstance(x, int) and isinstance(y, int) else x == y
        for x, y in zip(a, b, strict=True)
    )


#: Asked later: has the model looked at a newer picture of the screen?
Looked = Callable[[], bool]
#: Takes the mark for that question now.
Looks = Callable[[], Looked]


def _never_looked() -> Looked:
    return lambda: False


@dataclass(frozen=True, slots=True)
class _Failure:
    step: Step
    commits: bool
    looked: Looked
    until: float


@dataclass(slots=True)
class Steps:
    """Which steps had no visible effect. One for computer use and typing together."""

    looks: Looks = _never_looked
    clock: Callable[[], float] = time.monotonic
    #: Ends the computer session when too many steps in a row showed nothing; says whether
    #: one was open.
    on_worn_out: Callable[[], bool] = lambda: False
    in_a_row: int = 0
    _row_until: float = math.inf
    _failed: list[_Failure] = field(default_factory=list)
    #: Set by a click or Enter that showed nothing, until something else has an effect.
    _doubt: Looked | None = None

    def _same_as(self, step: Step) -> list[_Failure]:
        now = self.clock()
        if self._row_until <= now:
            self.in_a_row, self._doubt = 0, None
        self._failed = [failure for failure in self._failed if failure.until > now]
        return [failure for failure in self._failed if _same(failure.step, step)]

    def failures(self, step: Step) -> int:
        return len(self._same_as(step))

    def used_up(self, step: Step) -> bool:
        return self.failures(step) >= SAME_STEP

    def refusal(self, step: Step, *, enter: bool = False) -> str:
        """Why this step is not sent, or "". `enter`: it presses Enter or Space."""
        same = self._same_as(step)
        if len(same) >= SAME_STEP:
            return GIVEN_UP
        if same and same[-1].commits and not same[-1].looked():
            return LOOK_FIRST
        if enter and self._doubt is not None and not self._doubt():
            return LOOK_FIRST
        if self.in_a_row >= IN_A_ROW and not self._failed[-1].looked():
            return _WORN_OUT
        return ""

    def record(
        self, step: Step, effect: Effect, *, commits: bool = False, lasts_s: float = math.inf
    ) -> None:
        """`commits`: a click, Enter or a text. `lasts_s`: how long the failure is remembered."""
        if effect == "changed":
            self._failed = [failure for failure in self._failed if not _same(failure.step, step)]
            self.in_a_row, self._doubt = 0, None
        elif effect == "unchanged":
            looked = self.looks()
            self._failed.append(_Failure(step, commits, looked, self.clock() + lasts_s))
            self.in_a_row += 1
            self._row_until = self.clock() + ROW_LASTS_S
            if commits:
                self._doubt = looked

    def clear(self) -> None:
        """A new session the user allowed."""
        self._failed.clear()
        self.in_a_row, self._doubt = 0, None
