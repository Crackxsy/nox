"""An open permission question and the voice: it is said aloud, a spoken no refuses it, and a
spoken yes allows nothing."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from nox.core.events import E
from nox.core.orchestrator import VOICE_CHANNEL, Orchestrator
from nox.core.spoken_confirmation import SpokenConfirmation, match_answer
from nox.security.model import Decision, PermissionRequest, Risk
from nox.security.permissions import DefaultPermissionEngine
from nox.security.privacy import PrivacySnapshot
from nox.security.profiles import YamlProfileProvider
from nox.voice.base import Channel
from tests.unit.fakes import FakeBus, FakeRouter, FakeSpeaker, make_orchestrator, wait_until

PROFILES = Path(__file__).resolve().parents[3] / "config" / "profiles"
TARGET = "Archiv/geheim.zip"


class _Privacy:
    def snapshot(self) -> PrivacySnapshot:
        return PrivacySnapshot(mode="balanced")


class Asking:
    """A shortcut whose action needs a yes, as a tool call of a turn does."""

    def __init__(self, engine: DefaultPermissionEngine) -> None:
        self.engine = engine
        self.decisions: list[Decision] = []

    def claims(self, text: str) -> bool:
        return text == "lösch das"

    async def handle(self, text: str, language: str, conversation: str) -> str | None:
        if text != "lösch das":
            return None
        grant_id = self.engine.request_confirmation(
            PermissionRequest(
                agent="companion",
                tool="filesystem",
                action="delete",
                mode="companion",
                risk=Risk.HIGH,
                target=TARGET,
                conversation=conversation,
            )
        )
        result = await self.engine.await_confirmation(grant_id)
        self.decisions.append(result.decision)
        return f"Ergebnis: {result.decision.value}"


class World:
    def __init__(self) -> None:
        orch, bus, router, speaker, _ = make_orchestrator()
        self.orch: Orchestrator = orch
        self.bus: FakeBus = bus
        self.router: FakeRouter = router
        self.speaker: FakeSpeaker = speaker
        self.engine = DefaultPermissionEngine(
            profiles=YamlProfileProvider(PROFILES), privacy=_Privacy(), bus=bus
        )
        self.asking = Asking(self.engine)
        orch.preset_gate = self.asking
        self.muted = False
        orch.failure_may_speak = lambda: not self.muted
        orch.spoken_confirmation = SpokenConfirmation(
            engine=self.engine, turn=orch.voice_turn_conversation, say=orch.ask_aloud
        )
        orch.spoken_confirmation.attach(bus)

    async def hear(self, text: str, **extra: Any) -> None:
        payload = {"text": text, "addressed_to_nox": True, "language": "de", "confidence": 0.9}
        await self.bus.fire(E.VOICE_TRANSCRIPT_READY, {**payload, **extra})

    async def ask(self) -> None:
        await self.orch.start()
        await self.hear("lösch das")
        await wait_until(lambda: bool(self.engine.pending()), what="the question")

    def said(self) -> list[str]:
        return [r.text for r in self.speaker.said]

    async def done(self) -> None:
        if self.orch.voice_turn is not None:
            await asyncio.wait({self.orch.voice_turn}, timeout=5)
        await self.orch.stop()


async def test_the_question_is_said_aloud_without_saying_what_it_is_about() -> None:
    world = World()
    await world.ask()
    await wait_until(lambda: bool(world.speaker.said), what="the spoken question")
    spoken = world.speaker.said[0]
    assert "Darf Nox etwas löschen?" in spoken.text
    assert "Bildschirm" in spoken.text
    assert "geheim" not in spoken.text
    assert spoken.channel is Channel.PRIVATE
    assert spoken.reply_window
    # A barge-in over the question must not end the turn that waits for the answer.
    assert not world.orch._speech_is_of_active_turn(spoken.utterance_id)
    await world.hear("nein")
    await world.done()


@pytest.mark.parametrize("follow_up", [False, True])
async def test_a_spoken_no_refuses_and_the_turn_goes_on(follow_up: bool) -> None:
    world = World()
    await world.ask()
    await world.hear("Nox, nein.", follow_up=follow_up)
    await world.done()
    assert world.asking.decisions == [Decision.DENY]
    assert "Ergebnis: deny" in world.said()
    assert "Okay, dann nicht." in world.said()
    assert world.router.requests == []


@pytest.mark.parametrize("text", ["Nox, ja", "erlauben", "ja klar, mach das"])
async def test_a_spoken_yes_allows_nothing_and_cancels_nothing(text: str) -> None:
    world = World()
    await world.ask()
    await world.hear(text)
    await wait_until(
        lambda: any("am Bildschirm" in s and "nicht" in s for s in world.said()), what="the hint"
    )
    assert world.engine.pending() != []
    assert world.asking.decisions == []
    assert world.orch.voice_turn is not None and not world.orch.voice_turn.done()
    await world.hear("nein")
    await world.done()


async def test_other_words_still_cancel_the_waiting_turn() -> None:
    world = World()
    await world.ask()
    await world.hear("wie spät ist es")
    await world.done()
    await wait_until(lambda: not world.engine.pending(), what="the question to end")
    assert world.asking.decisions == []


async def test_a_spoken_no_never_answers_a_question_that_belongs_to_no_turn() -> None:
    world = World()
    await world.ask()
    other = world.engine.request_confirmation(
        PermissionRequest(
            agent="companion",
            tool="filesystem",
            action="delete",
            mode="companion",
            risk=Risk.HIGH,
            target=TARGET,
            conversation="",
        )
    )
    await world.hear("nein")
    await world.done()
    assert world.asking.decisions == [Decision.DENY]
    assert other in world.engine.pending()
    assert sum("Darf Nox" in s for s in world.said()) == 1
    world.engine.reply(other, Decision.DENY)


async def test_a_question_of_a_typed_turn_is_neither_said_nor_answered() -> None:
    world = World()
    await world.orch.start()
    typed = asyncio.create_task(
        world.orch.handle_text("lösch das", language="de", channel="chat:dash")
    )
    await wait_until(lambda: bool(world.engine.pending()), what="the question")
    assert world.orch.voice_turn_conversation() is None
    grant_id = world.engine.pending()[0]
    assert world.orch.spoken_confirmation is not None
    assert world.orch.spoken_confirmation.answer("nein", "de") is None
    assert world.said() == []
    world.engine.reply(grant_id, Decision.DENY)
    await typed
    await world.orch.stop()


async def test_muted_nothing_is_said_and_a_no_still_counts() -> None:
    world = World()
    world.muted = True
    await world.ask()
    await world.hear("nein")
    await world.done()
    assert world.asking.decisions == [Decision.DENY]
    assert not any("Darf Nox" in s or "dann nicht" in s for s in world.said())


async def test_without_an_open_question_yes_is_ordinary_talk() -> None:
    world = World()
    await world.orch.start()
    await world.hear("ja")
    await world.done()
    assert len(world.router.requests) == 1


async def test_the_spoken_channel_is_the_local_one() -> None:
    assert VOICE_CHANNEL == "voice"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Nein", False),
        ("Nee, bitte nicht", False),
        ("Lehn das ab", False),
        ("no", False),
        ("Ja", True),
        ("Ja, erlaub es", True),
        ("yes", True),
        ("Nein, mach lieber das andere", None),
        ("ja?", None),
        ("Was willst du löschen", None),
    ],
)
def test_only_a_whole_answer_counts(text: str, expected: bool | None) -> None:
    assert match_answer(text) is expected
