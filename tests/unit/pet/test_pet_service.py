from __future__ import annotations

import asyncio

import pytest

from nox.core.events import E, Event
from nox.core.state import EXPRESSIONS, Mood, PetFunctional
from nox.pet.service import PetService, expression_for
from tests.unit.fakes import FakeBus, FakeState, wait_until


@pytest.fixture
async def pet():
    bus, state = FakeBus(), FakeState()
    svc = PetService(bus, state, tick_seconds=1000)
    await svc.start()
    yield svc, bus, state
    await svc.stop()


async def _pub(bus: FakeBus, name: str, **payload):
    await bus.publish(Event(name=name, payload=payload))


async def test_start_emits_idle(pet):
    svc, bus, state = pet
    assert svc.functional is PetFunctional.IDLE
    assert bus.names()[-1] == E.PET_STATE_CHANGED
    assert state.get("assistant.pet_functional") == "idle"


async def test_voice_flow_listening_thinking_speaking_idle(pet):
    svc, bus, _ = pet
    await _pub(bus, E.VOICE_INPUT_STARTED)
    assert svc.functional is PetFunctional.LISTENING
    await _pub(
        bus, E.AI_REQUEST_STARTED, request_id="r", provider="p", role="chat", mode="companion"
    )
    assert svc.functional is PetFunctional.THINKING
    await _pub(bus, E.TTS_STARTED, text="hi", channel="private", engine="e", utterance_id="u")
    assert svc.functional is PetFunctional.SPEAKING
    await _pub(bus, E.AI_RESPONSE_READY, request_id="r", provider="p", text="hi", latency_ms=1)
    assert svc.functional is PetFunctional.SPEAKING  # still speaking
    await _pub(bus, E.TTS_FINISHED)
    assert svc.functional is PetFunctional.IDLE


async def test_kill_switch_forces_unavailable_and_blocks_updates(pet):
    svc, bus, _ = pet
    await _pub(bus, E.SECURITY_KILL_SWITCH, by="hotkey")
    assert svc.functional is PetFunctional.UNAVAILABLE
    await _pub(bus, E.VOICE_INPUT_STARTED)
    assert svc.functional is PetFunctional.UNAVAILABLE
    await _pub(bus, E.SYSTEM_STARTED)
    assert svc.functional is PetFunctional.IDLE


async def test_muted_and_privacy_zone_precedence(pet):
    svc, bus, _ = pet
    await _pub(bus, E.VOICE_MUTED, muted=True)
    assert svc.functional is PetFunctional.MUTED
    await _pub(bus, "privacy.zone_changed", active=True)
    assert svc.functional is PetFunctional.PRIVACY
    await _pub(bus, "privacy.zone_changed", active=False)
    assert svc.functional is PetFunctional.MUTED
    await _pub(bus, E.VOICE_MUTED, muted=False)
    assert svc.functional is PetFunctional.IDLE


async def test_ai_failure_without_fallback_shows_error(pet):
    svc, bus, _ = pet
    await _pub(
        bus, E.AI_REQUEST_FAILED, request_id="r", provider="p", error="boom", fallback_to="ollama"
    )
    assert svc.functional is PetFunctional.IDLE
    await _pub(bus, E.AI_REQUEST_FAILED, request_id="r", provider="p", error="boom")
    assert svc.functional is PetFunctional.ERROR
    await asyncio.sleep(0)


async def test_interaction_nudges_mood(pet):
    svc, bus, _ = pet
    before = svc.mood.affection
    await _pub(bus, E.PET_INTERACTION, type="click")
    assert svc.mood.affection > before


async def test_a_treat_is_worth_more_than_a_pat(pet):
    """And it lifts the one thing a pat cannot: energy."""
    svc, bus, _ = pet
    patted = PetService(FakeBus(), FakeState(), baseline=Mood())
    patted._nudge(affection=+0.05, attention=+0.1, mood=+0.02)
    energy_before = svc.mood.energy

    await _pub(bus, E.PET_INTERACTION, type="feed")

    assert svc.mood.affection > patted.mood.affection
    assert svc.mood.energy > energy_before


