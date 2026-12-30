"""A mode switch changes mode and profile together, and never loosens a restriction for free."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast

import pytest

from nox.core.events import Event
from nox.core.mode_intents import ModeGate
from nox.core.modes import (
    SHIPPED_DIGESTS,
    ModeGuard,
    ModePinRequiredError,
    ModeSwitchError,
    _digest,
    guard_for,
    profile_for,
    switch_mode,
)
from nox.core.state import Mode
from nox.paths import PROFILES_DIR
from nox.security.model import Decision, Profile, ProfileRule
from nox.security.profiles import YamlProfileProvider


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
    assert bus.events == []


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

    gate = ModeGate(switch=switch, current_mode=lambda: "companion", stream_plugins=list)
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
