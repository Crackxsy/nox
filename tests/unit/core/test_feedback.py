"""Signs that are not sentences: when they are given, and when a sentence stays a sentence."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from nox.core.config import NoxConfig
from nox.core.events import E
from nox.core.feedback import Failed, Feedback, Receipt
from tests.unit.fakes import FakeBus, FakeState, make_orchestrator, wait_until


class Signs:
    def __init__(self) -> None:
        self.cues: list[str] = []
        self.moves: list[str] = []
        self.slept: list[float] = []

    async def play(self, cue: str) -> bool:
        self.cues.append(cue)
        return True

    async def flash(self, expression: str, intensity: float, seconds: float) -> bool:
        self.moves.append(expression)
        return True

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)


def make(**settings: Any) -> tuple[Feedback, Signs, NoxConfig, FakeState, FakeBus]:
    config = NoxConfig()
    for key, value in settings.items():
        setattr(config.voice.feedback, key, value)
    signs, state, bus = Signs(), FakeState(), FakeBus()
    feedback = Feedback(
        config=config, state=state, play=signs.play, flash=signs.flash, sleep=signs.sleep
    )
    feedback.attach(bus)
    return feedback, signs, config, state, bus


def test_the_defaults_are_quiet_confirmation_off_sounds_on() -> None:
    settings = NoxConfig().voice.feedback
    assert (settings.silent_receipt, settings.sounds, settings.waiting_sign) == (
        False,
        True,
        "motion",
    )


@pytest.mark.parametrize(
    ("event", "payload"),
    [
        (E.VOICE_MUTED, {"muted": True}),
        (E.SECURITY_KILL_SWITCH, {"by": "ui"}),
        (E.SYSTEM_MODE_CHANGED, {"game_running": True}),
    ],
)
async def test_no_tone_and_no_movement_while_nox_is_quiet(
    event: str, payload: dict[str, Any]
) -> None:
    feedback, signs, _, _, bus = make()
    await bus.fire(event, payload)
    assert await feedback.cue("heard") is False
    assert await feedback.move("curious", 1.0) is False
    assert (signs.cues, signs.moves) == ([], [])


@pytest.mark.parametrize(
    ("path", "value"), [("assistant.muted", True), ("assistant.mode", "rocket_league")]
)
async def test_the_state_alone_keeps_it_quiet(path: str, value: Any) -> None:
    feedback, signs, _, state, _ = make()
    await state.update(path, value)
    assert await feedback.cue("done") is False
    assert signs.cues == []


@pytest.mark.parametrize(
    ("routing", "plays"), [("private", True), ("both", True), ("stream", False), ("mute", False)]
)
async def test_tones_only_go_where_the_private_voice_goes(routing: str, plays: bool) -> None:
    feedback, _, config, _, _ = make()
    config.voice.channels.routing = routing  # type: ignore[assignment]
    assert await feedback.cue("done") is plays


async def test_sounds_off_means_no_tone() -> None:
    feedback, signs, _, _, _ = make(sounds=False)
    assert await feedback.cue("done") is False
    assert signs.cues == []


async def test_a_worker_that_is_gone_breaks_nothing() -> None:
    async def gone(_: str) -> bool:
        raise TimeoutError

    feedback = Feedback(config=NoxConfig(), state=FakeState(), play=gone, flash=Signs().flash)
    assert await feedback.cue("done") is False


async def test_heard_question_and_error_have_their_tones() -> None:
    _, signs, _, _, bus = make()
    await bus.fire(E.VOICE_TRANSCRIPT_READY, {"text": "licht an", "addressed_to_nox": True})
    await wait_until(lambda: signs.cues == ["heard"], what="no heard tone")
    await bus.fire(E.SECURITY_PERMISSION_REQUESTED, {})
    await wait_until(lambda: signs.cues[-1] == "question", what="no question tone")
    await bus.fire(E.AI_TURN_FAILED, {})
    await wait_until(lambda: signs.cues[-1] == "error", what="no error tone")


async def test_speech_not_meant_for_nox_gets_no_tone() -> None:
    _, signs, _, _, bus = make()
    await bus.fire(E.VOICE_TRANSCRIPT_READY, {"text": "tor", "addressed_to_nox": False})
    await asyncio.sleep(0)
    assert signs.cues == []


@pytest.mark.parametrize(
    ("sign", "moves", "cues"),
    [
        ("off", [], []),
        ("motion", ["curious"], []),
        ("sound", [], ["waiting"]),
        ("both", ["curious"], ["waiting"]),
    ],
)
async def test_the_waiting_sign_is_given_once(sign: str, moves: list[str], cues: list[str]) -> None:
    feedback, signs, _, _, _ = make(waiting_sign=sign)
    await feedback.wait_then_sign()
    assert (signs.moves, signs.cues) == (moves, cues)
    assert signs.slept == ([] if sign == "off" else [1.5])


async def test_the_receipt_is_off_by_default() -> None:
    feedback, signs, _, _, _ = make()
    assert await feedback.receipt(feedback.mark()) is False
    assert (signs.cues, signs.moves) == ([], [])


async def test_the_receipt_is_a_tone_and_a_nod() -> None:
    feedback, signs, _, _, _ = make(silent_receipt=True)
    assert await feedback.receipt(feedback.mark()) is True
    assert (signs.cues, signs.moves) == (["done"], ["happy"])


@pytest.mark.parametrize(
    ("flashes", "sounds", "routing", "silent"),
    [
        (False, False, "private", False),
        (False, True, "stream", False),
        (True, False, "stream", True),
        (False, True, "private", True),
    ],
)
async def test_a_receipt_needs_a_movement_or_a_tone_that_got_out(
    flashes: bool, sounds: bool, routing: str, silent: bool
) -> None:
    _, signs, config, state, _ = make(silent_receipt=True, sounds=sounds)
    config.voice.channels.routing = routing  # type: ignore[assignment]

    async def flash(expression: str, intensity: float, seconds: float) -> bool:
        return flashes

    feedback = Feedback(config=config, state=state, play=signs.play, flash=flash)
    assert await feedback.receipt(feedback.mark()) is silent


async def test_during_a_game_the_confirmation_is_said() -> None:
    orch, _, _, speaker, _ = make_orchestrator()
    feedback, signs, _, _, bus = make(silent_receipt=True)
    await bus.fire(E.SYSTEM_MODE_CHANGED, {"game_running": True})
    orch.feedback = feedback
    orch.preset_gate = Gate(Receipt("Abend ist an."))
    await orch.handle_text("abendmodus", language="de", channel="voice")
    assert [r.text for r in speaker.said] == ["Abend ist an."]
    assert (signs.cues, signs.moves) == ([], [])


async def test_a_run_that_asked_for_permission_is_spoken() -> None:
    feedback, _, _, _, bus = make(silent_receipt=True)
    before = feedback.mark()
    await bus.fire(E.SECURITY_PERMISSION_REQUESTED, {})
    assert await feedback.receipt(before) is False


async def test_going_live_is_spoken() -> None:
    feedback, _, _, state, _ = make(silent_receipt=True)
    before = feedback.mark()
    await state.update("assistant.mode", "stream")
    assert await feedback.receipt(before) is False


class Gate:
    def __init__(self, answer: str) -> None:
        self.answer = answer

    async def handle(self, text: str, language: str, conversation: str = "") -> str:
        return self.answer


@pytest.mark.parametrize(
    ("answer", "silent", "spoken", "cues"),
    [
        (Receipt("Abend ist an."), True, [], ["done"]),
        (Receipt("Abend ist an."), False, ["Abend ist an."], []),
        (Failed("Ein Schritt ging nicht."), True, ["Ein Schritt ging nicht."], ["error"]),
        ("Viel Spaß beim Lesen.", True, ["Viel Spaß beim Lesen."], []),
    ],
)
async def test_a_spoken_preset_is_only_silent_for_a_plain_confirmation(
    answer: str, silent: bool, spoken: list[str], cues: list[str]
) -> None:
    orch, _, _, speaker, turns = make_orchestrator()
    feedback, signs, _, _, _ = make(silent_receipt=silent)
    orch.feedback = feedback
    orch.preset_gate = Gate(answer)
    turn = await orch.handle_text("abendmodus", language="de", channel="voice")
    assert [r.text for r in speaker.said] == spoken
    assert signs.cues == cues
    assert turn.response == str(answer)  # shown and recorded either way
    assert turns.rows[-1][2] == str(answer)


async def test_a_typed_command_gets_no_signs() -> None:
    orch, _, _, speaker, _ = make_orchestrator()
    feedback, signs, _, _, _ = make(silent_receipt=True)
    orch.feedback = feedback
    orch.preset_gate = Gate(Receipt("Abend ist an."))
    await orch.handle_text("abendmodus", language="de")
    assert signs.cues == []
    assert [r.text for r in speaker.said] == ["Abend ist an."]


@pytest.mark.parametrize(("delay", "moves"), [(0.0, []), (0.05, ["curious"])])
async def test_only_a_slow_answer_gets_a_sign(delay: float, moves: list[str]) -> None:
    orch, _, router, _, _ = make_orchestrator()
    router.delay = delay
    signs = Signs()
    config = NoxConfig()

    async def short(_: float) -> None:
        # Stands for `waiting_after_s`: longer than an instant answer, shorter than a slow one.
        await asyncio.wait_for(asyncio.shield(due), 5)

    due: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    if delay:
        asyncio.get_running_loop().call_soon(due.set_result, None)
    orch.feedback = Feedback(
        config=config, state=FakeState(), play=signs.play, flash=signs.flash, sleep=short
    )
    await orch.handle_text("erzähl etwas über Wolken", language="de", channel="voice")
    assert signs.moves == moves
