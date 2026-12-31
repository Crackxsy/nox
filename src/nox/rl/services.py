"""Core-side services for the Rocket League companion.

A plugin worker has no SQLite or TTS access - the plugin API exposes only events, tools, state,
secrets and egress - so everything that needs the database, the voice layer or the AI router lives
here and reacts to the events the `rl` plugin emits over the bus.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Protocol

from nox.core.events import E, Event, EventBus
from nox.core.logging import get_logger
from nox.core.modes import (
    STRICTEST_PROFILE,
    ModeGuard,
    ModeSwitchError,
    close_after_failed_switch,
    profile_for,
    unseals,
)
from nox.core.state import Mode
from nox.data.rl_repos import (
    RlEventRepository,
    RlMatchRepository,
    RlReplayRepository,
    default_retain_until,
)
from nox.security.model import SEALING_PROFILES
from nox.voice.base import Channel, TtsRequest

log = get_logger(__name__)


class Speaker(Protocol):
    async def say(self, request: TtsRequest) -> None: ...


class ModeSetter(Protocol):
    """The subset of `SecurityEngine` the mode bridge needs."""

    def set_profile(self, profile_id: str, *, by: str) -> None: ...

    def active_profile(self) -> Any: ...


# ---- mode bridge ------------------------------------------------------------------


class RlModeBridge:
    """`game.detected`/`game.ended` -> `system.mode_changed`.

    Mirrors what the `mode.set` request does (mode + security profile + event), triggered by the
    plugin's game detector instead of a dashboard or voice request. Nobody can enter a PIN here, so
    where `guard` asks for one only the mode changes. The end of the game puts back the profile that
    was active before it, and leaves whatever was chosen during the game. The mode "work" only
    returns with a profile that closes cloud and memory. When the security profile
    does not switch, the published event says so instead of implying that it did.
    """

    def __init__(
        self, bus: EventBus, state: Any, security_engine: ModeSetter, guard: ModeGuard
    ) -> None:
        self._bus = bus
        self._state = state
        self._security = security_engine
        self._guard = guard
        self._unsubs: list[Any] = []
        self._previous_mode = "companion"
        self._previous_profile: str | None = None
        self._in_game = False
        #: The payload of a failed profile switch still to be reported.
        self._switch_failed: dict[str, Any] | None = None

    def start(self) -> None:
        self._unsubs = [
            self._bus.subscribe(E.GAME_DETECTED, self._on_detected),
            self._bus.subscribe(E.GAME_ENDED, self._on_ended),
            self._bus.subscribe(E.SYSTEM_MODE_CHANGED, self._on_mode_changed),
            self._bus.subscribe(E.PLUGIN_STOPPED, self._on_plugin_gone),
            self._bus.subscribe(E.PLUGIN_FAILED, self._on_plugin_gone),
        ]

    async def stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs = []

    async def _on_mode_changed(self, ev: Event) -> None:
        """A mode chosen while the game runs is the one to return to (the bridge's own events,
        with a reason starting "game.", are no choice)."""
        current = str(ev.payload.get("current") or "")
        own = str(ev.payload.get("reason") or "").startswith("game.")
        if not self._in_game or own or current in ("", "rocket_league"):
            return
        self._previous_mode = current
        self._previous_profile = str(self._security.active_profile().id)

    async def _on_detected(self, ev: Event) -> None:
        if str(ev.payload.get("game", "")) != "rocket_league":
            return
        self._in_game = True
        current = str(self._state.get("assistant.mode") or "companion")
        if current != "rocket_league":
            self._previous_mode = current
        await self._state.update("system.game_running", True, reason="game.detected")
        reason = self._enter_game_profile()
        # The mode "work" stays: it is what brings the work profile back after a restart.
        entered = current if current == Mode.WORK.value else "rocket_league"
        if entered == "rocket_league":
            await self._state.update("assistant.mode", entered, reason="game.detected")
        await self._bus.publish(
            Event(
                name=E.SYSTEM_MODE_CHANGED,
                payload={
                    "previous": self._previous_mode,
                    "current": entered,
                    "reason": reason,
                    "game_running": True,
                },
            )
        )
        await self._report_failed_switch()

    async def _on_ended(self, ev: Event) -> None:
        if str(ev.payload.get("game", "")) != "rocket_league":
            return
        self._in_game = False
        previous = str(self._state.get("assistant.mode") or "companion")
        current = self._previous_mode if previous == "rocket_league" else previous
        reason = "game.ended"
        if current == Mode.WORK.value:
            current, reason = self._resume_work(reason)
        elif str(self._security.active_profile().id) == "rocket_league":
            reason = self._mode_reason(reason, self._previous_profile or self._guard.baseline())
        await self._state.update("system.game_running", False, reason="game.ended")
        await self._state.update("assistant.mode", current, reason="game.ended")
        await self._bus.publish(
            Event(
                name=E.SYSTEM_MODE_CHANGED,
                payload={
                    "previous": previous,
                    "current": current,
                    "reason": reason,
                    "game_running": False,
                },
            )
        )
        await self._report_failed_switch()

    def _resume_work(self, trigger: str) -> tuple[str, str]:
        """The mode and reason after a game that returns to work: the work profile, else the
        strictest, and without either not the mode "work"."""
        if str(self._security.active_profile().id) in SEALING_PROFILES:
            return Mode.WORK.value, trigger
        reason = self._mode_reason(trigger, profile_for(Mode.WORK))
        if str(self._security.active_profile().id) not in SEALING_PROFILES:
            reason = self._mode_reason(trigger, STRICTEST_PROFILE)
        if str(self._security.active_profile().id) in SEALING_PROFILES:
            return Mode.WORK.value, reason
        return Mode.COMPANION.value, self._mode_reason(trigger, self._guard.baseline())

    async def _on_plugin_gone(self, ev: Event) -> None:
        # A stopped game plugin never says `game.ended`: the next mode switch releases the game.
        if ev.payload.get("plugin_id") == "rl":
            await self._state.update("system.game_running", False, reason=ev.name)

    async def _report_failed_switch(self) -> None:
        payload, self._switch_failed = self._switch_failed, None
        if payload is not None:
            await self._bus.publish(Event(name=E.SECURITY_PROFILE_SWITCH_FAILED, payload=payload))

    def _enter_game_profile(self) -> str:
        """Switch to the game profile unless that needs the PIN; returns the event's reason."""
        active = str(self._security.active_profile().id)
        if active != "rocket_league":
            self._previous_profile = active
        try:
            refused = self._guard.needs_pin(self._security, "rocket_league")
        except ModeSwitchError as exc:
            log.error("rl.profile_switch_failed", profile="rocket_league", error=str(exc))
            refused = True
            self._switch_failed = {"target": "rocket_league", "active": active, "closed": False}
        else:
            if refused:
                log.warning("security.mode_switch_needs_pin", mode="rocket_league", by="rl")
        if refused:
            return "game.detected; security profile unchanged"
        return self._mode_reason("game.detected", "rocket_league")

    def _mode_reason(self, trigger: str, profile_id: str) -> str:
        """The mode-change reason, including whether the security profile really switched.

        A failed switch leaves the permissions of the previous profile in place - or those of one
        that allows nothing more (`close_after_failed_switch`) - so the event says so rather than
        implying that the new mode's permissions are in force.
        """
        before = self._security.active_profile()
        if unseals(self._security, self._guard, profile_id):
            return f"{trigger}; security profile unchanged"
        try:
            self._security.set_profile(profile_id, by="rl")
        except Exception as exc:  # noqa: BLE001 - reported on the event, never swallowed
            log.error(
                "rl.profile_switch_failed",
                profile=profile_id,
                error=f"{type(exc).__name__}: {exc}",
            )
            closed = close_after_failed_switch(
                self._security,
                before=before,
                target=profile_id,
                guard=self._guard,
                by="rl",
            )
            self._switch_failed = {
                "target": profile_id,
                "active": str(self._security.active_profile().id),
                "closed": closed,
            }
            return f"{trigger}; security profile {'restricted' if closed else 'unchanged'}"
        return trigger


