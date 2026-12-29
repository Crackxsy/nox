"""Saying stop works while Nox is still thinking, not only once it speaks."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest

from nox.ai.base import AiChunk, AiRequest
from nox.core.events import E
from tests.unit.fakes import FakeBus, FakeRouter, FakeTurns, wait_until
from tests.unit.fakes import make_orchestrator as make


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


class SlowTurns(FakeTurns):
    """A store that takes its time: the cancelled turn is still tidying up when more arrives."""

    def __init__(self) -> None:
        super().__init__()
        self.writing = asyncio.Event()

    async def record(self, *args: Any, **kwargs: Any) -> None:
        self.writing.set()
        await asyncio.sleep(0.1)
        await super().record(*args, **kwargs)


class ToolsOfOneTurn:
    """The parts of the tool loop a turn touches; `ended` says its clean-up ran to the end."""

    def __init__(self) -> None:
        self.ended = False

    def begin(self, *args: Any, **kwargs: Any) -> Any:
        budget = SimpleNamespace(max_calls=1, wall_clock_s=5.0, exhausted=False)
        return SimpleNamespace(definitions=list, budget=budget, token="t", listeners=[], used=[])

    def caveats(self) -> str:
        return ""

    async def end(self, turn: Any) -> None:
        self.ended = True


async def _tidying(orch, router) -> tuple[asyncio.Task, SlowTurns, ToolsOfOneTurn]:
    turns, tools = SlowTurns(), ToolsOfOneTurn()
    orch.turns, orch.tool_loop = turns, tools
    return await _thinking(orch, router), turns, tools


@pytest.mark.parametrize("second", ["typed", "signal", "caller gives up"])
async def test_a_second_stop_does_not_cut_the_clean_up_short(second: str) -> None:
    orch, bus, router, _speaker, _turns = make()
    await orch.start()
    thinking, turns, tools = await _tidying(orch, router)

    first = asyncio.create_task(orch.handle_text("stopp", channel="voice"))
    await asyncio.wait_for(turns.writing.wait(), 1.0)
    if second == "typed":
        await asyncio.wait_for(orch.handle_text("stopp", channel="voice"), 1.0)
    elif second == "signal":
        await bus.fire(E.VOICE_STOP_PHRASE, {"language": "de"})
    else:
        thinking.cancel()
    await asyncio.wait_for(first, 1.0)
    await asyncio.gather(thinking, return_exceptions=True)

    assert [row[1:] for row in turns.rows] == [("user", "erzähl mir etwas Langes")]
    assert tools.ended
    await orch.stop()


class DeadlineExpiring(FakeRouter):
    """A model that runs into its own time limit and is slow to let go; then the way around."""

    def __init__(self, bus: FakeBus) -> None:
        super().__init__(bus)
        self.letting_go = asyncio.Event()

    async def _hang(self) -> None:
        try:
            await asyncio.sleep(30)
        finally:
            self.letting_go.set()
            await asyncio.sleep(0.1)

    async def stream(self, request: AiRequest) -> AsyncIterator[AiChunk]:
        self.requests.append(request)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._hang(), 0.01)
        yield AiChunk(request_id=request.request_id, delta="Ausweichantwort.")
        yield AiChunk(request_id=request.request_id, delta="", done=True)


async def test_a_stop_while_an_expired_time_limit_is_winding_down_is_not_lost() -> None:
    orch, bus, _router, speaker, _turns = make()
    router = DeadlineExpiring(bus)
    orch.router = router
    await orch.start()
    thinking = asyncio.create_task(orch.handle_text("erzähl mir etwas", channel="voice"))
    await asyncio.wait_for(router.letting_go.wait(), 1.0)

    await asyncio.wait_for(orch.handle_text("stopp", channel="voice"), 1.0)

    with pytest.raises(asyncio.CancelledError):
        await thinking
    assert speaker.said == []
    await orch.stop()
