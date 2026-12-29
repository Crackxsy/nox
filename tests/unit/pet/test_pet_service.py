from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import pytest

from nox.core.config import QuietHoursConfig
from nox.core.events import E, Event
from nox.core.state import EXPRESSIONS, Mood, PetFunctional
from nox.pet.service import ASKING_MAX_S, PetService, expression_for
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


async def test_a_cancelled_request_ends_the_thinking(pet):
    svc, bus, _ = pet
    await _pub(
        bus, E.AI_REQUEST_STARTED, request_id="r", provider="p", role="chat", mode="companion"
    )
    await _pub(bus, E.AI_REQUEST_CANCELLED, request_id="r", provider="p")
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


# ---- rest: a sleeping figure for a microphone that is off and for quiet hours --------------------


class _Wall:
    """The wall clock the pet reads, wound by hand (aware, local)."""

    def __init__(self, hour: int, minute: int = 0) -> None:
        self.now = datetime(2026, 1, 1, hour, minute).astimezone()

    def __call__(self) -> datetime:
        return self.now

    def advance(self, minutes: float) -> None:
        self.now += timedelta(minutes=minutes)


def _resting_pet(
    *, hour: int = 14, mic: list[bool] | None = None, quiet: bool = True
) -> tuple[PetService, FakeBus, _Wall, list[bool]]:
    bus, wall = FakeBus(), _Wall(hour)
    allowed = mic if mic is not None else [True]
    svc = PetService(
        bus,
        FakeState(),
        tick_seconds=1000,
        clock=wall,
        quiet_hours=QuietHoursConfig(start="23:00", end="08:00") if quiet else None,
        microphone_allowed=lambda: allowed[0],
    )
    return svc, bus, wall, allowed


async def test_an_awake_idle_nox_does_not_rest():
    svc, bus, _, _ = _resting_pet()
    await svc.start()
    assert svc.snapshot().rest == ""
    assert bus.of(E.PET_STATE_CHANGED)[-1].payload["rest"] == ""
    await svc.stop()


async def test_the_figure_is_told_when_quiet_hours_are_on_even_while_it_is_busy():
    svc, bus, wall, _ = _resting_pet(hour=23)
    await svc.start()
    await bus.publish(Event(name=E.VOICE_INPUT_STARTED))
    snap = svc.snapshot()
    assert (snap.rest, snap.quiet) == ("", True)
    wall.now = datetime(2026, 1, 2, 9, 0).astimezone()
    assert svc.snapshot().quiet is False
    await svc.stop()


async def test_the_figure_rests_while_the_microphone_is_off_and_wakes_when_it_is_back():
    svc, bus, _, mic = _resting_pet()
    await svc.start()
    mic[0] = False
    await bus.publish(Event(name=E.PRIVACY_CAPTURE_CHANGED, payload={"microphone": False}))
    assert bus.of(E.PET_STATE_CHANGED)[-1].payload["rest"] == "microphone_off"
    mic[0] = True
    await bus.publish(Event(name=E.PRIVACY_CAPTURE_CHANGED, payload={"microphone": True}))
    assert bus.of(E.PET_STATE_CHANGED)[-1].payload["rest"] == ""
    await svc.stop()


async def test_a_microphone_that_is_off_at_start_is_known_at_start():
    """The page connects after the core started and gets no past event: the state must say it."""
    svc, bus, _, _ = _resting_pet(mic=[False])
    await svc.start()
    assert bus.of(E.PET_STATE_CHANGED)[-1].payload["rest"] == "microphone_off"
    await svc.stop()


async def test_a_capture_event_that_changes_nothing_says_nothing():
    svc, bus, _, _ = _resting_pet()
    await svc.start()
    before = len(bus.of(E.PET_STATE_CHANGED))
    await bus.publish(Event(name=E.PRIVACY_CAPTURE_CHANGED, payload={"microphone": True}))
    assert len(bus.of(E.PET_STATE_CHANGED)) == before
    await svc.stop()


