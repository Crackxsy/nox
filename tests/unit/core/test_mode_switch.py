"""A mode switch changes mode and profile together, and never loosens a restriction for free."""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from types import SimpleNamespace
from typing import Any, cast

import pytest

from nox.core.events import E, Event
from nox.core.mode_intents import ModeGate
from nox.core.modes import (
    SHIPPED_DIGESTS,
    ModeGuard,
    ModePinRequiredError,
    ModeSwitchError,
    _digest,
    guard_for,
    profile_for,
    refusal_sentence,
)
from nox.core.modes import (
    switch_mode as switch_mode_as_asked,
)
from nox.core.state import Mode
from nox.paths import PROFILES_DIR
from nox.security.model import Decision, Profile, ProfileRule
from nox.security.profiles import YamlProfileProvider

#: Every switch here is the person's own; the ones Nox makes by itself are covered in
#: tests/unit/security/test_seal_holds.py.
switch_mode = partial(switch_mode_as_asked, by_person=True)


def _profile(profile_id: str, **fields: Any) -> Profile:
    return Profile(id=profile_id, **{"rules": [], **fields})


PROFILES = {
    "companion": _profile("companion"),
    "coding": _profile("coding", filesystem_roots=["~/Projects"]),
    "stream": _profile("stream"),
    "research": _profile("research"),
    "offline": _profile("offline", cloud_allowed=False),
    "work": _profile("work", cloud_allowed=False, memory_writes_allowed=False),
}


class State:
    def __init__(self) -> None:
        self.mode = "idle"

    def get(self, _path: str) -> str:
        return self.mode

    async def update(self, _path: str, value: str, *, reason: str) -> None:
        self.mode = value


class Engine:
    def __init__(self, active: str = "companion", *, broken: bool = False) -> None:
        self.active = active
        self.broken = broken

    def set_profile(self, profile_id: str, *, by: str) -> None:
        if self.broken:
            raise KeyError(profile_id)
        self.active = profile_id

    def active_profile(self) -> Profile:
        return PROFILES[self.active]


class Bus:
    def __init__(self) -> None:
        self.events: list[Event] = []

    async def publish(self, event: Event) -> None:
        self.events.append(event)


def guard(baseline: str = "companion", *, pin: bool = True) -> ModeGuard:
    return ModeGuard(
        profile=PROFILES.__getitem__,
        baseline=lambda: baseline,
        pin_required=lambda: pin,
        egress=tuple,
        loopback=tuple,
    )


async def test_a_profile_that_cannot_be_loaded_keeps_the_mode() -> None:
    state, bus = State(), Bus()
    with pytest.raises(ModeSwitchError):
        await switch_mode(state, Engine(broken=True), bus, Mode.CODING, by="t", guard=guard())
    assert state.mode == "idle"
    assert [event.name for event in bus.events] == [E.SECURITY_PROFILE_SWITCH_FAILED]


@pytest.mark.parametrize(("start", "mode"), [("offline", Mode.COMPANION), ("work", Mode.STREAM)])
async def test_leaving_a_restricted_setup_needs_the_pin(start: str, mode: Mode) -> None:
    state, engine = State(), Engine(start)
    with pytest.raises(ModePinRequiredError):
        await switch_mode(state, engine, Bus(), mode, by="voice", guard=guard(start))
    assert (state.mode, engine.active) == ("idle", start)


async def test_an_authorised_switch_goes_through() -> None:
    engine = Engine("offline")
    await switch_mode(
        State(), engine, Bus(), Mode.COMPANION, by="t", guard=guard("offline"), authorised=True
    )
    assert engine.active == "companion"


async def test_without_a_pin_nothing_is_gated() -> None:
    engine = Engine("offline")
    await switch_mode(
        State(), engine, Bus(), Mode.COMPANION, by="t", guard=guard("offline", pin=False)
    )
    assert engine.active == "companion"


async def test_every_mode_stays_one_click_away_on_the_default_setup() -> None:
    engine, state = Engine(), State()
    for mode in (Mode.CODING, Mode.COMPANION, Mode.CODING, Mode.STREAM, Mode.RESEARCH, Mode.FOCUS):
        await switch_mode(state, engine, Bus(), mode, by="t", guard=guard())
        assert state.mode == mode.value


