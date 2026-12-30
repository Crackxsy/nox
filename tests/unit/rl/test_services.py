"""Core-side services (nox.rl.services): mode bridge, DB persistence, the callout engine's
private-channel-only contract, post-match announcer, and session-end summary skip-if-empty
behavior."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nox.core.bus import AsyncEventBus
from nox.core.events import E, Event
from nox.core.modes import ModeGuard, guard_for
from nox.core.state import NoxState
from nox.core.statemgr import NoxStateManager
from nox.data.db import Database
from nox.data.repos import StateCheckpointRepository
from nox.data.rl_repos import RlEventRepository, RlMatchRepository, RlReplayRepository
from nox.paths import PROFILES_DIR
from nox.rl.services import (
    RlCalloutService,
    RlMatchAnnouncer,
    RlModeBridge,
    RlPersistenceService,
    RlSessionSummaryService,
)
from nox.security.profiles import YamlProfileProvider
from nox.voice.base import Channel, TtsRequest


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "nox.db")
    database.migrate()
    yield database
    database.close()


@pytest.fixture
def bus() -> AsyncEventBus:
    return AsyncEventBus()


PROFILES = YamlProfileProvider(PROFILES_DIR)


class FakeSecurityEngine:
    def __init__(self, active: str = "companion") -> None:
        self.active = active
        self.calls: list[tuple[str, str]] = []

    def set_profile(self, profile_id: str, *, by: str) -> None:
        self.calls.append((profile_id, by))
        self.active = profile_id

    def active_profile(self) -> Any:
        return PROFILES.get(self.active)


def _guard(baseline: str = "companion", *, pin: bool = True) -> ModeGuard:
    """The guard of a core with the shipped profiles and `baseline` configured."""
    security = SimpleNamespace(profiles=PROFILES, gate=SimpleNamespace(is_required=lambda: pin))
    config = SimpleNamespace(
        security=SimpleNamespace(
            profile=baseline,
            egress_allowlist=["api.anthropic.com:443"],
            loopback_allowlist=["127.0.0.1:11434"],
        )
    )
    return guard_for(security, config)


class FakeSpeaker:
    def __init__(self) -> None:
        self.said: list[TtsRequest] = []

    async def say(self, request: TtsRequest) -> None:
        self.said.append(request)


class FakeEngine:
    """`CalloutEngineProtocol`: always fires a fixed decision, for `RlCalloutService` tests."""

    class _Decision:
        rule_id = "rl.callout.test"
        clip_id = "test_clip"

        def text_for(self, language: str) -> str:
            return {"de": "Testansage.", "en": "Test callout."}[language]

    def evaluate(self, **_kwargs: Any) -> Any:
        return self._Decision()


async def test_mode_bridge_transitions_to_rocket_league_on_game_detected(
    bus: AsyncEventBus,
) -> None:
    state = NoxStateManager(bus, StateCheckpointRepository(Database(":memory:")), state=NoxState())
    engine = FakeSecurityEngine()
    bridge = RlModeBridge(bus, state, engine, _guard())
    bridge.start()
    seen: list[Event] = []
    bus.subscribe(E.SYSTEM_MODE_CHANGED, lambda ev: seen.append(ev))

    await bus.publish(Event(name=E.GAME_DETECTED, payload={"game": "rocket_league"}))
    assert state.get("assistant.mode") == "rocket_league"
    assert seen and seen[-1].payload["current"] == "rocket_league"
    assert seen[-1].payload["game_running"] is True
    assert ("rocket_league", "rl") in engine.calls

    await bus.publish(
        Event(name=E.GAME_ENDED, payload={"game": "rocket_league", "duration_s": 5.0})
    )
    assert state.get("assistant.mode") != "rocket_league"
    assert seen[-1].payload["game_running"] is False


async def test_persistence_service_opens_and_closes_matches_and_records_events(
    bus: AsyncEventBus, db: Database
) -> None:
    matches = RlMatchRepository(db)
    events = RlEventRepository(db)
    replays = RlReplayRepository(db)
    service = RlPersistenceService(bus, matches, events, replays)
    service.start()

    await bus.publish(Event(name=E.RL_MATCH_STARTED, payload={"match_id": 1}))
    active = matches.active()
    assert active is not None

    await bus.publish(
        Event(
            name=E.RL_EVENT,
            payload={
                "match_id": 1,
                "kind": "boost_low",
                "source": "hud",
                "confidence": 0.9,
                "payload": {},
            },
        )
    )
    assert len(events.list_for_match(active.id)) == 1

    await bus.publish(
        Event(
            name=E.RL_MATCH_ENDED,
            payload={"match_id": 1, "result": "win", "summary_short": "Win 3-1."},
        )
    )
    closed = matches.get(active.id)
    assert closed is not None
    assert closed.ended_at is not None
    assert closed.result == "win"


async def test_replay_parsed_links_to_the_active_match(bus: AsyncEventBus, db: Database) -> None:
    matches = RlMatchRepository(db)
    events = RlEventRepository(db)
    replays = RlReplayRepository(db)
    service = RlPersistenceService(bus, matches, events, replays)
    service.start()

    await bus.publish(Event(name=E.RL_MATCH_STARTED, payload={"match_id": 1}))
    await bus.publish(
        Event(
            name=E.RL_REPLAY_PARSED,
            payload={
                "replay_id": 0,
                "file_path": "C:/r/x.replay",
                "parse_status": "ok",
                "header": {"map": "cs_p"},
            },
        )
    )
    row = replays.get_by_path("C:/r/x.replay")
    assert row is not None
    active = matches.active()
    assert active is not None
    assert row.matched_match_id == active.id
    assert matches.get(active.id).replay_id == row.id


async def test_callout_service_only_ever_speaks_on_the_private_channel(bus: AsyncEventBus) -> None:
    speaker = FakeSpeaker()
    service = RlCalloutService(bus, FakeEngine(), speaker)
    service.start()
    await bus.publish(
        Event(
            name=E.RL_EVENT,
            payload={
                "match_id": 1,
                "kind": "boost_low",
                "source": "hud",
                "confidence": 0.9,
                "payload": {},
            },
        )
    )
    assert len(speaker.said) == 1
    assert speaker.said[0].channel is Channel.PRIVATE
    assert speaker.said[0].prepared_clip == "test_clip"


@pytest.mark.parametrize(("language", "words"), [("de", "Testansage."), ("en", "Test callout.")])
async def test_callout_carries_its_words_in_the_speech_language(
    bus: AsyncEventBus, language: str, words: str
) -> None:
    """The clip may not be installed; the words are what the voice layer speaks instead."""
    speaker = FakeSpeaker()
    service = RlCalloutService(bus, FakeEngine(), speaker, language=lambda: language)
    service.start()
    await bus.publish(
        Event(
            name=E.RL_EVENT,
            payload={"match_id": 1, "kind": "demo", "source": "hud", "confidence": 0.9},
        )
    )
    request = speaker.said[0]
    assert (request.text, request.language, request.prepared_clip) == (words, language, "test_clip")


async def test_callout_language_is_read_when_the_callout_fires(bus: AsyncEventBus) -> None:
    speaker = FakeSpeaker()
    chosen = ["de"]
    service = RlCalloutService(bus, FakeEngine(), speaker, language=lambda: chosen[0])
    service.start()
    event = Event(
        name=E.RL_EVENT, payload={"match_id": 1, "kind": "demo", "source": "hud", "confidence": 0.9}
    )
    await bus.publish(event)
    chosen[0] = "en"
    await bus.publish(event)
    assert [r.language for r in speaker.said] == ["de", "en"]


async def test_match_announcer_speaks_the_short_summary_privately(bus: AsyncEventBus) -> None:
    speaker = FakeSpeaker()
    announcer = RlMatchAnnouncer(bus, speaker)
    announcer.start()
    await bus.publish(
        Event(name=E.RL_MATCH_ENDED, payload={"match_id": 1, "summary_short": "Win 3-1."})
    )
    assert len(speaker.said) == 1
    assert speaker.said[0].channel is Channel.PRIVATE
    assert speaker.said[0].text == "Win 3-1."


async def test_session_summary_is_skipped_when_no_matches_were_played(
    bus: AsyncEventBus, db: Database
) -> None:
    matches = RlMatchRepository(db)
    service = RlSessionSummaryService(bus, matches)
    service.start()
    await bus.publish(
        Event(
            name=E.SYSTEM_MODE_CHANGED,
            payload={"previous": "companion", "current": "rocket_league"},
        )
    )
    await bus.publish(
        Event(
            name=E.SYSTEM_MODE_CHANGED,
            payload={"previous": "rocket_league", "current": "companion"},
        )
    )
    # Nothing to assert on the DB side directly (no vault writer wired); the important behavior is
    # that this never raises when no matches exist - covered by not raising here.


async def test_session_summary_writes_a_templated_summary_without_fabricating_patterns(
    bus: AsyncEventBus, db: Database
) -> None:
    matches = RlMatchRepository(db)
    service = RlSessionSummaryService(bus, matches, router=None)
    service.start()
    await bus.publish(
        Event(
            name=E.SYSTEM_MODE_CHANGED,
            payload={"previous": "companion", "current": "rocket_league"},
        )
    )
    row = matches.start(started_at=datetime.now(UTC))
    matches.end(row.id, score_self=3, score_opponent=1, result="win")
    await bus.publish(
        Event(
            name=E.SYSTEM_MODE_CHANGED,
            payload={"previous": "rocket_league", "current": "companion"},
        )
    )
    updated = matches.get(row.id)
    assert updated is not None
    assert "not available yet" in updated.summary_detailed
    # No internal identifiers ever reach text the user reads or hears.
    assert "Spec" not in updated.summary_detailed


# -- fail-closed security -------------------------------------------------------------------------


class BrokenSecurityEngine(FakeSecurityEngine):
    """A security engine whose profile switch fails, as a misconfigured profile set would."""

    def set_profile(self, profile_id: str, *, by: str) -> None:
        raise RuntimeError(f"profile {profile_id!r} cannot be applied")


async def test_failed_profile_switch_is_reported_on_the_mode_event(bus: AsyncEventBus) -> None:
    """The mode may still change, but nobody is told the game-mode permissions are in force."""
    state = NoxStateManager(bus, StateCheckpointRepository(Database(":memory:")), state=NoxState())
    bridge = RlModeBridge(bus, state, BrokenSecurityEngine(), _guard())
    bridge.start()
    seen: list[Event] = []
    bus.subscribe(E.SYSTEM_MODE_CHANGED, lambda ev: seen.append(ev))

    await bus.publish(Event(name=E.GAME_DETECTED, payload={"game": "rocket_league"}))

    assert seen[-1].payload["current"] == "rocket_league"
    assert seen[-1].payload["reason"] == "game.detected; security profile unchanged"


async def test_successful_profile_switch_says_so(bus: AsyncEventBus) -> None:
    state = NoxStateManager(bus, StateCheckpointRepository(Database(":memory:")), state=NoxState())
    bridge = RlModeBridge(bus, state, FakeSecurityEngine(), _guard())
    bridge.start()
    seen: list[Event] = []
    bus.subscribe(E.SYSTEM_MODE_CHANGED, lambda ev: seen.append(ev))

    await bus.publish(Event(name=E.GAME_DETECTED, payload={"game": "rocket_league"}))

    assert seen[-1].payload["reason"] == "game.detected"


GAME = {"game": "rocket_league"}


def _bridge(
    bus: AsyncEventBus, engine: FakeSecurityEngine, baseline: str, *, pin: bool = True
) -> tuple[NoxStateManager, list[Event]]:
    state = NoxStateManager(bus, StateCheckpointRepository(Database(":memory:")), state=NoxState())
    RlModeBridge(bus, state, engine, _guard(baseline, pin=pin)).start()
    seen: list[Event] = []
    bus.subscribe(E.SYSTEM_MODE_CHANGED, lambda ev: seen.append(ev))
    return state, seen


@pytest.mark.parametrize(
    ("configured", "during_game"),
    [("offline", "offline"), ("work", "work"), ("companion", "rocket_league")],
)
async def test_a_game_never_loosens_the_configured_profile(
    bus: AsyncEventBus, configured: str, during_game: str
) -> None:
    engine = FakeSecurityEngine(configured)
    state, seen = _bridge(bus, engine, configured)

    await bus.publish(Event(name=E.GAME_DETECTED, payload=GAME))
    assert (state.get("assistant.mode"), engine.active) == ("rocket_league", during_game)
    unchanged = "; security profile unchanged" if during_game == configured else ""
    assert seen[-1].payload["reason"] == f"game.detected{unchanged}"

    await bus.publish(Event(name=E.GAME_ENDED, payload=GAME))
    assert engine.active == configured
    assert seen[-1].payload["game_running"] is False


async def test_the_game_end_restores_the_profile_that_was_active(bus: AsyncEventBus) -> None:
    engine = FakeSecurityEngine("stream")
    _bridge(bus, engine, "companion")

    await bus.publish(Event(name=E.GAME_DETECTED, payload=GAME))
    await bus.publish(Event(name=E.GAME_DETECTED, payload=GAME))
    assert engine.active == "rocket_league"

    await bus.publish(Event(name=E.GAME_ENDED, payload=GAME))
    assert engine.active == "stream"


async def test_the_game_end_restores_a_strict_profile_where_no_pin_is_in_force(
    bus: AsyncEventBus,
) -> None:
    engine = FakeSecurityEngine("offline")
    _bridge(bus, engine, "offline", pin=False)

    await bus.publish(Event(name=E.GAME_DETECTED, payload=GAME))
    await bus.publish(Event(name=E.GAME_ENDED, payload=GAME))
    assert engine.active == "offline"


async def test_the_game_end_keeps_a_mode_chosen_during_the_game(bus: AsyncEventBus) -> None:
    engine = FakeSecurityEngine("companion")
    state, seen = _bridge(bus, engine, "companion")

    await bus.publish(Event(name=E.GAME_DETECTED, payload=GAME))
    await state.update("assistant.mode", "stream", reason="test")
    engine.active = "stream"
    await bus.publish(Event(name=E.GAME_ENDED, payload=GAME))

    assert (state.get("assistant.mode"), engine.active) == ("stream", "stream")
    assert seen[-1].payload["previous"] == seen[-1].payload["current"] == "stream"
    assert seen[-1].payload["game_running"] is False


class SilentSpeaker:
    """A speaker whose playback fails, e.g. because the private output device is gone."""

    async def say(self, request: TtsRequest) -> None:
        raise RuntimeError("no output device")


async def test_a_callout_nobody_heard_is_not_published_as_a_callout(
    bus: AsyncEventBus, db: Database
) -> None:
    service = RlCalloutService(bus, FakeEngine(), SilentSpeaker())
    service.start()
    callouts: list[Event] = []
    bus.subscribe(E.RL_CALLOUT, lambda ev: callouts.append(ev))

    await bus.publish(
        Event(name=E.RL_EVENT, payload={"kind": "goal", "source": "hud", "confidence": 0.9})
    )

    assert callouts == []


async def test_a_spoken_callout_is_published(bus: AsyncEventBus) -> None:
    service = RlCalloutService(bus, FakeEngine(), FakeSpeaker())
    service.start()
    callouts: list[Event] = []
    bus.subscribe(E.RL_CALLOUT, lambda ev: callouts.append(ev))

    await bus.publish(
        Event(name=E.RL_EVENT, payload={"kind": "goal", "source": "hud", "confidence": 0.9})
    )

    assert len(callouts) == 1
    assert callouts[0].payload["clip_id"] == "test_clip"


async def test_a_muted_nox_says_no_callout(bus: AsyncEventBus) -> None:
    speaker = FakeSpeaker()
    allowed = [False]
    service = RlCalloutService(bus, FakeEngine(), speaker, may_speak=lambda: allowed[0])
    service.start()
    event = Event(
        name=E.RL_EVENT, payload={"match_id": 1, "kind": "demo", "source": "hud", "confidence": 0.9}
    )
    await bus.publish(event)
    assert speaker.said == []
    allowed[0] = True
    await bus.publish(event)
    assert len(speaker.said) == 1


class NoWayBack(FakeSecurityEngine):
    def set_profile(self, profile_id: str, *, by: str) -> None:
        if profile_id == "companion":
            raise KeyError(profile_id)
        super().set_profile(profile_id, by=by)


async def _play_one_game(bus: AsyncEventBus, engine: FakeSecurityEngine, guard: ModeGuard) -> Any:
    state = NoxStateManager(bus, StateCheckpointRepository(Database(":memory:")), state=NoxState())
    RlModeBridge(bus, state, engine, guard).start()
    seen: list[Event] = []
    failed: list[Event] = []
    bus.subscribe(E.SYSTEM_MODE_CHANGED, lambda ev: seen.append(ev))
    bus.subscribe(E.SECURITY_PROFILE_SWITCH_FAILED, lambda ev: failed.append(ev))
    await bus.publish(Event(name=E.GAME_DETECTED, payload=GAME))
    await bus.publish(Event(name=E.GAME_ENDED, payload=GAME))
    return seen[-1].payload["reason"], [ev.payload for ev in failed]


async def test_a_game_end_that_cannot_restore_adds_no_permission(bus: AsyncEventBus) -> None:
    engine = NoWayBack("companion")

    reason, failed = await _play_one_game(bus, engine, _guard())

    # offline allows more than the game profile, so it stays
    assert engine.active == "rocket_league"
    assert reason == "game.ended; security profile unchanged"
    assert failed == [{"target": "companion", "active": "rocket_league", "closed": False}]


async def test_a_game_end_that_cannot_restore_closes_where_that_adds_nothing(
    bus: AsyncEventBus,
) -> None:
    shipped = {name: PROFILES.get(name) for name in PROFILES.available()}
    shipped["offline"] = shipped["rocket_league"].model_copy(
        update={"id": "offline", "memory_writes_allowed": False}
    )

    class Own(NoWayBack):
        def active_profile(self) -> Any:
            return shipped[self.active]

    engine = Own("companion")

    reason, failed = await _play_one_game(
        bus, engine, replace(_guard(), profile=shipped.__getitem__)
    )

    assert engine.active == "offline"
    assert reason == "game.ended; security profile restricted"
    assert failed == [{"target": "companion", "active": "offline", "closed": True}]
