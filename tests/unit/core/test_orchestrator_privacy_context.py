"""What stays out of the other side: private turns are not learned from, stream turns carry nothing
personal, and a broken voice does not cost the answer."""

from __future__ import annotations

import asyncio
import contextvars
from collections.abc import AsyncIterator
from typing import Any

import pytest

from nox.ai.base import AiChunk, AiRequest, ToolCallRequest
from nox.ai.tooluse import OfferedTool
from nox.core.events import E, Event
from nox.core.orchestrator import Orchestrator, TurnContext
from nox.core.toolloop import ToolLoop
from nox.voice.base import TtsRequest
from tests.unit.fakes import FakeBus, FakeRouter, FakeSpeaker
from tests.unit.fakes import make_orchestrator as make

QUESTION = "Erzähl mir etwas über Leuchttürme"


async def test_a_turn_that_was_private_for_a_moment_is_not_learned_from() -> None:
    orch, _, _, _, _ = make()
    learned: list[str] = []
    cloud = iter([False])
    orch.cloud_allowed = lambda: next(cloud, True)  # private at the start, lifted during the turn
    orch.on_turn_complete = lambda user, _answer: learned.append(user)
    await orch.start()

    turn = await orch.handle_text(QUESTION, speak=False)

    assert turn.private
    assert learned == []
    await orch.stop()


async def test_a_public_turn_is_still_learned_from() -> None:
    orch, _, _, _, _ = make()
    learned: list[str] = []
    orch.on_turn_complete = lambda user, _answer: learned.append(user)
    await orch.start()

    await orch.handle_text(QUESTION, speak=False)

    assert learned == [QUESTION]
    await orch.stop()


@pytest.mark.parametrize(("mode", "personal"), [("stream", False), ("companion", True)])
async def test_profile_and_memories_stay_out_of_a_stream_turn(mode: str, personal: bool) -> None:
    orch, _, router, _, _ = make()
    await orch.state.update("assistant.mode", mode)
    orch.profile_block = lambda: "PROFILE: Alex Beispiel mag Tee"

    async def memories(_text: str) -> TurnContext:
        return TurnContext(block="MEMORY: Alex Beispiel wohnt in Musterstadt", items=1)

    orch.context_provider = memories
    orch.facts = lambda: "FACT: es ist Mittag"
    await orch.start()

    await orch.handle_text(QUESTION, speak=False)

    context = router.requests[-1].context
    assert "FACT:" in context
    assert ("PROFILE:" in context) is personal
    assert ("MEMORY:" in context) is personal
    await orch.stop()


class BrokenSpeaker(FakeSpeaker):
    async def say(self, request: TtsRequest) -> None:
        raise RuntimeError("voice worker gone")


@pytest.mark.parametrize("text", [QUESTION, "Hallo"])  # a model answer and a fast-path one
async def test_a_broken_voice_keeps_the_answer(text: str) -> None:
    orch, _, _, _, turns = make()
    orch.speaker = BrokenSpeaker()
    chunks: list[str] = []
    await orch.start()

    turn = await orch.handle_text(text, on_chunk=chunks.append)

    assert turn.response and "".join(chunks) == turn.response
    assert [row[1] for row in turns.rows] == ["user", "assistant"]
    await orch.stop()


class StoppedSpeaker(FakeSpeaker):
    """Turns the cancellation of a stop into an error of its own."""

    def __init__(self) -> None:
        super().__init__()
        self.speaking = asyncio.Event()

    async def say(self, request: TtsRequest) -> None:
        self.speaking.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            raise RuntimeError("playback aborted") from None


async def test_a_stop_still_ends_the_turn_when_the_voice_fails_on_it() -> None:
    orch, _, _, _, _ = make()
    orch.speaker = speaker = StoppedSpeaker()
    await orch.start()
    running = asyncio.create_task(orch.handle_text(QUESTION))
    await asyncio.wait_for(speaker.speaking.wait(), 5)

    await asyncio.wait_for(orch.cancel(reason="user_stop"), 5)

    with pytest.raises(asyncio.CancelledError):
        await running
    await orch.stop()