async def test_an_unreadable_baseline_does_not_open_a_restricted_setup() -> None:
    with pytest.raises(ModePinRequiredError):
        await switch_mode(
            State(), Engine("offline"), Bus(), Mode.COMPANION, by="t", guard=guard("gone")
        )


@pytest.mark.parametrize("language", ["de", "en"])
async def test_a_spoken_switch_that_is_refused_says_so(language: str) -> None:
    async def switch(mode: Mode) -> str:
        return await switch_mode(
            State(), Engine("offline"), Bus(), mode, by="voice", guard=guard("offline")
        )

    gate = ModeGate(
        switch=switch,
        current_mode=lambda: "companion",
        stream_plugins=list,
        sealed=lambda: False,
    )
    said = await gate.handle("lass uns streamen", language)
    assert said is not None and "PIN" in said


def _rule(rule_id: str, decision: str, tool: str = "shell*") -> ProfileRule:
    return ProfileRule(id=rule_id, tool=tool, decision=Decision(decision))


GLOBAL_EGRESS = ("api.example.com:443",)


def _needs_pin(configured: dict[str, Any], target: dict[str, Any]) -> bool:
    profiles = {"own": _profile("own", **configured), "companion": _profile("companion", **target)}
    own = ModeGuard(
        profile=profiles.__getitem__,
        baseline=lambda: "own",
        pin_required=lambda: True,
        egress=lambda: GLOBAL_EGRESS,
        loopback=lambda: ("127.0.0.1:11434",),
    )
    engine = SimpleNamespace(active_profile=lambda: profiles["own"])
    return own.needs_pin(cast("Any", engine), "companion")


@pytest.mark.parametrize(
    ("configured", "target"),
    [
        # an empty list with cloud allowed is the global list
        ({"egress_allowlist": ["home.example.com:443"]}, {}),
        ({"egress_allowlist": ["none"]}, {}),
        ({"egress_allowlist": ["none"]}, {"egress_allowlist": ["api.example.com:443"]}),
        ({}, {"egress_allowlist": ["other.example.com:443"]}),
        ({}, {"loopback_allowlist": ["127.0.0.1:4455"]}),
        ({}, {"calendar_feeds": True}),
        ({"rules": [_rule("a", "deny")]}, {}),
        ({"rules": [_rule("a", "confirm")]}, {}),
        ({"rules": [_rule("a", "deny")]}, {"rules": [_rule("a", "confirm")]}),
        ({}, {"rules": [_rule("a", "allow")]}),
        # a rule put in front takes over from the restriction behind it
        (
            {"rules": [_rule("a", "deny")]},
            {"rules": [_rule("b", "confirm", "*"), _rule("a", "deny")]},
        ),
        (
            {"rules": [_rule("a", "allow", "git*"), _rule("b", "deny", "*")]},
            {"rules": [_rule("b", "deny", "*"), _rule("a", "allow", "*")]},
        ),
    ],
)
def test_anything_that_allows_more_needs_the_pin(
    configured: dict[str, Any], target: dict[str, Any]
) -> None:
    assert _needs_pin(configured, target)


@pytest.mark.parametrize(
    ("configured", "target"),
    [
        ({}, {}),
        ({}, {"egress_allowlist": ["none"]}),
        ({}, {"egress_allowlist": ["API.example.com:443"]}),
        ({}, {"loopback_allowlist": ["127.0.0.1:11434"]}),  # already on the global list
        ({"calendar_feeds": True}, {}),
        ({"rules": [_rule("a", "confirm")]}, {"rules": [_rule("z", "deny")]}),
        ({"rules": [_rule("a", "allow")]}, {}),
    ],
)
def test_an_equal_or_stricter_profile_is_free(
    configured: dict[str, Any], target: dict[str, Any]
) -> None:
    assert not _needs_pin(configured, target)