# ---- persistence -----------------------------------------------------------


class RlPersistenceService:
    """`rl.match_started/ended`, `rl.event`, `rl.replay_parsed` -> the `rl_*` tables.

    The plugin has no database access, so this is the only writer of match, event and replay rows.
    """

    def __init__(
        self,
        bus: EventBus,
        matches: RlMatchRepository,
        events: RlEventRepository,
        replays: RlReplayRepository,
        *,
        events_retain_days: int = 180,
        matches_retain_days: int = 365,
    ) -> None:
        self._bus = bus
        self._matches = matches
        self._events = events
        self._replays = replays
        self._events_retain_days = events_retain_days
        self._matches_retain_days = matches_retain_days
        self._unsubs: list[Any] = []
        # plugin-local match_id (per process lifetime) -> db row id
        self._match_ids: dict[int, int] = {}

    def start(self) -> None:
        self._unsubs = [
            self._bus.subscribe(E.RL_MATCH_STARTED, self._on_match_started),
            self._bus.subscribe(E.RL_MATCH_ENDED, self._on_match_ended),
            self._bus.subscribe(E.RL_EVENT, self._on_event),
            self._bus.subscribe(E.RL_REPLAY_PARSED, self._on_replay_parsed),
        ]

    async def stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs = []

    def _resolve_match_id(self, plugin_match_id: Any) -> int | None:
        if plugin_match_id is None:
            return None
        return self._match_ids.get(int(plugin_match_id))

    async def _on_match_started(self, ev: Event) -> None:
        plugin_id = ev.payload.get("match_id")
        row = self._matches.start()
        if plugin_id is not None:
            self._match_ids[int(plugin_id)] = row.id
        log.info("rl.match_opened", match_id=row.id)

    async def _on_match_ended(self, ev: Event) -> None:
        plugin_id = ev.payload.get("match_id")
        match_id = self._resolve_match_id(plugin_id)
        if match_id is None:
            return
        payload = ev.payload
        scores = payload.get("summary_short", "")
        self._matches.end(
            match_id,
            result=str(payload.get("result", "unknown")),
            summary_short=str(scores or payload.get("summary_short", "")),
            ended_reason="normal",
        )
        log.info("rl.match_closed", match_id=match_id)

    async def _on_event(self, ev: Event) -> None:
        payload = ev.payload
        match_id = self._resolve_match_id(payload.get("match_id"))
        retain_until = default_retain_until(self._events_retain_days)
        self._events.add(
            match_id=match_id,
            kind=str(payload.get("kind", "")),
            source=str(payload.get("source", "hud")),
            confidence=float(payload.get("confidence", 0.0)),
            payload=dict(payload.get("payload") or {}),
            retain_until=retain_until,
        )

    async def _on_replay_parsed(self, ev: Event) -> None:
        payload = ev.payload
        file_path = str(payload.get("file_path", ""))
        if not file_path:
            return
        header = dict(payload.get("header") or {})
        row = self._replays.upsert(
            file_path=file_path,
            file_hash="",
            parser_version=str(payload.get("parser_version", "")),
            parse_status=str(payload.get("parse_status", "failed")),
            header=header,
        )
        active = self._matches.active()
        if active is not None:
            self._replays.set_matched_match(row.id, active.id)
            self._matches.set_replay(active.id, row.id)