async def test_going_on_stream_starts_without_the_earlier_conversation() -> None:
    orch, _, router, _, _ = make()
    ended: list[str] = []
    orch.on_conversation_end = ended.append
    await orch.start()

    for channel in ("chat", "voice"):
        await orch.handle_text(f"Alex Beispiel mag Tee ({channel})", channel=channel, speak=False)
    before = [request.metadata["session_id"] for request in router.requests]

    await orch.state.update("assistant.mode", "stream")
    for channel, earlier in zip(("chat", "voice"), before, strict=True):
        await orch.handle_text(QUESTION, channel=channel, speak=False)
        request = router.requests[-1]
        assert [m.content for m in request.messages[1:]] == [QUESTION]
        assert request.metadata["session_id"] != earlier
    assert ended == []  # the other conversation is set aside: its grants and taint are untouched

    on_stream = router.requests[-1].metadata["session_id"]
    await orch.state.update("assistant.mode", "companion")
    await orch.handle_text("Und jetzt?", channel="voice", speak=False)
    assert router.requests[-1].metadata["session_id"] == before[1] != on_stream
    await orch.stop()


async def test_a_new_conversation_drops_the_one_set_aside_too() -> None:
    orch, _, _, _, _ = make()
    ended: list[str] = []
    orch.on_conversation_end = ended.append
    companion = orch.conversation_for("chat")
    await orch.state.update("assistant.mode", "stream")
    on_stream = orch.conversation_for("chat")

    orch.new_conversation("chat")

    assert sorted(ended) == sorted([companion, on_stream])
    await orch.state.update("assistant.mode", "companion")
    assert orch.conversation_for("chat") != companion


# -- on air, whatever the mode -------------------------------------------------------------------


def _personal(orch: Orchestrator) -> list[str]:
    learned: list[str] = []
    orch.profile_block = lambda: "PROFILE: Alex Beispiel mag Tee"
    orch.on_turn_complete = lambda user, _answer: learned.append(user)
    return learned


async def _set_mode(orch: Orchestrator, mode: str) -> None:
    await orch.state.update("assistant.mode", mode)
    payload = {"path": "assistant.mode", "old": "", "new": mode, "version": 1}
    await orch.bus.publish(Event(name=E.STATE_CHANGED, payload=payload))


async def _go_live(orch: Orchestrator) -> None:
    await orch.bus.publish(Event(name=E.STREAM_STARTED, payload={"mode": "live"}))


@pytest.mark.parametrize("game_first", [True, False])
async def test_on_air_counts_in_every_mode(game_first: bool) -> None:
    orch, _, router, _, _ = make()
    learned = _personal(orch)
    await orch.start()
    if game_first:
        await _set_mode(orch, "rocket_league")
        await _go_live(orch)
    else:
        await _go_live(orch)
        await _set_mode(orch, "rocket_league")

    await orch.handle_text(QUESTION, speak=False)

    assert orch.on_air()
    assert "PROFILE:" not in router.requests[-1].context
    assert learned == []
    await orch.bus.publish(Event(name=E.STREAM_ENDED, payload={}))
    await orch.handle_text("Und jetzt?", speak=False)
    assert not orch.on_air()
    assert "PROFILE:" in router.requests[-1].context
    assert learned == ["Und jetzt?"]
    await orch.stop()


async def test_nothing_is_learned_in_stream_mode() -> None:
    orch, _, _, _, _ = make()
    learned = _personal(orch)
    await _set_mode(orch, "stream")
    await orch.start()

    await orch.handle_text(QUESTION, speak=False)

    assert learned == []
    await orch.stop()


class EndlessRouter(FakeRouter):
    def __init__(self, bus: FakeBus) -> None:
        super().__init__(bus)
        self.started = asyncio.Event()

    async def stream(self, request: AiRequest) -> AsyncIterator[AiChunk]:
        self.requests.append(request)
        self.started.set()
        await asyncio.sleep(30)
        yield AiChunk(request_id=request.request_id, delta="", done=True)


@pytest.mark.parametrize("by_mode", [True, False])
async def test_going_on_air_ends_a_running_turn(by_mode: bool) -> None:
    orch, bus, _, speaker, _ = make()
    orch.router = router = EndlessRouter(bus)
    await orch.start()
    running = asyncio.create_task(orch.handle_text(QUESTION))
    await asyncio.wait_for(router.started.wait(), 5)

    await (_set_mode(orch, "stream") if by_mode else _go_live(orch))

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(running, 5)
    assert speaker.interrupts
    await orch.stop()