def _shipped(baseline: str) -> tuple[ModeGuard, YamlProfileProvider]:
    provider = YamlProfileProvider(PROFILES_DIR)
    security = SimpleNamespace(profiles=provider, gate=SimpleNamespace(is_required=lambda: True))
    config = SimpleNamespace(
        security=SimpleNamespace(
            profile=baseline,
            egress_allowlist=["api.anthropic.com:443"],
            loopback_allowlist=["127.0.0.1:11434"],
        )
    )
    return guard_for(security, config), provider


@pytest.mark.parametrize("current", ["companion", "coding", "stream", "research", "rocket_league"])
@pytest.mark.parametrize("mode", list(Mode))
def test_the_shipped_everyday_modes_need_no_pin_on_the_default_setup(
    current: str, mode: Mode
) -> None:
    shipped, provider = _shipped("companion")
    engine = SimpleNamespace(active_profile=lambda: provider.get(current))
    assert not shipped.needs_pin(cast("Any", engine), profile_for(mode))


@pytest.mark.parametrize("baseline", ["offline", "work", "coding"])
def test_the_shipped_exception_holds_for_the_default_setup_only(baseline: str) -> None:
    shipped, provider = _shipped(baseline)
    engine = SimpleNamespace(active_profile=lambda: provider.get(baseline))
    assert shipped.needs_pin(cast("Any", engine), "companion")


def test_the_digests_match_the_shipped_profiles() -> None:
    provider = YamlProfileProvider(PROFILES_DIR)
    actual = {name: _digest(provider.get(name)) for name in provider.available()}
    assert actual == SHIPPED_DIGESTS


def _without_deny(profile: Profile) -> Profile:
    rules = [rule for rule in profile.rules if rule.decision is not Decision.DENY]
    assert len(rules) < len(profile.rules)
    return profile.model_copy(update={"rules": rules})


def _with_deny(profile: Profile) -> Profile:
    return profile.model_copy(update={"rules": [_rule("own", "deny"), *profile.rules]})


def _offline_egress(profile: Profile) -> Profile:
    return profile.model_copy(update={"egress_allowlist": ["none"]})


@pytest.mark.parametrize(
    ("changed", "change", "current", "mode"),
    [
        ("stream", _without_deny, "companion", Mode.STREAM),
        ("companion", _with_deny, "companion", Mode.STREAM),
        ("companion", _offline_egress, "companion", Mode.STREAM),
        ("coding", _with_deny, "coding", Mode.STREAM),
        (
            "research",
            lambda p: p.model_copy(update={"egress_allowlist": ["x.example.com:443"]}),
            "companion",
            Mode.RESEARCH,
        ),
    ],
)
def test_an_edited_profile_loses_the_shipped_exception(
    changed: str, change: Callable[[Profile], Profile], current: str, mode: Mode
) -> None:
    shipped, provider = _shipped("companion")
    profiles = {name: provider.get(name) for name in provider.available()}
    profiles[changed] = change(profiles[changed])
    own = replace(shipped, profile=profiles.__getitem__)
    engine = SimpleNamespace(active_profile=lambda: profiles[current])
    assert own.needs_pin(cast("Any", engine), profile_for(mode))


@pytest.mark.parametrize("current", ["companion", "coding", "stream", "research", "rocket_league"])
def test_the_shipped_game_profile_is_free_on_the_default_setup(current: str) -> None:
    shipped, provider = _shipped("companion")
    engine = SimpleNamespace(active_profile=lambda: provider.get(current))
    assert not shipped.needs_pin(cast("Any", engine), "rocket_league")


def test_an_edited_game_profile_loses_the_shipped_exception() -> None:
    shipped, provider = _shipped("companion")
    profiles = {name: provider.get(name) for name in provider.available()}
    profiles["rocket_league"] = _with_deny(profiles["rocket_league"]).model_copy(
        update={"egress_allowlist": ["x.example.com:443"]}
    )
    own = replace(shipped, profile=profiles.__getitem__)
    engine = SimpleNamespace(active_profile=lambda: profiles["companion"])
    assert own.needs_pin(cast("Any", engine), "rocket_league")


# -- a switch that fails must not leave more open than was asked for ------------------------------