async def test_quiet_hours_put_an_idle_figure_to_sleep_but_not_in_the_middle_of_a_talk():
    svc, bus, wall, _ = _resting_pet(hour=23, quiet=True)
    await svc.start()
    # nothing has happened since the core started: it may sleep
    assert svc.snapshot().rest == "quiet_hours"
    await bus.publish(Event(name=E.VOICE_INPUT_STARTED))
    assert svc.snapshot().rest == ""  # busy
    await bus.publish(Event(name=E.VOICE_INPUT_STOPPED))
    assert svc.functional is PetFunctional.IDLE
    assert svc.snapshot().rest == ""  # idle, but a moment ago it was listening
    wall.advance(2)
    assert svc.snapshot().rest == ""
    wall.advance(1.5)
    assert svc.snapshot().rest == "quiet_hours"
    await svc.stop()


async def test_a_pat_wakes_a_figure_in_quiet_hours_for_a_while():
    svc, bus, wall, _ = _resting_pet(hour=23, quiet=True)
    await svc.start()
    assert svc.snapshot().rest == "quiet_hours"
    await bus.publish(Event(name=E.PET_INTERACTION, payload={"type": "click"}))
    assert svc.snapshot().rest == ""
    wall.advance(4)
    assert svc.snapshot().rest == "quiet_hours"
    await svc.stop()


async def test_no_quiet_hours_during_the_day_and_after_they_end():
    svc, _, wall, _ = _resting_pet(hour=14)
    await svc.start()
    assert svc.snapshot().rest == ""
    wall.now = datetime(2026, 1, 2, 8, 0).astimezone()
    assert svc.snapshot().rest == ""
    wall.now = datetime(2026, 1, 2, 7, 59).astimezone()
    assert svc.snapshot().rest == "quiet_hours"
    await svc.stop()


async def test_nothing_rests_without_quiet_hours_configured():
    svc, _, _, _ = _resting_pet(hour=3, quiet=False)
    await svc.start()
    assert svc.snapshot().rest == ""
    await svc.stop()


async def test_only_an_idle_nox_rests():
    svc, bus, _, mic = _resting_pet(mic=[False])
    await svc.start()
    assert svc.snapshot().rest == "microphone_off"
    await bus.publish(
        Event(
            name=E.AI_REQUEST_STARTED,
            payload={"request_id": "r", "provider": "p", "role": "chat", "mode": "companion"},
        )
    )
    assert svc.functional is PetFunctional.THINKING
    assert svc.snapshot().rest == ""
    await bus.publish(
        Event(
            name=E.AI_RESPONSE_READY,
            payload={"request_id": "r", "provider": "p", "text": "x", "latency_ms": 1},
        )
    )
    assert svc.snapshot().rest == "microphone_off"
    await svc.stop()


async def test_a_nod_is_movement_not_rest():
    svc, _, _, _ = _resting_pet(mic=[False])
    await svc.start()
    assert svc.snapshot().rest == "microphone_off"
    assert await svc.flash("happy", 0.9, 0.01)
    assert svc.snapshot().rest == ""
    await svc.stop()


async def test_the_push_to_talk_key_wakes_a_quiet_hours_sleep_before_the_microphone_opens():
    svc, bus, _, _ = _resting_pet(hour=23, quiet=True)
    await svc.start()
    assert svc.snapshot().rest == "quiet_hours"
    await bus.publish(Event(name=E.VOICE_PTT_PRESSED, payload={}))  # no voice.input_started yet
    assert svc.snapshot().rest == ""
    assert bus.of(E.PET_STATE_CHANGED)[-1].payload["rest"] == ""
    await svc.stop()


async def test_the_push_to_talk_key_does_not_pretend_a_microphone_that_is_off_is_on():
    svc, bus, _, _ = _resting_pet(hour=14, mic=[False], quiet=False)
    await svc.start()
    await bus.publish(Event(name=E.VOICE_PTT_PRESSED, payload={}))
    assert svc.snapshot().rest == "microphone_off"
    await svc.stop()


