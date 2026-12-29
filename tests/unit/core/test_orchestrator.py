from __future__ import annotations

import asyncio

import pytest

from nox.ai.base import AiRole
from nox.ai.fastpath import FastPath
from nox.core.events import E, Event
from nox.core.orchestrator import Orchestrator, TurnContext
from tests.unit.fakes import AllowPolicy, wait_until
from tests.unit.fakes import make_orchestrator as make

#: 30 words, no marker: the length half of the escalation rule without the memory half.
LONG_UNGROUNDED_QUESTION = (
    "Meine naechtliche Sicherung bricht seit dem letzten Update jedes Mal nach ungefaehr zwanzig "
    "Minuten ohne Fehlermeldung ab, obwohl genuegend Speicherplatz frei ist; was sind die drei "
    "plausibelsten Ursachen und wie pruefe ich sie der Reihe nach?"
)


async def _context(block: str, relevance: float) -> TurnContext:
    return TurnContext(block=block, relevance=relevance, items=1 if block else 0)


async def test_text_turn_streams_sentences_to_speaker():
    orch, bus, router, speaker, turns = make()
    await orch.start()
    turn = await orch.handle_text("Erklär mir kurz Python")
    assert turn.response.startswith("Hallo.")
    assert [s.text for s in speaker.said] == ["Hallo.", "Ich bin Nox!", "Wie geht es dir?"]
    assert turn.provider == "fake" and not turn.degraded
    assert [r[1] for r in turns.rows] == ["user", "assistant"]
    assert router.requests[0].messages[0].role == "system"
    assert router.requests[0].privacy_mode == "balanced"
    await orch.stop()
    assert E.SESSION_ENDED in bus.names()


async def test_transcript_event_triggers_turn_only_when_addressed():
    orch, bus, router, speaker, _ = make()
    await orch.start()
    await bus.publish(
        Event(
            name=E.VOICE_TRANSCRIPT_READY,
            payload={
                "text": "egal",
                "language": "de",
                "confidence": 0.9,
                "addressed_to_nox": False,
                "duration_ms": 1,
                "latency_ms": 1,
            },
        )
    )
    assert router.requests == []
    await bus.publish(
        Event(
            name=E.VOICE_TRANSCRIPT_READY,
            payload={
                "text": "Nox, erklär mir kurz Python",
                "language": "de",
                "confidence": 0.9,
                "addressed_to_nox": True,
                "duration_ms": 1,
                "latency_ms": 1,
            },
        )
    )
    assert orch.voice_turn is not None  # the turn runs outside bus delivery (2026-09-15 deadlock)
    await orch.voice_turn
    assert len(router.requests) == 1
    assert speaker.said
    await orch.stop()


async def test_kill_switch_cancels_and_blocks():
    orch, bus, router, speaker, _ = make()
    router.delay = 0.05
    await orch.start()
    task = asyncio.create_task(orch.handle_text("lange Antwort bitte"))
    await asyncio.sleep(0.08)
    await bus.publish(Event(name=E.SECURITY_KILL_SWITCH, payload={"by": "hotkey"}))
    with pytest.raises((asyncio.CancelledError, RuntimeError)):
        await task
    assert "kill_switch" in speaker.interrupts
    with pytest.raises(RuntimeError):
        await orch.handle_text("noch was")
    await bus.publish(Event(name=E.SYSTEM_STARTED))
    turn = await orch.handle_text("wieder da")
    assert turn.response
    await orch.stop()


async def test_a_barge_in_reported_by_the_worker_stops_the_turn_that_is_still_speaking():
    """Sentences of the interrupted turn must not be spoken after the interruption: the worker
    drops what it had accepted, and the core stops producing more."""
    orch, bus, router, speaker, _ = make()
    router.delay = 0.3
    await orch.start()
    task = asyncio.create_task(orch.handle_text("lange Antwort bitte"))
    await asyncio.sleep(0.05)

    assert orch.active_request_id is not None
    await bus.publish(
        Event(
            name=E.TTS_INTERRUPTED,
            payload={"utterance_id": f"{orch.active_request_id}:1", "reason": "barge_in"},
        )
    )
    with pytest.raises(asyncio.CancelledError):
        await task

    assert speaker.interrupts == ["new_input", "barge_in"]  # the first one is the turn's own start
    assert speaker.said == []
    await orch.stop()