# ---- callout engine -----------------------------------------------------------------


class CalloutDecisionLike(Protocol):
    """What `RlCalloutService` needs from a decision: which rule fired, which prepared clip
    belongs to it, and the words to speak when that clip is not installed."""

    rule_id: str
    clip_id: str

    def text_for(self, language: str) -> str: ...


class CalloutEngineProtocol(Protocol):
    def evaluate(
        self, *, kind: str, source: str, confidence: float, payload: dict[str, Any] | None = None
    ) -> CalloutDecisionLike | None: ...


class RlCalloutService:
    """`rl.event` -> the rule engine -> `TtsRequest(channel=PRIVATE, prepared_clip=...)`.

    Callouts go to the private channel only, never into the stream. The request names the
    prepared clip and carries the callout's words in the speech language: the voice layer plays
    the clip when one is installed and speaks the words in the active voice when it is not (no
    clip ships with Nox), so a callout is not silent for want of a recording. `rl.callout` is
    published for a callout handed to the voice with the measured hand-over latency; a failed
    hand-over is logged instead, so the transparency log never claims a callout that did not
    happen.
    """

    def __init__(
        self,
        bus: EventBus,
        engine: CalloutEngineProtocol,
        speaker: Speaker | None,
        *,
        language: Callable[[], str] = lambda: "de",
        may_speak: Callable[[], bool] = lambda: True,
    ) -> None:
        self._bus = bus
        self._engine = engine
        self._speaker = speaker
        self._language = language
        #: Whether Nox may speak at all right now. A callout is spoken text now, so an owner who
        #: muted Nox hears nothing from it either (`nox.core.speech_policy`).
        self._may_speak = may_speak
        self._unsub: Any = None

    def start(self) -> None:
        self._unsub = self._bus.subscribe(E.RL_EVENT, self._on_event)

    async def stop(self) -> None:
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    async def _on_event(self, ev: Event) -> None:
        payload = ev.payload
        decision = self._engine.evaluate(
            kind=str(payload.get("kind", "")),
            source=str(payload.get("source", "hud")),
            confidence=float(payload.get("confidence", 0.0)),
            payload=dict(payload.get("payload") or {}),
        )
        if decision is None:
            return
        if self._speaker is None:
            log.info("rl.callout_unspoken", rule_id=decision.rule_id, reason="no speaker wired")
            return
        if not self._may_speak():
            log.info("rl.callout_unspoken", rule_id=decision.rule_id, reason="muted")
            return
        language = self._language()
        request = TtsRequest(
            utterance_id=uuid.uuid4().hex,
            text=decision.text_for(language),
            language=language,
            channel=Channel.PRIVATE,
            prepared_clip=decision.clip_id,
        )
        t0 = time.monotonic()
        try:
            await self._speaker.say(request)
        except Exception as exc:  # noqa: BLE001 - one failed callout must not stop the others
            log.warning(
                "rl.callout_failed",
                rule_id=decision.rule_id,
                clip_id=decision.clip_id,
                error=f"{type(exc).__name__}: {exc}",
            )
            return
        latency_ms = (time.monotonic() - t0) * 1000.0
        await self._bus.publish(
            Event(
                name=E.RL_CALLOUT,
                payload={
                    "match_id": payload.get("match_id"),
                    "clip_id": decision.clip_id,
                    "rule_id": decision.rule_id,
                    "latency_ms": latency_ms,
                },
            )
        )


