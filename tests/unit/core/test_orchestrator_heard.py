"""What was heard of an answer stays in the history (BEF-sprache-V007), and words the recogniser
hardly trusts switch nothing without a second asking (BEF-sprache-V033)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from nox.core.events import E, Event
from nox.core.orchestrator import INTERRUPTED_MARK, UNSURE_NOTE, Orchestrator
from nox.voice.base import TtsRequest
from tests.unit.fakes import AllowPolicy, FakeSpeaker, make_orchestrator, wait_until

ANSWER = "Der erste Satz. Der zweite Satz. Der dritte Satz."


class BlockingSpeaker(FakeSpeaker):
    """Plays up to `free` sentences; the next one stays in the air until it is cancelled."""

    def __init__(self, free: int) -> None:
        super().__init__()
        self.free = free
        self.blocked = asyncio.Event()

    async def say(self, request: TtsRequest) -> None:
        self.said.append(request)
        if len(self.said) > self.free:
            self.blocked.set()
            await asyncio.Event().wait()


async def speaking(free: int) -> tuple[Orchestrator, Any, Any, Any, asyncio.Task[Any]]:
    orch, bus, router, _, turns = make_orchestrator()
    speaker = BlockingSpeaker(free)
    orch.speaker = speaker
    router.text = ANSWER
    await orch.start()
    task = asyncio.create_task(orch.handle_text("Erzähl mir drei Sätze"))
    await asyncio.wait_for(speaker.blocked.wait(), 5)
    return orch, bus, router, turns, task


def stored(turns: Any) -> list[tuple[str, str]]:
    return [(role, text) for _, role, text in turns.rows]


@pytest.mark.parametrize("reason", ["user_stop", "new_input", "kill_switch"])
async def test_the_heard_part_of_a_cut_off_answer_is_kept(reason: str) -> None:
    orch, _, _, turns, task = await speaking(free=1)

    await orch.cancel(reason=reason)

    with pytest.raises(asyncio.CancelledError):
        await task
    assert stored(turns) == [
        ("user", "Erzähl mir drei Sätze"),
        ("assistant", f"Der erste Satz. Der zweite Satz. {INTERRUPTED_MARK}"),
    ]
    await orch.stop()


async def test_the_next_question_sees_what_was_heard() -> None:
    orch, _, router, turns, task = await speaking(free=0)
    orch.speaker = FakeSpeaker()

    await orch.handle_text("Was meintest du?")

    with pytest.raises(asyncio.CancelledError):
        await task
    said = [(m.role, m.content) for m in router.requests[-1].messages]
    assert ("assistant", f"Der erste Satz. {INTERRUPTED_MARK}") in said
    await orch.stop()


async def test_cut_off_before_the_first_sentence_keeps_only_the_question() -> None:
    orch, _, router, _, turns = make_orchestrator()
    router.delay = 3600.0
    await orch.start()
    task = asyncio.create_task(orch.handle_text("lange Antwort bitte"))
    await wait_until(lambda: bool(router.requests), what="the model was never asked")

    await orch.cancel(reason="user_stop")

    with pytest.raises(asyncio.CancelledError):
        await task
    assert stored(turns) == [("user", "lange Antwort bitte")]
    await orch.stop()


async def test_a_typed_answer_keeps_what_was_on_the_screen() -> None:
    orch, _, router, _, turns = make_orchestrator()
    router.text = "eins zwei drei vier fünf sechs"
    router.delay = 0.01
    shown: list[str] = []
    await orch.start()
    task = asyncio.create_task(orch.handle_text("zähl", speak=False, on_chunk=shown.append))
    await wait_until(lambda: len(shown) >= 2, what="nothing was streamed", interval=0.001)

    await orch.cancel(reason="user_stop")

    with pytest.raises(asyncio.CancelledError):
        await task
    role, text = stored(turns)[-1]
    assert role == "assistant" and text == f"{''.join(shown).strip()} {INTERRUPTED_MARK}"
    await orch.stop()


async def test_nothing_of_a_cut_off_answer_is_stored_when_writing_is_forbidden() -> None:
    orch, _, router, _, turns = make_orchestrator(policy=AllowPolicy(allow=False))
    speaker = BlockingSpeaker(0)
    orch.speaker = speaker
    router.text = ANSWER
    await orch.start()
    task = asyncio.create_task(orch.handle_text("Erzähl mir drei Sätze"))
    await asyncio.wait_for(speaker.blocked.wait(), 5)

    await orch.cancel(reason="user_stop")

    with pytest.raises(asyncio.CancelledError):
        await task
    assert turns.rows == []
    await orch.stop()


# -- unsure words ---------------------------------------------------------------------------------


class Shortcut:
    def __init__(self) -> None:
        self.handled: list[str] = []

    def claims(self, text: str) -> bool:
        return "licht" in text.lower()

    async def handle(self, text: str, language: str, *_: Any) -> str | None:
        if not self.claims(text):
            return None
        self.handled.append(text)
        return "Licht ist an."


async def heard(bus: Any, text: str, speaker: Any, **extra: Any) -> None:
    before = len(speaker.said)
    await bus.publish(
        Event(
            name=E.VOICE_TRANSCRIPT_READY,
            payload={"text": text, "language": "de", "addressed_to_nox": True, **extra},
        )
    )
    await wait_until(lambda: len(speaker.said) > before, what="no answer")


@pytest.mark.parametrize("gate", ["preset_gate", "mode_gate", "settings_gate", "music_gate"])
async def test_an_unsure_command_runs_no_shortcut(gate: str) -> None:
    orch, bus, router, speaker, _ = make_orchestrator()
    shortcut = Shortcut()
    setattr(orch, gate, shortcut)
    await orch.start()

    await heard(bus, "Licht an", speaker, confidence=0.4)

    assert shortcut.handled == [] and router.requests == []
    assert "Licht an" in speaker.said[0].text
    await orch.stop()


@pytest.mark.parametrize("extra", [{"confidence": 0.55}, {"confidence": 0.9}, {}])
async def test_a_sure_command_runs_at_once(extra: dict[str, float]) -> None:
    orch, bus, _, speaker, _ = make_orchestrator()
    shortcut = Shortcut()
    orch.preset_gate = shortcut  # type: ignore[assignment]
    await orch.start()

    await heard(bus, "Licht an", speaker, **extra)

    assert shortcut.handled == ["Licht an"]
    await orch.stop()


async def test_the_model_is_told_that_the_words_may_be_wrong() -> None:
    orch, bus, router, speaker, _ = make_orchestrator()
    completed: list[str] = []
    orch.on_turn_complete = lambda user, _: completed.append(user)
    await orch.start()

    await heard(bus, "Schreib Onkel Peter", speaker, confidence=0.3)
    await wait_until(lambda: orch.active_request_id is None, what="turn still running")

    assert UNSURE_NOTE in router.requests[-1].context
    assert completed == []  # nothing is learned from words that may be wrong
    await orch.stop()
