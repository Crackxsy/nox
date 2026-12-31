"""Did a step of screen control have a visible effect?

Pictures of the primary monitor, taken before and after a step, are compared here, in memory:
nothing is written, nothing goes to a model and nothing leaves the machine - only the verdict does.
Whether a picture may be taken at all is the caller's `Look`, which answers `LookUnavailable` with
the reason; the verdict is then `unknown`, never a guess in either direction.

`changed` means that the screen changed, not that the step did what it was meant to do. What was
already moving between the two pictures before the step does not count, nor does a change no bigger
than a blinking text cursor.

The looking is bounded (`DELAYS_S`, `GRAB_TIMEOUT_S`) and asks `stopped` in short intervals, so a
stop ends it at once. `Steps` bounds the trying: a step that had no effect twice is not sent again,
and after `IN_A_ROW` such steps in a row the caller gives up.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Literal

from nox.core.logging import get_logger

log = get_logger(__name__)

__all__ = [
    "IN_A_ROW",
    "SAME_STEP",
    "Baseline",
    "Effect",
    "Frame",
    "Look",
    "LookUnavailable",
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
GRAB_TIMEOUT_S = 3.0
#: How often `stopped` is asked while waiting.
POLL_S = 0.05
#: Tries of one step without a visible effect, and such steps in a row, before giving up.
SAME_STEP = 2
IN_A_ROW = 4
#: Clicks this close to each other are the same step.
NEAR_PX = 8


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

    async def before(self, stopped: Stopped) -> Baseline:
        try:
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


@dataclass(slots=True)
class Steps:
    """Which steps had no effect since the last one that had one."""

    in_a_row: int = 0
    _failed: list[Step] = field(default_factory=list)

    def failures(self, step: Step) -> int:
        return sum(1 for old in self._failed if _same(old, step))

    def used_up(self, step: Step) -> bool:
        return self.failures(step) >= SAME_STEP

    def record(self, step: Step, effect: Effect) -> None:
        if effect == "changed":
            self.clear()
        elif effect == "unchanged":
            self._failed.append(step)
            self.in_a_row += 1

    def clear(self) -> None:
        self._failed.clear()
        self.in_a_row = 0