# ---- post-match short summary ---------------------------------------------------------


class RlMatchAnnouncer:
    """`rl.match_ended` -> a one-to-two-sentence private spoken summary within a few seconds.

    Never a full breakdown mid-session. The text is dynamic, so this goes through normal synthesis
    rather than a prepared clip - still on the private channel only.
    """

    def __init__(self, bus: EventBus, speaker: Speaker | None) -> None:
        self._bus = bus
        self._speaker = speaker
        self._unsub: Any = None

    def start(self) -> None:
        self._unsub = self._bus.subscribe(E.RL_MATCH_ENDED, self._on_match_ended)

    async def stop(self) -> None:
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    async def _on_match_ended(self, ev: Event) -> None:
        summary = str(ev.payload.get("summary_short", "")).strip()
        if not summary or self._speaker is None:
            return
        request = TtsRequest(utterance_id=uuid.uuid4().hex, text=summary, channel=Channel.PRIVATE)
        try:
            await self._speaker.say(request)
        except Exception as exc:  # noqa: BLE001 - a failed summary must not break the bus handler
            log.warning("rl.match_summary_unspoken", error=f"{type(exc).__name__}: {exc}")


# ---- session summaries --------------------------------------------------------------


class AiRouterLike(Protocol):
    async def complete(self, request: Any) -> Any: ...