class Partial(Engine):
    """An engine for which only some profiles cannot be applied."""

    def __init__(self, active: str, *unusable: str) -> None:
        super().__init__(active)
        self.unusable = unusable

    def set_profile(self, profile_id: str, *, by: str) -> None:
        if profile_id in self.unusable:
            raise KeyError(profile_id)
        self.active = profile_id


class Unrecorded(Engine):
    """The profile is applied and writing the audit entry fails afterwards."""

    def set_profile(self, profile_id: str, *, by: str) -> None:
        self.active = profile_id
        raise sqlite3.OperationalError("database is locked")


def _names(bus: Bus) -> list[str]:
    return [event.name for event in bus.events]


async def test_a_failed_return_to_the_everyday_mode_closes_to_offline() -> None:
    state, engine, bus = State(), Partial("stream", "companion"), Bus()
    state.mode = "stream"
    with pytest.raises(ModeSwitchError) as failure:
        await switch_mode(state, engine, bus, Mode.COMPANION, by="t", guard=guard())
    assert (engine.active, state.mode) == ("offline", "stream")
    # the plugins follow the profile, so it is announced although the mode stays
    assert _names(bus) == [E.SYSTEM_MODE_CHANGED, E.SECURITY_PROFILE_SWITCH_FAILED]
    assert bus.events[0].payload["current"] == "stream"
    assert bus.events[1].payload == {"target": "companion", "active": "offline", "closed": True}
    for language in ("de", "en"):
        assert "offline" in refusal_sentence(failure.value, language)


async def test_a_target_the_pin_check_cannot_load_closes_too() -> None:
    profiles = {name: value for name, value in PROFILES.items() if name != "companion"}
    broken = replace(guard(), profile=profiles.__getitem__)
    engine = Partial("stream", "companion")
    with pytest.raises(ModeSwitchError):
        await switch_mode(State(), engine, Bus(), Mode.COMPANION, by="t", guard=broken)
    assert engine.active == "offline"


async def test_the_configured_profile_is_tried_before_offline() -> None:
    engine = Partial("stream", "companion")
    with pytest.raises(ModeSwitchError):
        await switch_mode(State(), engine, Bus(), Mode.COMPANION, by="t", guard=guard("work"))
    assert engine.active == "work"


@pytest.mark.parametrize(
    ("active", "mode"),
    [("companion", Mode.STREAM), ("stream", Mode.CODING), ("offline", Mode.COMPANION)],
)
async def test_a_failed_switch_that_would_not_close_anything_keeps_the_profile(
    active: str, mode: Mode
) -> None:
    engine, bus = Partial(active, profile_for(mode)), Bus()
    with pytest.raises(ModeSwitchError):
        await switch_mode(State(), engine, bus, mode, by="t", guard=guard(pin=False))
    assert engine.active == active
    assert _names(bus) == [E.SECURITY_PROFILE_SWITCH_FAILED]
    assert bus.events[0].payload["closed"] is False


async def test_when_nothing_can_be_applied_the_failure_is_still_reported() -> None:
    engine, bus = Partial("stream", "companion", "offline"), Bus()
    with pytest.raises(ModeSwitchError):
        await switch_mode(State(), engine, bus, Mode.COMPANION, by="t", guard=guard())
    assert engine.active == "stream"
    assert bus.events[-1].payload == {"target": "companion", "active": "stream", "closed": False}


async def test_a_looser_profile_applied_without_a_record_is_taken_back() -> None:
    engine, state, bus = Unrecorded("companion"), State(), Bus()
    with pytest.raises(ModeSwitchError):
        await switch_mode(state, engine, bus, Mode.STREAM, by="t", guard=guard())
    assert (engine.active, state.mode) == ("companion", "idle")
    assert _names(bus) == [E.SECURITY_PROFILE_SWITCH_FAILED]


async def test_a_stricter_profile_applied_without_a_record_stays() -> None:
    engine, bus = Unrecorded("stream"), Bus()
    with pytest.raises(ModeSwitchError):
        await switch_mode(State(), engine, bus, Mode.COMPANION, by="t", guard=guard())
    assert engine.active == "companion"
    assert _names(bus) == [E.SYSTEM_MODE_CHANGED, E.SECURITY_PROFILE_SWITCH_FAILED]