async def test_an_interaction_nobody_defined_changes_nothing(pet):
    """A client is free to send anything; the mood is not a place to guess at what it meant."""
    svc, bus, _ = pet
    before = svc.mood.model_dump()

    await _pub(bus, E.PET_INTERACTION, type="headbutt")

    assert svc.mood.model_dump() == before


def test_decay_moves_toward_baseline():
    svc = PetService(FakeBus(), FakeState(), baseline=Mood())
    svc._nudge(stress=+0.5)
    high = svc.mood.stress
    svc.decay_once()
    assert svc.mood.stress < high


@pytest.mark.parametrize("functional", list(PetFunctional))
def test_expression_always_in_catalog(functional):
    expr, intensity = expression_for(functional, Mood(), "companion")
    assert expr in EXPRESSIONS
    assert 0.0 <= intensity <= 1.0


async def test_a_flash_shows_briefly_and_gives_way_again(pet):
    svc, bus, _ = pet
    before = svc.snapshot().expression
    assert await svc.flash("happy", 0.9, 0.01) is True
    assert svc.snapshot().expression == "happy"
    await wait_until(lambda: svc.snapshot().expression == before, what="the flash stayed")
    assert bus.published[-1].payload["expression"] == before


async def test_no_flash_for_an_unknown_expression_or_while_muted(pet):
    svc, bus, _ = pet
    assert await svc.flash("nodding", 0.9, 1) is False
    await _pub(bus, E.VOICE_MUTED, muted=True)
    assert await svc.flash("happy", 0.9, 1) is False
    assert svc.snapshot().expression != "happy"


# ---- posture: unsure and asking, shown with a word, never instead of one ------------------------


async def _transcript(bus: FakeBus, confidence: float, *, addressed: bool = True, text: str = "x"):
    await _pub(
        bus,
        E.VOICE_TRANSCRIPT_READY,
        text=text,
        language="de",
        confidence=confidence,
        addressed_to_nox=addressed,
        duration_ms=900,
        latency_ms=200,
    )


def _posture(bus: FakeBus) -> str:
    return bus.of(E.PET_STATE_CHANGED)[-1].payload["posture"]


async def test_the_figure_is_unsure_after_a_poorly_recognised_sentence_until_the_answer(pet):
    svc, bus, _ = pet
    assert _posture(bus) == ""
    await _pub(bus, E.VOICE_INPUT_STARTED)
    await _pub(bus, E.VOICE_INPUT_STOPPED)
    await _transcript(bus, 0.3)
    assert _posture(bus) == "unsure"
    await _pub(
        bus, E.AI_REQUEST_STARTED, request_id="r", provider="p", role="chat", mode="companion"
    )
    assert svc.snapshot().posture == "unsure"  # still thinking about what it heard
    await _pub(bus, E.TTS_STARTED, text="hi", channel="private", engine="e", utterance_id="u")
    assert svc.snapshot().posture == ""  # the answer settles it
    await _pub(bus, E.TTS_FINISHED, utterance_id="u")
    assert svc.snapshot().posture == ""  # and it does not come back


async def test_a_clearly_recognised_sentence_leaves_the_figure_sure(pet):
    svc, bus, _ = pet
    await _transcript(bus, 0.9)
    assert svc.snapshot().posture == ""
    await _transcript(bus, 0.2)
    assert svc.snapshot().posture == "unsure"
    await _transcript(bus, 0.95)
    assert svc.snapshot().posture == ""


async def test_what_was_not_meant_for_nox_changes_nothing(pet):
    svc, bus, _ = pet
    before = len(bus.of(E.PET_STATE_CHANGED))
    await _transcript(bus, 0.1, addressed=False)
    assert svc.snapshot().posture == ""
    assert len(bus.of(E.PET_STATE_CHANGED)) == before