class VaultNoteWriter(Protocol):
    def write(self, *, session_started_at: datetime, text: str, match_ids: list[int]) -> str: ...


class RlSessionSummaryService:
    """Detailed session-end summary, generated only once `rocket_league` mode has fully ended.

    Queued rather than spoken mid-session, never fabricating pattern analysis it has no data for,
    and skipped entirely when no match was played.
    """

    def __init__(
        self,
        bus: EventBus,
        matches: RlMatchRepository,
        *,
        router: AiRouterLike | None = None,
        vault_writer: VaultNoteWriter | None = None,
    ) -> None:
        self._bus = bus
        self._matches = matches
        self._router = router
        self._vault_writer = vault_writer
        self._unsub: Any = None
        self._session_started_at: datetime | None = None

    def start(self) -> None:
        self._unsub = self._bus.subscribe(E.SYSTEM_MODE_CHANGED, self._on_mode_changed)

    async def stop(self) -> None:
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    async def _on_mode_changed(self, ev: Event) -> None:
        current = str(ev.payload.get("current", ""))
        previous = str(ev.payload.get("previous", ""))
        if current == "rocket_league" and self._session_started_at is None:
            self._session_started_at = datetime.now(UTC)
            return
        if previous == "rocket_league" and current != "rocket_league":
            started_at = self._session_started_at
            self._session_started_at = None
            if started_at is not None:
                await self._summarize_session(started_at)

    async def _summarize_session(self, started_at: datetime) -> None:
        matches = [m for m in self._matches.list_since(started_at) if m.ended_at is not None]
        if not matches:
            return  # no match was played: there is nothing to summarize
        wins = sum(1 for m in matches if m.result == "win")
        losses = sum(1 for m in matches if m.result == "loss")
        text = self._template_summary(matches, wins, losses)
        if self._router is not None:
            try:
                text = await self._ai_summary(matches, wins, losses) or text
            except Exception as exc:  # noqa: BLE001 - the factual template stays as the summary
                log.warning("rl.session_summary_ai_failed", error=f"{type(exc).__name__}: {exc}")
        for match in matches:
            self._matches.set_detailed_summary(match.id, text)
        if self._vault_writer is not None:
            try:
                self._vault_writer.write(
                    session_started_at=started_at, text=text, match_ids=[m.id for m in matches]
                )
            except Exception as exc:  # noqa: BLE001 - the summary is stored in the DB regardless
                log.warning("rl.session_summary_note_failed", error=f"{type(exc).__name__}: {exc}")

    def _template_summary(self, matches: list[Any], wins: int, losses: int) -> str:
        n = len(matches)
        record = f"{wins}W-{losses}L" if wins or losses else "result unknown"
        return (
            f"{n} match{'es' if n != 1 else ''} played ({record}). "
            "Deeper pattern analysis (recurring mistakes, MMR trend) is not available yet - only "
            "match facts and recorded events are reported."
        )

    async def _ai_summary(self, matches: list[Any], wins: int, losses: int) -> str | None:
        from nox.ai.base import AiRequest, AiRole, Message

        if self._router is None:  # pragma: no cover - only reached on a wiring mistake
            raise RuntimeError("no AI router wired for the session summary")
        facts = "\n".join(
            f"- match {m.id}: {m.result}, {m.score_self}-{m.score_opponent}" for m in matches
        )
        request = AiRequest(
            request_id=uuid.uuid4().hex,
            role=AiRole.BACKGROUND,
            mode="rocket_league",
            stream=False,
            messages=[
                Message(
                    role="system",
                    content=(
                        "Summarize this Rocket League session in 2-3 factual sentences (German). "
                        "Only use the facts given; never invent pattern insights you have no data "
                        "for; say plainly that deeper pattern analysis is not yet available."
                    ),
                ),
                Message(
                    role="user", content=f"{wins}W-{losses}L over {len(matches)} matches.\n{facts}"
                ),
            ],
        )
        response = await self._router.complete(request)
        return str(getattr(response, "text", "") or "") or None