class SlowState(State):
    def __init__(self) -> None:
        super().__init__()
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def update(self, _path: str, value: str, *, reason: str) -> None:
        self.entered.set()
        await self.release.wait()
        self.mode = value


class SignallingBus(Bus):
    def __init__(self) -> None:
        super().__init__()
        self.published = asyncio.Event()

    async def publish(self, event: Event) -> None:
        await super().publish(event)
        self.published.set()


async def test_a_cancelled_caller_does_not_leave_the_switch_unannounced() -> None:
    state, engine, bus = SlowState(), Engine("stream"), SignallingBus()
    switching = asyncio.create_task(
        switch_mode(state, engine, bus, Mode.COMPANION, by="t", guard=guard())
    )
    await state.entered.wait()
    switching.cancel()
    with pytest.raises(asyncio.CancelledError):
        await switching
    state.release.set()
    async with asyncio.timeout(5):
        await bus.published.wait()
    assert (engine.active, state.mode) == ("companion", "companion")


async def test_two_switches_at_once_end_with_mode_and_profile_together() -> None:
    state, engine, bus = State(), Engine(), Bus()
    await asyncio.gather(
        switch_mode(state, engine, bus, Mode.STREAM, by="a", guard=guard()),
        switch_mode(state, engine, bus, Mode.CODING, by="b", guard=guard()),
    )
    assert profile_for(Mode(state.mode)) == engine.active


# -- a failed switch never allows more than before ------------------------------------------------


@pytest.mark.parametrize(("baseline", "pin"), [("companion", True), ("stream", False)])
async def test_a_fallback_looser_than_the_profile_before_is_not_applied(
    baseline: str, pin: bool
) -> None:
    engine, bus = Partial("work", "companion"), Bus()
    with pytest.raises(ModeSwitchError) as failure:
        await switch_mode(
            State(), engine, bus, Mode.COMPANION, by="t", guard=guard(baseline, pin=pin)
        )
    assert engine.active == "work"
    assert failure.value.fallback == ""
    assert bus.events[-1].payload == {"target": "companion", "active": "work", "closed": False}


@pytest.mark.parametrize(
    ("before", "baseline", "unusable"),
    [
        ("work", "stream", ("companion", "offline")),
        ("stream", "companion", ("companion",)),  # offline would apply, but cannot be checked
    ],
)
async def test_an_offline_profile_that_cannot_be_loaded_is_not_assumed_stricter(
    before: str, baseline: str, unusable: tuple[str, ...]
) -> None:
    known = {name: value for name, value in PROFILES.items() if name != "offline"}
    own = replace(guard(baseline, pin=False), profile=known.__getitem__)
    engine, bus = Partial(before, *unusable), Bus()
    with pytest.raises(ModeSwitchError):
        await switch_mode(State(), engine, bus, Mode.COMPANION, by="t", guard=own)
    assert engine.active == before
    assert bus.events[-1].payload["closed"] is False


async def test_a_looser_target_applied_without_a_record_is_not_called_closed() -> None:
    engine, bus = Unrecorded("work"), Bus()
    with pytest.raises(ModeSwitchError):
        await switch_mode(State(), engine, bus, Mode.COMPANION, by="t", guard=guard(pin=False))
    assert engine.active == "work"
    assert bus.events[-1].payload == {"target": "companion", "active": "work", "closed": False}


@pytest.mark.parametrize("before", ["coding", "research", "rocket_league", "stream", "work"])
async def test_with_the_shipped_profiles_a_failed_return_adds_nothing(before: str) -> None:
    shipped, provider = _shipped("companion")

    class Shipped(Partial):
        def active_profile(self) -> Profile:
            return provider.get(self.active)

    engine = Shipped(before, "companion")
    with pytest.raises(ModeSwitchError):
        await switch_mode(
            State(), engine, Bus(), Mode.COMPANION, by="t", guard=shipped, authorised=True
        )
    assert engine.active == before