async def test_an_open_question_outranks_sleep_and_the_reason_stays_known():
    svc, bus, _, _ = _resting_pet(hour=14, mic=[False], quiet=False)
    await svc.start()
    assert svc.snapshot().rest == "microphone_off"
    await bus.publish(
        Event(name=E.SECURITY_PERMISSION_REQUESTED, payload={"request_id": "q1", "tool": "t"})
    )
    shown = bus.of(E.PET_STATE_CHANGED)[-1].payload
    # the page keeps the figure awake with the word "asking", and still writes why it would sleep
    assert (shown["posture"], shown["rest"]) == ("asking", "microphone_off")
    await bus.publish(
        Event(name=E.SECURITY_PERMISSION_DECIDED, payload={"request_id": "q1", "decision": "allow"})
    )
    shown = bus.of(E.PET_STATE_CHANGED)[-1].payload
    assert (shown["posture"], shown["rest"]) == ("", "microphone_off")
    await svc.stop()


async def test_quiet_hours_stay_known_while_a_question_is_open():
    svc, bus, _, _ = _resting_pet(hour=23, quiet=True)
    await svc.start()
    assert svc.snapshot().rest == "quiet_hours"
    await bus.publish(
        Event(name=E.SECURITY_PERMISSION_REQUESTED, payload={"request_id": "q1", "tool": "t"})
    )
    snap = svc.snapshot()
    assert (snap.posture, snap.rest, snap.quiet) == ("asking", "quiet_hours", True)
    await svc.stop()


def _question(request_id: str, *, expires_in_s: float | None, wall: _Wall) -> Event:
    payload: dict[str, object] = {"request_id": request_id, "tool": "t"}
    if expires_in_s is not None:
        payload["expires_at"] = (wall() + timedelta(seconds=expires_in_s)).isoformat()
    return Event(name=E.SECURITY_PERMISSION_REQUESTED, payload=payload)


async def test_an_open_question_ends_at_the_time_the_core_gave_it():
    # An aborted turn leaves a question nobody can answer; the core said when it lapses (about a
    # minute), so the figure must not wait for the ten-minute ceiling.
    svc, bus, wall, _ = _resting_pet(hour=14, mic=[False], quiet=False)
    await svc.start()
    await bus.publish(_question("q1", expires_in_s=0.05, wall=wall))
    assert svc.snapshot().posture == "asking"
    await asyncio.sleep(0.2)
    assert svc.snapshot().posture == ""
    shown = bus.of(E.PET_STATE_CHANGED)[-1].payload
    assert (shown["posture"], shown["rest"]) == ("", "microphone_off")  # asleep again, in words
    await svc.stop()


async def test_the_time_the_core_gave_never_extends_the_ceiling():
    svc, bus, wall, _ = _resting_pet(hour=14, quiet=False)
    await svc.start()
    for raw, expect in (
        (None, ASKING_MAX_S),
        ("not a time", ASKING_MAX_S),
        ((wall() + timedelta(days=2)).isoformat(), ASKING_MAX_S),
        ((wall() - timedelta(seconds=5)).isoformat(), 0.0),
    ):
        got = svc._question_lifetime({"expires_at": raw} if raw is not None else {})
        assert got == pytest.approx(expect, abs=1.0), raw
    await svc.stop()


async def test_a_question_that_lapsed_unanswered_does_not_hold_the_posture_of_the_next():
    svc, bus, wall, _ = _resting_pet(hour=14, quiet=False)
    await svc.start()
    await bus.publish(_question("q1", expires_in_s=0.05, wall=wall))
    await bus.publish(_question("q2", expires_in_s=30, wall=wall))
    await asyncio.sleep(0.2)
    assert svc.snapshot().posture == "asking"  # q2 is still open
    await bus.publish(
        Event(name=E.SECURITY_PERMISSION_DECIDED, payload={"request_id": "q2", "decision": "deny"})
    )
    assert svc.snapshot().posture == ""
    await svc.stop()