async def test_other_interruptions_do_not_cancel_the_turn():
    """The core's own interruptions come back as events too; they must not cancel anything."""
    orch, bus, router, speaker, _ = make()
    router.delay = 0.05
    await orch.start()
    task = asyncio.create_task(orch.handle_text("kurze Antwort"))
    await asyncio.sleep(0.01)

    for reason in ("new_input", "kill_switch", "stop", "panic"):
        await bus.publish(
            Event(name=E.TTS_INTERRUPTED, payload={"utterance_id": "x:1", "reason": reason})
        )
    turn = await task

    assert turn.response and speaker.said
    assert "barge_in" not in speaker.interrupts
    await orch.stop()


async def test_a_barge_in_event_with_no_turn_running_does_nothing():
    orch, bus, _, speaker, _ = make()
    await orch.start()

    await bus.publish(Event(name=E.TTS_INTERRUPTED, payload={"reason": "barge_in"}))
    await asyncio.sleep(0.01)

    assert speaker.interrupts == []
    await orch.stop()


async def test_memory_policy_blocks_recording():
    orch, _, _, _, turns = make(policy=AllowPolicy(False))
    await orch.start()
    await orch.handle_text("privat")
    assert turns.rows == []
    await orch.stop()


async def test_history_is_passed_to_router():
    orch, _, router, _, _ = make(history_turns=4)
    await orch.start()
    await orch.handle_text("eins")
    await orch.handle_text("zwei")
    roles = [m.role for m in router.requests[1].messages]
    assert roles == ["system", "user", "assistant", "user"]
    await orch.stop()


def test_sentence_split():
    sentences, rest = Orchestrator._split("Hallo. Wie geht", final=False)
    assert sentences == ["Hallo."] and rest == "Wie geht"
    sentences, rest = Orchestrator._split("Hallo. Wie geht", final=True)
    assert sentences == ["Hallo.", "Wie geht"] and rest == ""


# -- fast path, timings, memory context and escalation ---------------------------------------------


async def test_a_greeting_is_answered_without_asking_a_model():
    orch, _, router, speaker, turns = make()
    await orch.start()
    turn = await orch.handle_text("Hallo")
    assert router.requests == []  # no model was asked
    assert turn.fast_path == "greeting"
    assert turn.provider == "fastpath"  # the badge says so instead of naming a model
    assert turn.response.strip()
    # spoken sentence by sentence, exactly like a streamed answer
    assert " ".join(s.text for s in speaker.said) == turn.response
    assert [r[1] for r in turns.rows] == ["user", "assistant"]
    assert turn.timings.total_ms < 50.0
    await orch.stop()


async def test_the_fast_path_streams_its_answer_to_the_chunk_callback():
    orch, _, _, _, _ = make()
    await orch.start()
    seen: list[str] = []
    turn = await orch.handle_text("Danke", on_chunk=seen.append)
    assert seen == [turn.response]
    await orch.stop()


async def test_a_real_question_still_reaches_the_router():
    orch, _, router, _, _ = make()
    await orch.start()
    turn = await orch.handle_text("Hallo, wie konfiguriere ich den Import?")
    assert len(router.requests) == 1
    assert turn.fast_path == ""
    assert turn.provider == "fake"
    await orch.stop()


async def test_a_disabled_fast_path_sends_even_a_greeting_to_the_router():
    orch, _, router, _, _ = make()
    orch.fast_path = FastPath(enabled=False)
    await orch.start()
    await orch.handle_text("Hallo")
    assert len(router.requests) == 1
    await orch.stop()


async def test_memory_context_travels_as_turn_context_not_in_the_stable_prompt():
    """The system message stays the same from turn to turn (cacheable, and a warm session needs no
    restart); what changes per turn - memory included - travels as the request's context."""
    orch, _, router, _, _ = make()
    orch.context_provider = lambda _q: _context("## Memory context\n[vault:n.md#1] Notiz", 0.81)
    await orch.start()
    await orch.handle_text("Was steht in meinen Notizen?")
    request = router.requests[0]
    assert request.messages[0].content == "You are Nox."
    assert request.context.endswith("## Memory context\n[vault:n.md#1] Notiz")
    assert request.system_text().startswith("You are Nox.")
    assert request.system_text().endswith("[vault:n.md#1] Notiz")
    await orch.stop()