@pytest.mark.parametrize("confidence", [None, "low", -1, 1.5, float("nan"), True, False])
async def test_a_confidence_that_is_not_a_probability_is_not_doubt(pet, confidence):
    svc, bus, _ = pet
    await _pub(bus, E.VOICE_TRANSCRIPT_READY, addressed_to_nox=True, confidence=confidence)
    assert svc.snapshot().posture == ""


async def test_doubt_ends_by_itself_and_a_new_sentence_ends_it_at_once():
    bus, state = FakeBus(), FakeState()
    svc = PetService(bus, state, tick_seconds=1000, unsure_for_s=0.02)
    await svc.start()
    await _transcript(bus, 0.2)
    assert svc.snapshot().posture == "unsure"
    await wait_until(lambda: svc.snapshot().posture == "", what="the doubt to pass")
    assert _posture(bus) == ""

    long = PetService(FakeBus(), FakeState(), tick_seconds=1000, unsure_for_s=60)
    await long.start()
    await _transcript(long._bus, 0.2)
    await _pub(long._bus, E.VOICE_INPUT_STARTED)
    assert long.snapshot().posture == ""
    await long.stop()
    await svc.stop()


async def test_a_question_waiting_for_an_answer_is_asking_until_it_is_answered(pet):
    svc, bus, _ = pet
    await _pub(bus, E.SECURITY_PERMISSION_REQUESTED, request_id="q1", tool="t", action="a")
    assert _posture(bus) == "asking"
    await _pub(bus, E.SECURITY_PERMISSION_REQUESTED, request_id="q2", tool="t", action="a")
    await _pub(bus, E.SECURITY_PERMISSION_DECIDED, request_id="q1", decision="allow")
    assert svc.snapshot().posture == "asking"  # one question is still open
    await _pub(bus, E.SECURITY_PERMISSION_DECIDED, request_id="q2", decision="deny")
    assert _posture(bus) == ""
    await _pub(bus, E.SECURITY_PERMISSION_DECIDED, request_id="never-asked", decision="allow")
    assert svc.snapshot().posture == ""


async def test_asking_shows_while_thinking_and_speaking_the_question(pet):
    svc, bus, _ = pet
    await _pub(
        bus, E.AI_REQUEST_STARTED, request_id="r", provider="p", role="chat", mode="companion"
    )
    await _pub(bus, E.SECURITY_PERMISSION_REQUESTED, request_id="q1", tool="t", action="a")
    assert svc.snapshot().posture == "asking"
    await _pub(
        bus, E.TTS_STARTED, text="Darf ich?", channel="private", engine="e", utterance_id="u"
    )
    assert svc.functional is PetFunctional.SPEAKING
    assert svc.snapshot().posture == "asking"


@pytest.mark.parametrize("functional", ["error", "muted", "privacy", "unavailable"])
async def test_a_state_with_a_pose_of_its_own_keeps_it(pet, functional):
    svc, bus, _ = pet
    await _pub(bus, E.SECURITY_PERMISSION_REQUESTED, request_id="q1", tool="t", action="a")
    await _transcript(bus, 0.1)
    await svc.set_functional(PetFunctional(functional))
    assert svc.snapshot().posture == ""


async def test_the_kill_switch_ends_every_posture(pet):
    svc, bus, _ = pet
    await _pub(bus, E.SECURITY_PERMISSION_REQUESTED, request_id="q1", tool="t", action="a")
    await _transcript(bus, 0.1)
    await _pub(bus, E.SECURITY_KILL_SWITCH, by="hotkey")
    await _pub(bus, E.SYSTEM_STARTED)
    assert svc.snapshot().posture == ""


async def test_the_posture_never_carries_words(pet):
    """It is a word like "unsure", chosen from a number: what was said never reaches it."""
    _, bus, _ = pet
    await _transcript(bus, 0.1, text="the secret plan")
    assert "secret" not in str(bus.of(E.PET_STATE_CHANGED)[-1].payload)
