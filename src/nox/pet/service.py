"""PetService: maps system events to the pet's functional state, mood and expression and publishes
`pet.state_changed`. Pure event logic; rendering happens in ui/pet."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, time, timedelta
from typing import Any, Literal

from nox.core.config import QuietHoursConfig
from nox.core.events import E, Event, EventBus, PetStateChanged
from nox.core.logging import get_logger
from nox.core.speech_policy import in_quiet_hours
from nox.core.state import EXPRESSIONS, Mood, PetFunctional, StateManager
from nox.proactive.models import INTERRUPT_ELIGIBLE

log = get_logger(__name__)

# Baseline the mood decays towards when nothing happens (config `pet.mood_baseline` may override).
DEFAULT_BASELINE = Mood()
DECAY_PER_TICK = 0.02
#: A transcript recognised with less confidence than this makes the figure unsure
#: (`faster-whisper`: exp of the mean log-probability, so a clear sentence is well above it).
UNSURE_BELOW = 0.55
#: How long the figure stays unsure, unless the answer comes sooner.
UNSURE_FOR_S = 6.0
#: A question nobody answered still stops showing after this long (the question itself expires
#: earlier; this is for an answer event that never arrived).
ASKING_MAX_S = 600.0

Posture = Literal["", "unsure", "asking"]
#: How long Nox must have done nothing before the quiet hours put the figure to sleep: it does not
#: nod off between two sentences of a conversation at night.
QUIET_REST_AFTER = timedelta(minutes=3)

Rest = Literal["", "microphone_off", "quiet_hours"]

#: How long something that happened stays on the figure's face.
REACTION_S = 4.0
#: What a viewer can earn Funken for that is a reason to be excited; an ordinary message is not.
HYPE_REASONS = frozenset({"raid", "sub", "bit"})
#: Moments worth a face: event -> (expression, the payload values that count or None for all).
REACTIONS: Mapping[str, tuple[str, tuple[str, frozenset[object]] | None]] = {
    E.CLIP_SAVED: ("proud", None),
    E.CODING_SESSION_ENDED: ("celebrating", ("outcome", frozenset({"ended"}))),
    E.CODING_SESSION_FAILED: ("sad", None),
    E.STREAM_FUNKEN_AWARDED: ("hype", ("reason", HYPE_REASONS)),
    E.PROACTIVE_NOTIFICATION: ("curious", None),
}


def expression_for(functional: PetFunctional, mood: Mood, mode: str) -> tuple[str, float]:
    """Deterministic mapping functional state x mood x mode -> (expression, intensity)."""
    if functional is PetFunctional.UNAVAILABLE:
        return "sleeping", 0.3
    if functional is PetFunctional.ERROR:
        return "confused", 0.7
    if functional is PetFunctional.PRIVACY:
        return "shy", 0.5
    if functional is PetFunctional.MUTED:
        return "bored", 0.4
    if functional is PetFunctional.THINKING:
        return "thinking", 0.6
    if functional is PetFunctional.WORKING:
        return "coding" if mode == "coding" else "working", 0.6
    if functional is PetFunctional.SPEAKING:
        return ("excited", 0.8) if mood.mood > 0.75 else ("happy", 0.6)
    if functional is PetFunctional.LISTENING:
        return "curious", 0.6
    # idle: mood driven
    if mode == "stream":
        return "streaming", 0.5
    if mode == "rocket_league":
        return "coaching", 0.5
    if mood.energy < 0.25:
        return "sleeping", 0.4
    if mood.stress > 0.7:
        return "tilted", min(1.0, mood.stress)
    if mood.mood > 0.8:
        return "happy", 0.6
    if mood.mood < 0.3:
        return "sad", 0.5
    if mood.curiosity > 0.75:
        return "curious", 0.5
    return "normal", 0.5


class PetService:
    def __init__(
        self,
        bus: EventBus,
        state: StateManager,
        *,
        baseline: Mood | None = None,
        tick_seconds: float = 30.0,
        clock: Callable[[], datetime] | None = None,
        unsure_for_s: float = UNSURE_FOR_S,
        quiet_hours: QuietHoursConfig | None = None,
        microphone_allowed: Callable[[], bool] | None = None,
    ) -> None:
        self._bus = bus
        self._state = state
        #: The user's quiet hours and whether capture is allowed - read, never changed here. Both
        #: are states that already exist; the figure only shows them.
        self._quiet_hours = quiet_hours
        self._microphone_allowed = microphone_allowed
        self._active_at: datetime | None = None
        self._baseline = baseline or DEFAULT_BASELINE
        self._tick = tick_seconds
        self._clock = clock or (lambda: datetime.now(UTC))
        self._functional = PetFunctional.IDLE
        self._mood = Mood()
        self._unsubs: list[Callable[[], None]] = []
        self._task: asyncio.Task[None] | None = None
        self._thinking = False
        self._speaking = False
        self._muted = False
        self._safe_mode = False
        self._privacy_zone = False
        #: An expression shown for a moment instead of the derived one (`flash`).
        self._flash: tuple[str, float] | None = None
        self._flash_task: asyncio.Task[None] | None = None
        #: Posture: a low-confidence transcript (until the timer ends it or the answer begins),
        #: and the permission questions waiting for an answer.
        self._unsure_for_s = unsure_for_s
        self._unsure = False
        self._unsure_task: asyncio.Task[None] | None = None
        self._asking: dict[str, asyncio.Task[None]] = {}
        self._last_rest: str = ""

    # -- lifecycle ---------------------------------------------------------------------------------
    async def start(self) -> None:
        sub = self._bus.subscribe
        self._unsubs = [
            sub(E.VOICE_PTT_PRESSED, self._on_ptt_pressed),
            sub(E.VOICE_INPUT_STARTED, self._on_input_started),
            sub(E.VOICE_INPUT_STOPPED, self._on_input_stopped),
            sub(E.VOICE_MUTED, self._on_muted),
            sub(E.AI_REQUEST_STARTED, self._on_ai_started),
            sub(E.AI_RESPONSE_READY, self._on_ai_ready),
            sub(E.AI_REQUEST_FAILED, self._on_ai_failed),
            sub(E.AI_REQUEST_CANCELLED, self._on_ai_cancelled),
            sub(E.TTS_STARTED, self._on_tts_started),
            sub(E.TTS_FINISHED, self._on_tts_done),
            sub(E.TTS_INTERRUPTED, self._on_tts_done),
            sub(E.SECURITY_KILL_SWITCH, self._on_kill),
            sub(E.SYSTEM_STARTED, self._on_system_started),
            sub(E.SYSTEM_HEALTH_CHANGED, self._on_health),
            sub(E.PET_INTERACTION, self._on_interaction),
            sub("privacy.zone_changed", self._on_zone),
            sub(E.VOICE_TRANSCRIPT_READY, self._on_transcript),
            sub(E.SECURITY_PERMISSION_REQUESTED, self._on_question),
            sub(E.SECURITY_PERMISSION_DECIDED, self._on_answer),
            sub(E.PRIVACY_CAPTURE_CHANGED, self._on_capture),
            *(sub(name, self._on_moment) for name in REACTIONS),
        ]
        self._task = asyncio.create_task(self._mood_loop(), name="pet-mood")
        await self._emit(reason="start")

    async def stop(self) -> None:
        for u in self._unsubs:
            u()
        self._unsubs.clear()
        if self._task:
            self._task.cancel()
            self._task = None
        if self._flash_task:
            self._flash_task.cancel()
            self._flash_task = None
        self._flash = None
        self._clear_posture()

    # -- public -----------------------------------------------------------------------------------
    @property
    def functional(self) -> PetFunctional:
        return self._functional

    @property
    def mood(self) -> Mood:
        return self._mood

    def snapshot(self) -> PetStateChanged:
        expression, intensity = expression_for(self._functional, self._mood, self._mode())
        if self._flash is not None and not self._blocked():
            expression, intensity = self._flash
        return PetStateChanged(
            functional=self._functional.value,
            mood=self._mood.model_dump(),
            expression=expression,
            intensity=intensity,
            posture=self.posture(),
            rest=self.rest(),
            quiet=self._in_quiet_hours(),
        )

    def rest(self) -> Rest:
        """Why the figure sleeps while Nox is idle, or "".

        Only an idle Nox rests: anything it is doing wakes the figure at once, and nothing here
        waits for the figure. A flash (a nod for a moment) is movement, so it is not a rest either.
        The reason is a word the page also writes out; sleeping is never the only sign.
        """
        if self._functional is not PetFunctional.IDLE or self._flash is not None:
            return ""
        # A posture does not hide the reason: the page keeps the figure awake for an open question
        # and writes "microphone off" next to it, so the word stays true and visible.
        if self._microphone_allowed is not None and not self._microphone_allowed():
            return "microphone_off"
        if self._in_quiet_hours() and self._idle_for() >= QUIET_REST_AFTER:
            return "quiet_hours"
        return ""

    def _in_quiet_hours(self) -> bool:
        if self._quiet_hours is None:
            return False
        local: time = self._clock().astimezone().time()
        return in_quiet_hours(self._quiet_hours, local)

    def _idle_for(self) -> timedelta:
        if self._active_at is None:
            return QUIET_REST_AFTER  # nothing has happened since the core started
        return self._clock() - self._active_at

    def posture(self) -> Posture:
        """A posture held on top of the state, or "".

        A question waiting for an answer is asking, whatever else Nox is doing short of an error,
        a mute, a zone or the kill switch (those have a pose and a word of their own). Unsure
        only shows while Nox has not started to answer: the answer settles it.
        """
        if self._functional in (
            PetFunctional.ERROR,
            PetFunctional.MUTED,
            PetFunctional.PRIVACY,
            PetFunctional.UNAVAILABLE,
        ):
            return ""
        if self._asking:
            return "asking"
        if self._unsure and self._functional in (
            PetFunctional.IDLE,
            PetFunctional.LISTENING,
            PetFunctional.THINKING,
        ):
            return "unsure"
        return ""

    def _clear_posture(self) -> None:
        self._unsure = False
        for task in [self._unsure_task, *self._asking.values()]:
            if task is not None:
                task.cancel()
        self._unsure_task = None
        self._asking.clear()

    async def flash(self, expression: str, intensity: float, seconds: float) -> bool:
        """Show `expression` for `seconds`, then what Nox is really doing again. Not while the
        figure shows that Nox is stopped, muted or in a privacy zone."""
        if self._blocked() or expression not in EXPRESSIONS:
            return False
        if self._flash_task is not None:
            self._flash_task.cancel()
        self._flash = (expression, intensity)
        await self._emit(reason="flash")
        self._flash_task = asyncio.create_task(self._end_flash(seconds), name="pet-flash")
        return True

    async def _end_flash(self, seconds: float) -> None:
        await asyncio.sleep(seconds)
        self._flash = None
        await self._emit(reason="flash.end")

    async def set_functional(self, functional: PetFunctional, *, reason: str = "") -> None:
        if functional is self._functional:
            return
        self._functional = functional
        self._active_at = self._clock()
        await self._emit(reason=reason)

    # -- handlers ----------------------------------------------------------------------------------
    async def _on_ptt_pressed(self, _: Event) -> None:
        """The push-to-talk key is somebody asking for Nox: the quiet-hours sleep ends now, not
        when the microphone has opened. A microphone that is not allowed keeps the figure asleep -
        its word ("microphone off") is true until it is."""
        self._active_at = self._clock()
        if self.snapshot().rest != self._last_rest:
            await self._emit(reason="voice.ptt_pressed")

    async def _on_input_started(self, _: Event) -> None:
        self._drop_unsure()  # something new is being said: the last doubt is over
        if self._blocked():
            return
        await self.set_functional(PetFunctional.LISTENING, reason="voice.input_started")

    async def _on_input_stopped(self, _: Event) -> None:
        if self._blocked():
            return
        if not self._thinking and not self._speaking:
            await self.set_functional(PetFunctional.IDLE, reason="voice.input_stopped")

    async def _on_muted(self, ev: Event) -> None:
        self._muted = bool(ev.payload.get("muted", False))
        await self._recompute("voice.muted")

    async def _on_ai_started(self, _: Event) -> None:
        self._thinking = True
        if not self._blocked():
            await self.set_functional(PetFunctional.THINKING, reason="ai.request_started")

    async def _on_ai_ready(self, _: Event) -> None:
        self._thinking = False
        self._nudge(mood=+0.03, curiosity=+0.02)
        if not self._speaking:
            await self._recompute("ai.response_ready")

    async def _on_ai_cancelled(self, _: Event) -> None:
        self._thinking = False
        if not self._speaking:
            await self._recompute("ai.request_cancelled")

    async def _on_ai_failed(self, ev: Event) -> None:
        self._thinking = False
        if ev.payload.get("fallback_to"):
            return  # router continues with a fallback provider
        self._nudge(stress=+0.05, mood=-0.03)
        if not self._blocked():
            await self.set_functional(PetFunctional.ERROR, reason="ai.request_failed")
            asyncio.get_running_loop().call_later(
                3.0, lambda: asyncio.create_task(self._recompute("error.timeout"))
            )

    async def _on_tts_started(self, _: Event) -> None:
        self._speaking = True
        self._drop_unsure()  # the answer is here
        if not self._blocked():
            await self.set_functional(PetFunctional.SPEAKING, reason="tts.started")

    async def _on_tts_done(self, _: Event) -> None:
        self._speaking = False
        await self._recompute("tts.done")

    async def _on_kill(self, _: Event) -> None:
        self._safe_mode = True
        self._clear_posture()
        self._thinking = self._speaking = False
        await self.set_functional(PetFunctional.UNAVAILABLE, reason="security.kill_switch")

    async def _on_system_started(self, _: Event) -> None:
        self._safe_mode = False
        await self._recompute("system.started")

    async def _on_health(self, ev: Event) -> None:
        if ev.payload.get("component") == "core" and ev.payload.get("status") == "unavailable":
            await self.set_functional(PetFunctional.UNAVAILABLE, reason="health")

    async def _on_interaction(self, ev: Event) -> None:
        kind = ev.payload.get("type", "click")
        self._active_at = self._clock()
        if kind == "click":
            self._nudge(affection=+0.05, attention=+0.1, mood=+0.02)
        elif kind == "drag":
            self._nudge(stress=+0.03, attention=+0.1)
        elif kind == "feed":
            # A treat is worth more than a pat and it lifts the thing a pat cannot: energy. The pet
            # window turns the same event into a few seconds of the eating pose.
            self._nudge(affection=+0.12, mood=+0.08, energy=+0.10, stress=-0.04)
        await self._emit(reason=f"pet.interaction:{kind}")

    async def _on_moment(self, ev: Event) -> None:
        """Something happened that is worth a face (`REACTIONS`). Not in the quiet hours, not
        while the microphone is off (the face would hide that word), and `flash` keeps a stopped,
        muted or zoned figure as it is."""
        expression, only = REACTIONS[ev.name]
        if only is not None and ev.payload.get(only[0]) not in only[1]:
            return
        # only what may break into anything is a fright; a reminder or a finished task is not
        if ev.name == E.PROACTIVE_NOTIFICATION and ev.payload.get("priority") in INTERRUPT_ELIGIBLE:
            expression = "scared"
        if self._in_quiet_hours() or self.rest() == "microphone_off":
            return
        await self.flash(expression, 0.9, REACTION_S)

    async def _on_transcript(self, ev: Event) -> None:
        """Only how sure the recognition was - never what was said - decides the posture."""
        if not ev.payload.get("addressed_to_nox", False):
            return
        confidence = ev.payload.get("confidence")
        unsure = (
            isinstance(confidence, int | float)
            and not isinstance(confidence, bool)
            and 0.0 <= confidence < UNSURE_BELOW
        )
        was = self._drop_unsure()
        self._unsure = bool(unsure)
        if unsure:
            self._unsure_task = asyncio.create_task(self._end_unsure(), name="pet-unsure")
        if was or unsure:
            await self._emit(reason="voice.transcript_ready")

    def _drop_unsure(self) -> bool:
        """Forget being unsure; True if the figure was."""
        if self._unsure_task is not None:
            self._unsure_task.cancel()
            self._unsure_task = None
        was, self._unsure = self._unsure, False
        return was

    async def _end_unsure(self) -> None:
        await asyncio.sleep(self._unsure_for_s)
        self._unsure_task = None
        if self._unsure:
            self._unsure = False
            await self._emit(reason="unsure.timeout")

    async def _on_question(self, ev: Event) -> None:
        request_id = str(ev.payload.get("request_id", ""))
        if not request_id or request_id in self._asking:
            return
        self._asking[request_id] = asyncio.create_task(
            self._forget_question(request_id, self._question_lifetime(ev.payload)),
            name="pet-asking",
        )
        await self._emit(reason="security.permission_requested")

    def _question_lifetime(self, payload: Mapping[str, Any]) -> float:
        """How long a question can still be open: until the `expires_at` the core sent with it
        (the question becomes "no" then), at most `ASKING_MAX_S`. Without a readable time, the
        longest."""
        raw = payload.get("expires_at")
        if isinstance(raw, str) and raw:
            try:
                expires = datetime.fromisoformat(raw)
            except ValueError:
                return ASKING_MAX_S
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=UTC)
            return min(ASKING_MAX_S, max(0.0, (expires - self._clock()).total_seconds()))
        return ASKING_MAX_S

    async def _forget_question(self, request_id: str, lifetime_s: float = ASKING_MAX_S) -> None:
        await asyncio.sleep(lifetime_s)
        if self._asking.pop(request_id, None) is not None:
            await self._emit(reason="asking.timeout")

    async def _on_answer(self, ev: Event) -> None:
        task = self._asking.pop(str(ev.payload.get("request_id", "")), None)
        if task is not None:
            task.cancel()
            await self._emit(reason="security.permission_decided")

    async def _on_capture(self, _: Event) -> None:
        # The microphone was switched, or something took capture away: show it at once rather
        # than at the next mood tick.
        if self.snapshot().rest != self._last_rest:
            await self._emit(reason="privacy.capture_changed")

    async def _on_zone(self, ev: Event) -> None:
        self._privacy_zone = bool(ev.payload.get("active", False))
        await self._recompute("privacy.zone_changed")

    # -- internals ---------------------------------------------------------------------------------
    def _blocked(self) -> bool:
        return self._safe_mode or self._muted or self._privacy_zone

    def _mode(self) -> str:
        try:
            return str(self._state.get("assistant.mode"))
        except Exception:  # state may not be ready during tests
            return "companion"

    async def _recompute(self, reason: str) -> None:
        if self._safe_mode:
            target = PetFunctional.UNAVAILABLE
        elif self._privacy_zone:
            target = PetFunctional.PRIVACY
        elif self._muted:
            target = PetFunctional.MUTED
        elif self._speaking:
            target = PetFunctional.SPEAKING
        elif self._thinking:
            target = PetFunctional.THINKING
        else:
            target = PetFunctional.IDLE
        await self.set_functional(target, reason=reason)

    def _nudge(self, **deltas: float) -> None:
        data: dict[str, Any] = self._mood.model_dump()
        for key, delta in deltas.items():
            data[key] = max(0.0, min(1.0, data[key] + delta))
        self._mood = Mood(**data)

    async def _mood_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(self._tick)
                self.decay_once()
                await self._emit(reason="mood.tick")
        except asyncio.CancelledError:
            pass

    def decay_once(self) -> None:
        data = self._mood.model_dump()
        base = self._baseline.model_dump()
        for key, value in data.items():
            target = base[key]
            if value > target:
                data[key] = max(target, value - DECAY_PER_TICK)
            elif value < target:
                data[key] = min(target, value + DECAY_PER_TICK)
        self._mood = Mood(**data)

    async def _emit(self, *, reason: str) -> None:
        snap = self.snapshot()
        self._last_rest = snap.rest
        assert snap.expression in EXPRESSIONS
        try:
            await self._state.update("assistant.pet_functional", snap.functional, reason=reason)
            await self._state.update("assistant.expression", snap.expression, reason=reason)
            await self._state.update(
                "assistant.expression_intensity", snap.intensity, reason=reason
            )
            await self._state.update("assistant.mood", snap.mood, reason=reason)
        except Exception as exc:  # state manager failures must not break the pet
            log.warning("pet.state_update_failed", error=str(exc))
        await self._bus.publish(
            Event(name=E.PET_STATE_CHANGED, payload=snap.model_dump(), source="pet")
        )
