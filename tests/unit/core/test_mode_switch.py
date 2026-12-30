"""A mode switch changes mode and profile together, and never loosens a restriction for free."""

from __future__ import annotations

from typing import Any

import pytest

from nox.core.events import Event
from nox.core.mode_intents import ModeGate
from nox.core.modes import (
    ModeGuard,
    ModePinRequiredError,
    ModeSwitchError,
    switch_mode,
)
from nox.core.state import Mode
from nox.security.model import Profile


def _profile(profile_id: str, **fields: Any) -> Profile:
    return Profile(id=profile_id, rules=[], **fields)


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
        profile=PROFILES.__getitem__, baseline=lambda: baseline, pin_required=lambda: pin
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
