"""`ProactiveService.notify(kind, priority, text)`: the one place every unsolicited-notification
caller in Nox goes through (mirrors `SpeechPolicy`'s "one gate" shape for). Routes to TTS (via the
orchestrator's `Speaker`), a pet expression nudge (via `NoxState.update`), a dashboard toast
(`proactive.notification` event) and the remote channel (same event - the telegram plugin,, decides
on its own allow-list whether to forward it; that decision is out of this package's scope). hard
floor: `UrgentCategory.SECURITY` / `DATA_LOSS` always produce a visible toast even when speech is
muted - "never mute" in the epic summary means the *visual* channel is never filtered, not that a
mute setting is silently overridden for audio (that would violate the "Klappe halten" F11 hard-
stop). Only audio is gated by `SpeechPolicy.may_speak("urgent")`, and that call denies only on mute
(see `nox.core.speech_policy`).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Protocol
from uuid import uuid4

from nox.core.config import NoxConfig
from nox.core.logging import get_logger
from nox.core.speech_policy import SpeechPolicy, in_quiet_hours
from nox.proactive.attention import InterruptionBudget, effective_ceiling, is_focus_mode
from nox.proactive.feedback import FeedbackWeights
from nox.proactive.models import (
    INTERRUPT_ELIGIBLE,
    AttentionDecision,
    Channel,
    NotificationRecord,
    NotifyKind,
    ProactiveStatus,
    UrgentCategory,
)
from nox.proactive.store import NotificationStore
from nox.proactive.timing import TimingLearner

log = get_logger(__name__)

#: How often old notices are deleted while the core keeps running.
PURGE_INTERVAL = timedelta(hours=24)


class StateReader(Protocol):
    def get(self, path: str) -> object: ...

    async def update(self, path: str, value: object, *, reason: str = "") -> int: ...


class Speaker(Protocol):
    """The subset of `nox.core.orchestrator.Speaker`/`WorkerSpeaker` this service needs."""

    async def say(self, text: str, *, language: str = "de") -> None: ...


class ProactiveService:
    def __init__(
        self,
        *,
        state: StateReader,
        config: NoxConfig,
        speech_policy: SpeechPolicy,
        publish_event: Callable[[str, dict[str, object]], Awaitable[None]],
        speaker: Speaker | None = None,
        clock: Callable[[], datetime] | None = None,
        budget: InterruptionBudget | None = None,
        timing: TimingLearner | None = None,
        feedback: FeedbackWeights | None = None,
        store: NotificationStore | None = None,
    ) -> None:
        self._state = state
        self._config = config
        self._speech_policy = speech_policy
        self._publish_event = publish_event
        self._speaker = speaker
        self._clock = clock or (lambda: datetime.now().astimezone())
        self._budget = budget or InterruptionBudget(clock=self._clock)
        self._timing = timing or TimingLearner()
        pcfg = config.proactive
        self._feedback = feedback or FeedbackWeights(
            min_weight=pcfg.feedback_min_weight,
            max_weight=pcfg.feedback_max_weight,
            step=pcfg.feedback_step,
        )
        # `store or ...` used to silently replace a freshly-constructed, still-empty `store` here:
        # `NotificationStore` has `__len__`, so a caller-supplied store with 0 records so far (e.g.
        # `nox.proactive.install.install`'s db-backed store, right after boot) was falsy and got
        # swapped for a brand-new in-memory one -.
        self._store = (
            store if store is not None else NotificationStore(limit=pcfg.notification_store_limit)
        )
        self._purged_at: datetime | None = None

    # ---- public API -----------------------------------------------------------------------

    @property
    def timing(self) -> TimingLearner:
        return self._timing

    @property
    def feedback(self) -> FeedbackWeights:
        return self._feedback

    @property
    def store(self) -> NotificationStore:
        return self._store

    def purge_expired(self) -> None:
        """Apply the configured notification retention. A failure is logged, never raised: it
        must not get in the way of the notice or status request that triggered it."""
        self._purged_at = self._clock()
        try:
            self._store.purge_expired(
                retention_days=self._config.proactive.notifications_retention_days
            )
        except Exception as exc:  # noqa: BLE001 - retried at the next interval
            log.warning("proactive.purge_failed", error=type(exc).__name__)

    def _purge_if_due(self) -> None:
        if self._purged_at is None or self._clock() - self._purged_at >= PURGE_INTERVAL:
            self.purge_expired()

    def only_the_person_dismisses(self, notification_id: str) -> bool:
        """Whether this is a security or data-loss notice."""
        record = self._store.get(notification_id)
        return (
            record is not None and record.kind == "urgent" and record.priority in INTERRUPT_ELIGIBLE
        )

    async def dismiss(self, notification_id: str) -> bool:
        """`proactive.notification.dismiss`. Publishes `proactive.notification.dismissed`
        only on an actual state change (unknown id / already-dismissed id -> no event, matching
        `_gate_hint`'s "no event for a no-op" shape elsewhere in this service).

        A security or data-loss notice is never dismissed here: this is what a tool call reaches.
        The person takes its toast away in the dashboard."""
        if self.only_the_person_dismisses(notification_id):
            log.warning("proactive.dismiss_refused", id=notification_id)
            return False
        dismissed = self._store.dismiss(notification_id)
        if dismissed:
            await self._publish_event("proactive.notification.dismissed", {"id": notification_id})
        return dismissed

    def status(self) -> ProactiveStatus:
        self._purge_if_due()
        mode = str(self._state.get("assistant.mode"))
        quiet = in_quiet_hours(self._config.attention.quiet_hours, self._clock().time())
        return ProactiveStatus(
            enabled=self._config.proactive.enabled,
            focus_mode=is_focus_mode(self._config.attention, mode),
            quiet_hours=quiet,
            effective_ceiling=effective_ceiling(self._config.attention, mode),
            interruptions_used_this_hour=self._budget.used(),
            interruptions_budget=self._config.attention.interruptions_per_hour,
            recent=self._store.list_recent(20),
        )

    async def notify(
        self,
        kind: NotifyKind,
        priority: str,
        text: str,
        *,
        context_key: str = "",
        speak: bool = True,
    ) -> AttentionDecision:
        """`speak=False` keeps a notice off the speakers whatever the gates say: for text that
        must not be heard on stream, a login code for instance. A reminder and an ordinary hint
        decide about speech themselves. With proactivity off, only security and data-loss notices
        still appear, unspoken."""
        self._purge_if_due()
        category = UrgentCategory(priority) if kind == "urgent" else None
        if not self._config.proactive.enabled:
            if category not in INTERRUPT_ELIGIBLE:
                return await self._suppress(kind, priority, "proactive_disabled")
            speak = False
        if category is not None:
            if category in INTERRUPT_ELIGIBLE:
                return await self._notify_interrupt_eligible(category, text, speak=speak)
            if category is UrgentCategory.REMINDER:
                return await self._notify_reminder(text)
            return await self._notify_lesser_urgent(category, text, context_key, speak=speak)
        return await self._notify_hint(priority, text, context_key)

    # ---- URGENT: security / data-loss (may interrupt) ---------------------------

    async def _notify_interrupt_eligible(
        self, category: UrgentCategory, text: str, *, speak: bool = True
    ) -> AttentionDecision:
        speak_allowed = speak and self._speech_policy.may_speak("urgent")[0]
        spoken = False
        failure = ""
        if speak_allowed:
            # exemption: URGENT itself is not announced first - it IS the time-critical
            # callout the announce rule exists to make way for.
            spoken, _announced, failure = await self._speak(text, announce=False)
        channel: Channel = "speech+toast" if spoken else "toast"
        record = self._record(
            kind="urgent",
            priority=category.value,
            text=text,
            channel=channel,
            spoken=spoken,
            announced=False,
            suppressed_reason=failure,
        )
        await self._touch_pet_expression(urgent=True)
        await self._publish_notification(record)
        # Never suppressed: the toast/expression/event above always fire regardless of mute.
        return AttentionDecision(allowed=True, reason="ok", channel=channel, announced=False)

    # ---- URGENT: a reminder the user set (spoken when speaking is allowed, toast always) -----

    async def _notify_reminder(self, text: str) -> AttentionDecision:
        """The user asked for this callout at this time, so the hint gate (density, budget,
        timing learner) does not apply; mute and quiet zones still do, because they are about
        where the voice may be heard, not about how often Nox volunteers something."""
        speak_allowed, reason = self._speech_policy.may_speak("proactive")
        spoken = False
        announced = False
        suppressed = "" if speak_allowed else reason
        if speak_allowed:
            spoken, announced, failure = await self._speak(text)
            suppressed = failure or suppressed
        channel: Channel = "speech+toast" if spoken else "toast"
        record = self._record(
            kind="urgent",
            priority=UrgentCategory.REMINDER.value,
            text=text,
            channel=channel,
            spoken=spoken,
            announced=announced,
            suppressed_reason=suppressed,
        )
        await self._touch_pet_expression(urgent=False)
        await self._publish_notification(record)
        return AttentionDecision(allowed=True, reason="ok", channel=channel, announced=announced)

    # ---- URGENT: resources / task_result (visible warning, not an interruption) -----------

    async def _notify_lesser_urgent(
        self, category: UrgentCategory, text: str, context_key: str, *, speak: bool = True
    ) -> AttentionDecision:
        _ceiling, allow_speech, reason = self._gate_hint(context_key)
        if not speak:
            allow_speech, reason = False, "toast_only"
        spoken = False
        announced = False
        failure = ""
        if allow_speech:
            spoken, announced, failure = await self._speak(text)
            if spoken:
                self._budget.record()
        channel: Channel = "speech+toast" if spoken else "toast"
        record = self._record(
            kind="urgent",
            priority=category.value,
            text=text,
            channel=channel,
            spoken=spoken,
            announced=announced,
            suppressed_reason=failure if allow_speech else reason,
        )
        await self._touch_pet_expression(urgent=False)
        await self._publish_notification(record)
        # A "lesser URGENT" is, by definition, always at least a visible warning - never
        # fully suppressed, only its speech may be held back.
        return AttentionDecision(allowed=True, reason="ok", channel=channel, announced=announced)

    # ---- ordinary proactive hints ----------------------------------------------------------

    async def _notify_hint(self, priority: str, text: str, context_key: str) -> AttentionDecision:
        """`priority` is expected to be one of `nox.proactive.models.HintPriority`
        (`"low" | "normal" | "high"`); kept as `str` here so `notify` has one signature for both
        the URGENT-category and plain-hint-priority domains."""
        _ceiling, allow_speech, reason = self._gate_hint(context_key)
        if not allow_speech:
            return await self._suppress("proactive", priority, reason, context_key=context_key)
        if self._config.proactive.timing_learner_enabled:
            hour = self._clock().hour
            if not self._timing.prefers_now(hour):
                return await self._suppress(
                    "proactive", priority, "timing_learner", context_key=context_key
                )
        spoken, announced, failure = await self._speak(text)
        if spoken:
            self._budget.record()
        channel: Channel = "speech+toast" if spoken else "toast"
        record = self._record(
            kind="proactive",
            priority=priority,
            text=text,
            channel=channel,
            spoken=spoken,
            announced=announced,
            suppressed_reason=failure,
        )
        await self._touch_pet_expression(urgent=False)
        await self._publish_notification(record)
        return AttentionDecision(allowed=True, reason="ok", channel=channel, announced=announced)

    # ---- shared gating / plumbing -----------------------------------------------------------

    def _gate_hint(self, context_key: str) -> tuple[int, bool, str]:
        """Returns `(density_ceiling, allowed, reason)`. `density_ceiling` (0..5, per-mode
        dial) only decides focus-mode (0 = no proactive hints at all); the actual hourly
        interruption cap is the separate `attention.interruptions_per_hour` count ("interruption
        budget"), not the 0..5 dial - the two are different units."""
        mode = str(self._state.get("assistant.mode"))
        density = effective_ceiling(self._config.attention, mode)
        allowed, reason = self._speech_policy.may_speak("proactive")
        if not allowed:
            return density, False, reason
        if density <= 0:
            return density, False, "focus_mode"
        if not self._budget.allow(self._config.attention.interruptions_per_hour):
            return density, False, "interruption_budget"
        if context_key:
            weight = self._feedback.weight(context_key)
            # A weight below 1.0 probabilistically thins repeat hints for a noisy context, without
            # ever fully silencing it (weight is clamped >= feedback_min_weight, never 0).
            if weight < 1.0 and (hash((context_key, self._clock().minute)) % 100) / 100 >= weight:
                return density, False, "feedback_weight"
        return density, True, "ok"

    async def _speak(self, text: str, *, announce: bool = True) -> tuple[bool, bool, str]:
        """`(spoken, announced, failure)`. A voice that fails (worker timeout, device gone)
        never aborts the notice: it is still recorded and published afterwards."""
        if self._speaker is None:
            return False, False, ""
        announced = False
        try:
            if announce:
                announced = await self._announce()
            await self._speaker.say(text)
        except Exception as exc:  # noqa: BLE001 - fall back to the toast, never lose it
            log.warning("proactive.unspoken", error=type(exc).__name__)
            return False, announced, f"speech failed: {type(exc).__name__}"
        return True, announced, ""

    async def _announce(self) -> bool:
        if not self._config.proactive.announce_before_speaking or self._speaker is None:
            return False
        name = self._config.identity.name or "Nox"
        await self._speaker.say(f"{name}:")
        return True

    async def _touch_pet_expression(self, *, urgent: bool) -> None:
        expression = "scared" if urgent else "curious"
        try:
            await self._state.update("assistant.expression", expression, reason="proactive.notify")
        except Exception:  # noqa: BLE001 - a pet-expression nudge must never break a notification
            log.debug("proactive.pet_expression_failed", expression=expression)

    def _record(
        self,
        *,
        kind: NotifyKind,
        priority: str,
        text: str,
        channel: str,
        spoken: bool,
        announced: bool,
        suppressed_reason: str = "",
    ) -> NotificationRecord:
        record = NotificationRecord(
            id=uuid4().hex,
            kind=kind,
            priority=priority,
            text=text,
            channel=channel,
            spoken=spoken,
            announced=announced,
            suppressed_reason=suppressed_reason,
        )
        self._store.add(record)
        return record

    async def _publish_notification(self, record: NotificationRecord) -> None:
        await self._publish_event(
            "proactive.notification",
            {
                "kind": record.kind,
                "priority": record.priority,
                "text": record.text,
                "channel": record.channel,
                "spoken": record.spoken,
                "announced": record.announced,
            },
        )

    async def _suppress(
        self, kind: NotifyKind, priority: str, reason: str, *, context_key: str = ""
    ) -> AttentionDecision:
        self._record(
            kind=kind,
            priority=priority,
            text="",
            channel="suppressed",
            spoken=False,
            announced=False,
            suppressed_reason=reason,
        )
        await self._publish_event(
            "proactive.suppressed", {"kind": kind, "priority": priority, "reason": reason}
        )
        return AttentionDecision(allowed=False, reason=reason, channel="suppressed")
