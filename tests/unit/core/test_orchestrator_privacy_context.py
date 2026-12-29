"""What stays out of the other side: private turns are not learned from, stream turns carry nothing
personal, and a broken voice does not cost the answer."""

from __future__ import annotations

import asyncio

import pytest

from nox.core.orchestrator import TurnContext
from nox.voice.base import TtsRequest
from tests.unit.fakes import FakeSpeaker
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
