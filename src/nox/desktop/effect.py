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

`Steps` bounds the trying, for computer use and typing together. A click, key or text that showed
nothing may still have arrived (a "Send" that answers slowly), so after one nothing that sets
something off is sent until the model has looked at a newer picture of the screen. A visible
effect or such a look starts all counts again. Where no effect can be checked, the same click,
Enter or delete is sent only `UNCHECKED_TIMES` in a row; and after `IN_A_ROW` steps in a row that
showed nothing the caller gives up.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

from nox.core.logging import get_logger

log = get_logger(__name__)

__all__ = [
    "IN_A_ROW",
    "LOOK_FIRST",
    "UNCHECKED_TIMES",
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
#: Steps without a visible effect in a row before giving up.
IN_A_ROW = 4
#: How often the same click, Enter or delete is sent in a row while its effect cannot be checked.
UNCHECKED_TIMES = 2
#: Clicks this close to each other are the same step.
NEAR_PX = 8

LOOK_FIRST = (
    "not sent: the last step showed no visible effect and may still have arrived; look at the "
    "screen again first (screen.capture, then vision.describe)"
)
_NOT_AGAIN = (
    "not sent: this has been sent twice in a row and its effect cannot be checked; do not repeat "
    "it - tell the user, or do something else"
)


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


@dataclass(slots=True)
class Steps:
    """What showed nothing lately. One for computer use and typing together."""

    looks: Looks = _never_looked
    clock: Callable[[], float] = time.monotonic
    #: Ends the computer session when too many steps in a row showed nothing; says whether
    #: one was open.
    on_worn_out: Callable[[], bool] = lambda: False
    in_a_row: int = 0
    #: Set by something that showed nothing although it sets something off.
    _blocked: bool = False
    #: The last step that could not be checked, and how often it was sent in a row.
    _unchecked: tuple[Step, int] | None = None
    _looked: Looked | None = None
    _until: float = math.inf

    def _forget_when_due(self) -> None:
        if (self._looked is not None and self._looked()) or self.clock() >= self._until:
            self.clear()

    def _times(self, step: Step) -> int:
        if self._unchecked is None or not _same(self._unchecked[0], step):
            return 0
        return self._unchecked[1]

    def refusal(self, step: Step, *, acts: bool) -> str:
        """Why this step is not sent, or "". `acts`: it sets something off (a click, Enter,
        Space, delete, paste, a typed text); moving around is always free."""
        self._forget_when_due()
        if not acts:
            return ""
        if self._blocked:
            return LOOK_FIRST
        return _NOT_AGAIN if self._times(step) >= UNCHECKED_TIMES else ""

    def record(
        self,
        step: Step,
        effect: Effect,
        *,
        acts: bool = False,
        limited: bool = False,
        lasts_s: float = math.inf,
    ) -> None:
        """What became of a sent step. `limited`: a click, Enter, delete or paste, which is not
        repeated for ever while unchecked. `lasts_s`: how long this is remembered."""
        if effect == "changed":
            self.clear()
            return
        self._forget_when_due()
        self._unchecked = (step, self._times(step) + 1) if limited else None
        if effect == "unchanged":
            self.in_a_row += 1
            self._blocked = self._blocked or acts
        self._looked = self.looks()
        self._until = self.clock() + lasts_s

    def clear(self) -> None:
        """An effect, a new look, or a new session the user allowed."""
        self.in_a_row, self._blocked, self._unchecked = 0, False, None
        self._looked, self._until = None, math.inf
