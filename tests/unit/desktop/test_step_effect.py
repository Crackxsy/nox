"""Did a step have a visible effect? Judged on made-up pictures, never on the real screen."""

from __future__ import annotations

import asyncio

import pytest

from nox.desktop.effect import Frame, LookUnavailable, StepCheck, Steps, compare

WIDTH, HEIGHT = 320, 192


def picture(*blocks: tuple[int, int, int, int], hidden: float = 0.0) -> Frame:
    """A black picture with white blocks (x, y, width, height)."""
    rgb = bytearray(WIDTH * HEIGHT * 3)
    for x, y, width, height in blocks:
        for row in range(y, y + height):
            rgb[(row * WIDTH + x) * 3 : (row * WIDTH + x + width) * 3] = b"\xff" * (width * 3)
    return Frame(bytes(rgb), WIDTH, HEIGHT, hidden)


BLANK = picture()


def effect(first: Frame, second: Frame, after: Frame) -> str:
    return compare(first, second, after)[0]


def test_an_unchanged_picture_is_no_effect() -> None:
    assert effect(BLANK, BLANK, picture()) == "unchanged"


@pytest.mark.parametrize("block", [(100, 50, 20, 20), (0, 0, 5, 1), (319, 100, 1, 60)])
def test_something_new_on_screen_is_an_effect(block: tuple[int, int, int, int]) -> None:
    assert effect(BLANK, BLANK, picture(block)) == "changed"


def test_a_blinking_text_cursor_is_no_effect() -> None:
    assert effect(BLANK, BLANK, picture((40, 40, 2, 18))) == "unchanged"


def test_what_was_already_moving_does_not_count() -> None:
    first, second = picture((0, 0, 20, 20)), picture((8, 0, 20, 20))
    assert effect(first, second, picture((14, 0, 18, 20))) == "unchanged"
    assert effect(first, second, picture((14, 0, 18, 20), (200, 100, 30, 30))) == "changed"


def test_with_most_of_the_screen_moving_nothing_can_be_judged() -> None:
    first, second = BLANK, picture((0, 0, WIDTH, 160))
    assert effect(first, second, picture((0, 0, WIDTH, 100))) == "unknown"


def test_no_effect_is_not_claimed_where_much_of_the_screen_is_hidden() -> None:
    covered = picture(hidden=0.6)
    assert effect(covered, covered, covered) == "unknown"


def test_another_screen_size_is_an_effect() -> None:
    assert effect(BLANK, BLANK, Frame(bytes(12), 2, 2)) == "changed"


# ---- looking ------------------------------------------------------------------------------------


class Screen:
    def __init__(self, *frames: Frame) -> None:
        self.frames = list(frames)
        self.looks = 0

    async def look(self) -> Frame:
        self.looks += 1
        return self.frames.pop(0) if len(self.frames) > 1 else self.frames[0]


async def instant(_seconds: float) -> None:
    await asyncio.sleep(0)


def never() -> str | None:
    return None


async def judge(screen: Screen) -> tuple[str, str]:
    check = StepCheck(screen.look, sleep=instant)
    baseline = await check.before(never)
    verdict = await check.after(baseline, never)
    return verdict.effect, verdict.why


async def test_a_late_effect_is_still_seen() -> None:
    screen = Screen(BLANK, BLANK, BLANK, BLANK, picture((10, 10, 40, 40)))
    assert (await judge(screen))[0] == "changed"
    assert screen.looks == 5


async def test_the_looking_ends_after_a_few_tries() -> None:
    screen = Screen(BLANK)
    assert (await judge(screen))[0] == "unchanged"
    assert screen.looks == 2 + 3


async def test_without_a_picture_the_effect_is_unknown() -> None:
    async def look() -> Frame:
        raise LookUnavailable("screen capture is off")

    check = StepCheck(look, sleep=instant)
    verdict = await check.after(await check.before(never), never)
    assert (verdict.effect, verdict.why) == ("unknown", "screen capture is off")


async def test_a_broken_grab_is_unknown_and_not_a_crash() -> None:
    async def look() -> Frame:
        raise OSError("no device")

    check = StepCheck(look, sleep=instant)
    verdict = await check.after(await check.before(never), never)
    assert verdict.effect == "unknown" and verdict.stopped == ""


async def test_a_stop_ends_the_looking_at_once() -> None:
    screen = Screen(BLANK)
    pauses: list[float] = []
    stop: list[str] = []

    async def sleep(seconds: float) -> None:
        pauses.append(seconds)
        stop.append("stopped")

    check = StepCheck(screen.look, sleep=sleep)
    baseline = await check.before(never)
    looks, waited = screen.looks, len(pauses)
    verdict = await check.after(baseline, lambda: stop[-1] if len(pauses) > waited else None)
    assert verdict.stopped == "stopped" and verdict.effect == "unknown"
    assert screen.looks == looks and len(pauses) == waited + 1
    assert pauses[-1] <= 0.05


async def test_a_stop_does_not_wait_for_a_hanging_grab() -> None:
    hanging: list[bool] = []

    async def look() -> Frame:
        hanging.append(True)
        await asyncio.Event().wait()
        raise AssertionError("never")

    check = StepCheck(look, sleep=instant)
    baseline = await asyncio.wait_for(
        check.before(lambda: "stopped" if hanging else None), timeout=2
    )
    assert baseline.stopped == "stopped"


async def test_a_grab_that_takes_too_long_is_given_up() -> None:
    async def look() -> Frame:
        await asyncio.Event().wait()
        raise AssertionError("never")

    check = StepCheck(look, sleep=instant, timeout_s=0.1)
    baseline = await asyncio.wait_for(check.before(never), timeout=2)
    assert baseline.why and not baseline.stopped


# ---- counting the tries --------------------------------------------------------------------------


def test_the_same_step_without_effect_is_tried_twice_and_no_more() -> None:
    steps = Steps()
    step = ("click", 100, 100, 0)
    for _ in range(2):
        assert not steps.used_up(step)
        steps.record(step, "unchanged")
    assert steps.used_up(("click", 105, 96, 0))  # a few pixels beside it is the same step
    assert not steps.used_up(("click", 300, 100, 0))
    assert not steps.used_up(("right_click", 100, 100, 0))


def test_only_a_visible_effect_gives_new_tries() -> None:
    steps = Steps()
    step = ("click", 1, 1, 0)
    steps.record(step, "unchanged")
    steps.record(("keys", "tab"), "unknown")
    steps.record(step, "unchanged")
    assert steps.used_up(step) and steps.in_a_row == 2
    steps.record(("keys", "enter"), "changed")
    assert steps.used_up(step) and steps.in_a_row == 0  # another step's effect is not its own
    steps.record(step, "changed")
    assert not steps.used_up(step)


async def test_the_screen_may_settle_before_the_first_picture() -> None:
    slept: list[float] = []
    taken_after: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    async def look() -> Frame:
        taken_after.append(sum(slept))
        return Frame(bytes(12), 2, 2)

    baseline = await StepCheck(look, sleep=sleep).before(lambda: None, settle_s=0.6)
    assert baseline.frames is not None and taken_after[0] >= 0.59


def test_a_worn_out_count_does_not_block_typing_for_ever() -> None:
    now = [0.0]
    steps = Steps(clock=lambda: now[0])
    for x in (100, 200, 300, 400):
        steps.record(("click", x, 1, ""), "unchanged", commits=True)
    text = ("type", "7", "digest")
    assert steps.refusal(text)
    now[0] = 3600.0
    assert steps.refusal(text, enter=True) == ""
    assert steps.refusal(("click", 100, 1, ""))  # that click still needs a new look