async def test_a_failing_context_provider_degrades_to_no_context_not_a_failed_turn():
    orch, _, router, _, _ = make()

    async def broken(_query: str):
        raise RuntimeError("retrieval is down")

    orch.context_provider = broken
    await orch.start()
    turn = await orch.handle_text("Was steht in meinen Notizen?")
    assert turn.response  # the turn still answered
    assert router.requests[0].messages[0].content == "You are Nox."
    await orch.stop()


async def test_a_long_ungrounded_question_is_sent_with_the_reasoning_role():
    orch, _, router, _, _ = make()
    orch.context_provider = lambda _q: _context("", 0.0)
    await orch.start()
    turn = await orch.handle_text(LONG_UNGROUNDED_QUESTION)
    assert router.requests[0].role is AiRole.REASON
    assert "long_question_without_grounding" in turn.escalated
    await orch.stop()


async def test_the_same_question_stays_on_the_chat_chain_when_memory_grounds_it():
    orch, _, router, _, _ = make()
    orch.context_provider = lambda _q: _context("## Memory context\n[vault:n.md#1] Notiz", 0.82)
    await orch.start()
    turn = await orch.handle_text(LONG_UNGROUNDED_QUESTION)
    assert router.requests[0].role is AiRole.CHAT
    assert turn.escalated == ""
    await orch.stop()


async def test_every_stage_of_a_model_turn_is_timed():
    orch, _, _, _, _ = make()
    orch.context_provider = lambda _q: _context("## Memory context\n[vault:n.md#1] Notiz", 0.8)
    await orch.start()
    turn = await orch.handle_text("Erklär mir kurz Python")
    timings = turn.timings
    assert timings.context_ms >= 0.0
    assert timings.prompt_build_ms >= 0.0
    assert 0.0 < timings.first_token_ms <= timings.total_ms
    assert timings.first_token_ms <= timings.first_sentence_ms <= timings.total_ms
    await orch.stop()


def test_a_long_opening_sentence_is_spoken_from_its_first_clause() -> None:
    """The listener hears the first words while the model is still writing the sentence."""
    buffer = "Also, das ist eine ziemlich lange Einleitung mit Details, und dann kommt"

    early, rest = Orchestrator._split(buffer, final=False, first=True)
    later, kept = Orchestrator._split(buffer, final=False, first=False)

    assert early == ["Also, das ist eine ziemlich lange Einleitung mit Details,"]
    assert rest == "und dann kommt"
    assert later == [] and kept == buffer


def test_a_short_opening_clause_waits_for_its_sentence() -> None:
    early, rest = Orchestrator._split("Ja, gern", final=False, first=True)

    assert early == [] and rest == "Ja, gern"


def _heard(text: str, *, follow_up: bool) -> Event:
    return Event(
        name=E.VOICE_TRANSCRIPT_READY,
        payload={
            "text": text,
            "language": "de",
            "confidence": 0.9,
            "addressed_to_nox": True,
            "duration_ms": 1,
            "latency_ms": 1,
            "follow_up": follow_up,
        },
    )


async def test_only_the_answer_to_a_spoken_request_invites_a_reply():
    orch, bus, _, speaker, _ = make()
    await orch.start()
    await bus.publish(_heard("erzähl mir was", follow_up=False))
    assert orch.voice_turn is not None
    await orch.voice_turn
    spoken = [request.reply_window for request in speaker.said]
    speaker.said.clear()
    await orch.handle_text("erzähl mir was", channel="chat:client-1", speak=True)
    await orch.say_notice("Eine Erinnerung.", "de")

    assert spoken and all(spoken)
    assert speaker.said
    assert not any(request.reply_window for request in speaker.said)
    await orch.stop()


async def test_a_follow_up_without_the_name_never_cuts_off_a_running_turn():
    orch, bus, router, speaker, _ = make()
    router.delay = 0.05
    await orch.start()
    running = asyncio.create_task(orch.handle_text("lange Antwort bitte"))
    await wait_until(lambda: router.requests, what="the first turn asking the model")

    await bus.publish(_heard("und das hier", follow_up=True))
    await running

    assert orch.voice_turn is None
    assert len(router.requests) == 1
    assert speaker.interrupts == ["new_input"]
    await orch.stop()


async def test_a_follow_up_between_turns_is_answered():
    orch, bus, router, _, _ = make()
    await orch.start()
    await bus.publish(_heard("und morgen", follow_up=True))
    assert orch.voice_turn is not None
    await orch.voice_turn
    assert len(router.requests) == 1
    await orch.stop()
