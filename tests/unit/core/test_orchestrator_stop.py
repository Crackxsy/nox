"""Saying stop works while Nox is still thinking, not only once it speaks."""

from __future__ import annotations

import asyncio

import pytest

from nox.core.events import E
from tests.unit.fakes import make_orchestrator as make
from tests.unit.fakes import wait_until


async def _thinking(orch, router, *, channel: str = "voice") -> asyncio.Task:
    """A turn whose model has been asked and has not said anything yet."""
    router.delay = 30.0
    task = asyncio.create_task(orch.handle_text("erzähl mir etwas Langes", channel=channel))
    await wait_until(lambda: bool(router.requests), what="the model is asked")
    return task


@pytest.mark.parametrize(
    "words", ["Stopp.", "Nox, stopp", "stop", "Abbrechen", "Nox, brich ab", "cancel"]
)
async def test_stop_while_thinking_ends_the_turn_without_asking_the_model(words: str) -> None:
    orch, _, router, speaker, _turns = make()
    await orch.start()
    thinking = await _thinking(orch, router)

    stopped = await asyncio.wait_for(orch.handle_text(words, channel="voice"), 1.0)

    with pytest.raises(asyncio.CancelledError):
        await thinking
    assert stopped.fast_path == "stop"
    assert len(router.requests) == 1  # the stop itself never reaches a model
    assert speaker.said == []
    assert "user_stop" in speaker.interrupts
    await orch.stop()


async def test_stop_with_nothing_running_is_not_a_question_for_the_model() -> None:
    orch, _, router, speaker, turns = make()
    await orch.start()

    turn = await orch.handle_text("Nox, stopp")

    assert turn.fast_path == "stop"
    assert router.requests == [] and speaker.said == [] and turns.rows == []
    await orch.stop()


async def test_a_typed_stop_is_confirmed_in_the_chat() -> None:
    orch, _, _router, speaker, _turns = make()
    await orch.start()
    shown: list[str] = []

    await orch.handle_text("stop", language="en", channel="chat:one", on_chunk=shown.append)

    assert shown == ["Stopped."]
    assert speaker.said == []
    await orch.stop()


async def test_a_sentence_that_only_contains_stop_still_reaches_the_model() -> None:
    orch, _, router, _speaker, _turns = make()
    await orch.start()

    await orch.handle_text("stopp den Stream bitte nicht")

    assert len(router.requests) == 1
    await orch.stop()


async def test_a_satellite_stop_cancels_nobody_elses_turn() -> None:
    orch, _, router, speaker, _turns = make()
    await orch.start()
    thinking = await _thinking(orch, router)

    turn = await asyncio.wait_for(
        orch.handle_text("stopp", channel="node:kitchen", barge_in=False), 1.0
    )

    assert turn.fast_path == "stop"
    assert not thinking.done()
    assert speaker.interrupts == ["new_input"]  # only the first turn's own start
    thinking.cancel()
    await asyncio.gather(thinking, return_exceptions=True)
    await orch.stop()


async def test_the_workers_stop_signal_ends_a_thinking_voice_turn() -> None:
    orch, bus, router, speaker, _turns = make()
    await orch.start()
    thinking = await _thinking(orch, router)

    await bus.fire(E.VOICE_STOP_PHRASE, {"language": "de"})

    await wait_until(thinking.done, what="the voice turn ends")
    assert thinking.cancelled()
    assert "user_stop" in speaker.interrupts
    assert len(router.requests) == 1
    await orch.stop()


async def test_the_workers_stop_signal_leaves_a_typed_turn_alone() -> None:
    """A word from the room (a television) does not throw away what somebody is typing."""
    orch, bus, router, _speaker, _turns = make()
    await orch.start()
    thinking = await _thinking(orch, router, channel="chat:one")

    await bus.fire(E.VOICE_STOP_PHRASE, {"language": "de"})
    await asyncio.sleep(0.05)

    assert not thinking.done()
    thinking.cancel()
    await asyncio.gather(thinking, return_exceptions=True)
    await orch.stop()
    assert E.SESSION_ENDED in bus.names()