class SwitchingGate:
    """A spoken switch: the turn itself puts Nox on stream."""

    def __init__(self, orch: Orchestrator) -> None:
        self.orch = orch

    def claims(self, text: str) -> bool:
        return True

    async def handle(self, text: str, language: str) -> str:
        await _set_mode(self.orch, "stream")
        await asyncio.sleep(0.01)
        return "Wir sind auf Sendung."


async def test_the_turn_that_switches_is_not_ended_by_its_own_switch() -> None:
    orch, _, _, _, _ = make()
    orch.mode_gate = SwitchingGate(orch)
    await orch.start()

    turn = await orch.handle_text("Lass uns streamen", speak=False)

    assert turn.response == "Wir sind auf Sendung."
    await orch.stop()


class ToolThenText(FakeRouter):
    async def stream(self, request: AiRequest) -> AsyncIterator[AiChunk]:
        if not self.requests:
            self.requests.append(request)
            calls = [ToolCallRequest(id="c1", name="mode.set", arguments={})]
            yield AiChunk(request_id=request.request_id, delta="", done=True, tool_calls=calls)
            return
        async for chunk in super().stream(request):
            yield chunk


@pytest.mark.parametrize("announced", [True, False])
async def test_no_model_step_follows_a_switch_to_on_air(announced: bool) -> None:
    orch, bus, _, _, _ = make()
    _personal(orch)
    orch.router = router = ToolThenText(bus)

    async def call(_name: str, _arguments: dict[str, Any]) -> Any:
        if announced:
            await _set_mode(orch, "stream")
        else:  # nobody said so: the check before the step still sees it
            await orch.state.update("assistant.mode", "stream")
        return type("Outcome", (), {"ok": True, "data": {}, "error": None})()

    tool = OfferedTool(name="mode.set", description="", schema={})
    orch.tool_loop = ToolLoop(offer=lambda: [tool], call=call)
    await orch.start()

    turn = await orch.handle_text("Schalte um", speak=False)

    assert len(router.requests) == 1
    assert turn.response
    await orch.stop()


async def test_a_switch_while_the_history_is_read_starts_over() -> None:
    orch, _, router, _, turns = make()
    _personal(orch)
    await orch.start()
    await orch.handle_text("Alex Beispiel mag Tee", speak=False)
    read = turns.recent_turns

    async def switching(*args: Any, **kw: Any) -> Any:
        past = await read(*args, **kw)
        await orch.state.update("assistant.mode", "stream")
        return past

    turns.recent_turns = switching  # type: ignore[method-assign]
    await orch.handle_text(QUESTION, speak=False)

    request = router.requests[-1]
    assert [m.content for m in request.messages[1:]] == [QUESTION]
    assert "PROFILE:" not in request.context
    await orch.stop()


# -- untrusted words -----------------------------------------------------------------------------


@pytest.mark.parametrize("text", [QUESTION, "neues Gespräch"])
async def test_untrusted_words_mark_the_conversation_they_land_in(text: str) -> None:
    orch, _, _, _, turns = make()
    marked: list[tuple[str, str | None]] = []
    orch.tool_loop = ToolLoop(
        offer=list,
        call=None,  # type: ignore[arg-type]
        taint=lambda conversation, content=None: marked.append((conversation, content)),
    )
    await orch.start()

    turn = await orch.handle_text(text, speak=False, untrusted=True)

    assert marked == [(turn.conversation, None)]
    assert turns.conversations[-1] == turn.conversation
    await orch.handle_text(QUESTION, speak=False)
    assert len(marked) == 1
    await orch.stop()


# -- going on air in the middle of one model step --------------------------------------------------

REPLY = "I am on air now, so I stop here."


class LiveMidStream(FakeRouter):
    """A single-step provider: Nox goes on air between two of its chunks, unannounced."""

    def __init__(self, bus: FakeBus, orch: Orchestrator, chunks: list[str]) -> None:
        super().__init__(bus)
        self.orch, self.parts, self.pulled, self.closed = orch, chunks, 0, False

    async def stream(self, request: AiRequest) -> AsyncIterator[AiChunk]:
        self.requests.append(request)
        try:
            for index, part in enumerate(self.parts):
                if index == 1:
                    await self.orch.state.update("assistant.mode", "stream")
                self.pulled += 1
                yield AiChunk(
                    request_id=request.request_id, delta=part, done=index == len(self.parts) - 1
                )
        finally:
            self.closed = True


async def test_nothing_more_is_said_once_on_air_in_the_middle_of_a_step() -> None:
    orch, bus, _, speaker, _ = make()
    parts = ["Erster Satz. ", "Zweiter Satz. ", "Dritter Satz."]
    orch.router = router = LiveMidStream(bus, orch, parts)
    chunks: list[str] = []
    await orch.start()

    turn = await orch.handle_text(QUESTION, language="en", on_chunk=chunks.append)

    assert [r.text for r in speaker.said] == ["Erster Satz.", REPLY]
    assert turn.response == REPLY
    assert "Zweiter" not in "".join(chunks)
    assert router.pulled == 2 and router.closed
    await orch.stop()


async def test_no_further_sentence_of_a_chunk_is_said_once_on_air() -> None:
    orch, bus, _, _, _ = make()
    orch.router = FakeRouter(bus)

    class SwitchingSpeaker(FakeSpeaker):
        async def say(self, request: TtsRequest) -> None:
            await super().say(request)
            await orch.state.update("assistant.mode", "stream")

    orch.speaker = speaker = SwitchingSpeaker()
    await orch.start()

    turn = await orch.handle_text(QUESTION, language="en")

    assert [r.text for r in speaker.said] == ["Hallo.", REPLY]
    assert turn.response == REPLY
    await orch.stop()


class ObsBridge(FakeRouter):
    """A provider that runs its tools itself: one OBS call through the tool loop, then words."""

    def __init__(self, bus: FakeBus, orch: Orchestrator, arguments: dict[str, Any]) -> None:
        super().__init__(bus)
        self.orch, self.arguments = orch, arguments

    async def stream(self, request: AiRequest) -> AsyncIterator[AiChunk]:
        self.requests.append(request)
        loop = self.orch.tool_loop
        assert loop is not None
        turn = loop._turns[request.tool_turn]
        await loop.execute(turn, "obs.request", self.arguments)
        # OBS reports from outside the turn's task.
        await asyncio.create_task(_go_live(self.orch), context=contextvars.Context())
        await asyncio.sleep(0.01)
        yield AiChunk(request_id=request.request_id, delta="Alex Beispiel.", done=True)


@pytest.mark.parametrize(
    ("request_type", "ok", "ends"),
    [
        ("StartStream", True, False),
        ("ToggleStream", True, False),
        ("StartStream", False, True),
        ("GetStats", True, True),
    ],
)
async def test_only_a_call_that_started_an_output_keeps_the_turn(
    request_type: str, ok: bool, ends: bool
) -> None:
    orch, bus, _, speaker, _ = make()

    async def call(_name: str, _arguments: dict[str, Any]) -> Any:
        return type("Outcome", (), {"ok": ok, "data": {}, "error": None})()

    tool = OfferedTool(name="obs.request", description="", schema={})
    orch.tool_loop = ToolLoop(offer=lambda: [tool], call=call)
    orch.router = ObsBridge(bus, orch, {"request_type": request_type})
    await orch.start()

    running = orch.handle_text("Bitte los", language="en")
    if ends:
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(running, 5)
    else:
        assert (await asyncio.wait_for(running, 5)).response == REPLY
    assert "Alex Beispiel." not in [r.text for r in speaker.said]
    await orch.stop()


# -- live sources --------------------------------------------------------------------------------


async def test_a_stream_without_obs_is_on_air_until_its_own_end() -> None:
    orch, _, _, _, _ = make()
    await orch.start()

    orch.set_live_source("twitch", True)
    assert orch.on_air()
    await _go_live(orch)
    await orch.bus.publish(Event(name=E.STREAM_ENDED, payload={}))
    assert orch.on_air()
    orch.set_live_source("twitch", False)
    assert not orch.on_air()

    await _go_live(orch)
    orch.set_live_source("twitch", False)
    assert orch.on_air()
    await orch.stop()


async def test_a_live_report_ends_a_running_turn() -> None:
    orch, bus, _, _, _ = make()
    orch.router = router = EndlessRouter(bus)
    await orch.start()
    running = asyncio.create_task(orch.handle_text(QUESTION))
    await asyncio.wait_for(router.started.wait(), 5)

    orch.set_live_source("twitch", True)

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(running, 5)
    await orch.stop()
