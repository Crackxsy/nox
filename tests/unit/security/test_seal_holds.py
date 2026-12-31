"""A closed cloud and memory stay closed: against sessions already running, against switches Nox
makes by itself, and the indicators know after a restart."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from nox.ai.tooluse import OfferedTool
from nox.core.bus import AsyncEventBus
from nox.core.config.presets import PresetsConfig
from nox.core.events import E, Event
from nox.core.mode_intents import ModeGate
from nox.core.modes import (
    ModeGuard,
    ModeSealedError,
    guard_for,
    profile_for,
    switch_mode,
)
from nox.core.state import Mode, NoxState
from nox.core.statemgr import NoxStateManager
from nox.core.toolloop import ToolLoop
from nox.data.db import Database
from nox.data.repos import StateCheckpointRepository
from nox.mcp.install import McpRuntime
from nox.paths import PROFILES_DIR
from nox.rl.services import RlModeBridge
from nox.security.privacy import PrivacyService
from nox.security.profiles import YamlProfileProvider
from tests.unit.fakes import make_orchestrator

GAME = {"game": "rocket_league"}


class _Engine:
    def __init__(self, profiles: YamlProfileProvider, active: str) -> None:
        self.profiles = profiles
        self.active = active

    def active_profile(self) -> Any:
        return self.profiles.get(self.active)

    def set_profile(self, profile_id: str, *, by: str) -> None:
        self.active = profile_id


class _Setup:
    def __init__(self, profile: str, mode: Mode, *, pin: bool = False) -> None:
        profiles = YamlProfileProvider(PROFILES_DIR)
        self.bus = AsyncEventBus()
        self.engine = _Engine(profiles, profile)
        self.state = NoxStateManager(
            self.bus, StateCheckpointRepository(Database(":memory:")), state=NoxState()
        )
        self.state.state.assistant.mode = mode
        self.privacy = PrivacyService(bus=self.bus)
        self.privacy.bind_profile(self.engine.active_profile)
        security = SimpleNamespace(profiles=profiles, gate=SimpleNamespace(is_required=lambda: pin))
        config = SimpleNamespace(
            security=SimpleNamespace(
                profile="companion",
                egress_allowlist=["api.anthropic.com:443"],
                loopback_allowlist=["127.0.0.1:11434"],
            )
        )
        self.guard: ModeGuard = guard_for(security, config)
        self.events: list[Event] = []
        for name in (E.SYSTEM_MODE_CHANGED, E.PRIVACY_CAPTURE_CHANGED):
            self.bus.subscribe(name, self._note)

    async def _note(self, event: Event) -> None:
        self.events.append(event)

    async def switch(self, mode: Mode, *, by: str = "test", **kwargs: Any) -> str:
        return await switch_mode(
            self.state, self.engine, self.bus, mode, by=by, guard=self.guard, **kwargs
        )


def _mode_event() -> Event:
    payload = {"previous": "companion", "current": "companion", "reason": "test"}
    return Event(name=E.SYSTEM_MODE_CHANGED, payload=payload)


async def _never(_name: str, _arguments: dict[str, Any]) -> Any:
    raise AssertionError("no tool may run")


def _mcp(setup: _Setup) -> tuple[ToolLoop, list[bool]]:
    loop = ToolLoop(offer=lambda: [OfferedTool(name="home.light", description="x")], call=_never)
    halted: list[bool] = []
    provider: Any = SimpleNamespace(conversation=SimpleNamespace(halt=lambda: halted.append(True)))
    runtime = McpRuntime(
        None,  # type: ignore[arg-type]
        provider,
        cloud_allowed=setup.privacy.allows_cloud,
        tool_loop=lambda: loop,
    )
    core = SimpleNamespace(
        bus=setup.bus,
        security=SimpleNamespace(
            killswitch=SimpleNamespace(register_stop_hook=lambda _name, _hook: lambda: None)
        ),
    )
    runtime.watch(core)
    return loop, halted


# -- a session that is already running ------------------------------------------------------------


@pytest.mark.parametrize("profile", ["work", "offline"])
async def test_a_profile_that_closes_the_cloud_ends_the_turn_under_way(profile: str) -> None:
    setup = _Setup("companion", Mode.COMPANION)
    loop, halted = _mcp(setup)
    turn = loop.begin("t")

    setup.engine.active = profile
    await setup.bus.publish(_mode_event())

    assert turn.closed and loop.by_token(turn.token) is None
    assert halted == [True]


async def test_the_switch_to_work_interrupts_the_answer_in_progress() -> None:
    setup = _Setup("companion", Mode.COMPANION)
    loop, halted = _mcp(setup)
    turn = loop.begin("t")

    await setup.switch(Mode.WORK, by="voice", by_person=True)

    assert turn.closed and halted == [True]


async def test_while_closed_a_later_change_leaves_the_local_turn_alone() -> None:
    setup = _Setup("companion", Mode.COMPANION)
    loop, halted = _mcp(setup)
    await setup.switch(Mode.WORK, by="voice", by_person=True)
    local = loop.begin("local")

    await setup.bus.publish(_mode_event())
    capture = setup.privacy.effective_capture().model_dump()
    await setup.bus.publish(Event(name=E.PRIVACY_CAPTURE_CHANGED, payload=capture))

    assert not local.closed and halted == [True]


async def test_it_halts_again_after_the_cloud_was_reopened() -> None:
    setup = _Setup("companion", Mode.COMPANION)
    loop, halted = _mcp(setup)
    await setup.switch(Mode.WORK, by="voice", by_person=True)
    await setup.switch(Mode.COMPANION, by="voice", by_person=True)
    turn = loop.begin("t")

    await setup.switch(Mode.WORK, by="voice", by_person=True)

    assert turn.closed and halted == [True, True]


# -- switches nobody asked for --------------------------------------------------------------------


@pytest.mark.parametrize("sealing", ["work", "offline"])
@pytest.mark.parametrize("target", [Mode.STREAM, Mode.COMPANION, Mode.CODING])
async def test_an_automatic_switch_never_reopens_cloud_or_memory(
    sealing: str, target: Mode
) -> None:
    setup = _Setup(sealing, Mode.WORK)

    with pytest.raises(ModeSealedError):
        await setup.switch(target, by="stream.live.obs")

    assert setup.engine.active == sealing
    assert setup.state.get("assistant.mode") == "work"
    assert setup.events == []


async def test_the_person_leaves_the_work_mode() -> None:
    setup = _Setup("work", Mode.WORK)
    assert await setup.switch(Mode.COMPANION, by="dashboard", by_person=True) == "companion"
    assert setup.privacy.allows_cloud()


async def test_an_automatic_switch_still_works_from_an_open_profile() -> None:
    setup = _Setup("companion", Mode.COMPANION)
    assert await setup.switch(Mode.STREAM, by="stream.live.obs") == profile_for(Mode.STREAM)


async def test_a_game_during_work_changes_neither_profile_nor_mode() -> None:
    setup = _Setup("work", Mode.WORK)
    RlModeBridge(setup.bus, setup.state, setup.engine, setup.guard).start()

    await setup.bus.publish(Event(name=E.GAME_DETECTED, payload=GAME))

    assert setup.engine.active == "work"
    # The mode is what brings the work profile back after a restart.
    assert setup.state.get("assistant.mode") == "work"
    changed = [e for e in setup.events if e.name == E.SYSTEM_MODE_CHANGED]
    assert changed[-1].payload["game_running"] is True  # tasks still pause, Nox stays quiet

    await setup.bus.publish(Event(name=E.GAME_ENDED, payload=GAME))
    assert (setup.engine.active, setup.state.get("assistant.mode")) == ("work", "work")


async def test_a_game_leaves_the_offline_profile_in_force() -> None:
    setup = _Setup("offline", Mode.COMPANION)
    RlModeBridge(setup.bus, setup.state, setup.engine, setup.guard).start()

    await setup.bus.publish(Event(name=E.GAME_DETECTED, payload=GAME))

    assert setup.engine.active == "offline"
    assert not setup.privacy.allows_cloud()


# -- the game's end and work ----------------------------------------------------------------------


class _Refusing(_Engine):
    refused: tuple[str, ...] = ()

    def set_profile(self, profile_id: str, *, by: str) -> None:
        if profile_id in self.refused:
            raise KeyError(profile_id)
        super().set_profile(profile_id, by=by)


async def _game(setup: _Setup, *during: Mode) -> None:
    RlModeBridge(setup.bus, setup.state, setup.engine, setup.guard).start()
    await setup.bus.publish(Event(name=E.GAME_DETECTED, payload=GAME))
    for mode in during:
        await setup.switch(mode, by="dashboard", by_person=True)
    await setup.bus.publish(Event(name=E.GAME_ENDED, payload=GAME))


def _now(setup: _Setup) -> tuple[str, str]:
    return str(setup.state.get("assistant.mode")), setup.engine.active


async def test_the_games_end_brings_work_back_with_its_profile() -> None:
    setup = _Setup("companion", Mode.WORK)  # the mode says work, the profile does not
    await _game(setup)
    assert _now(setup) == ("work", "work")


@pytest.mark.parametrize(
    ("refused", "expected"),
    [
        (("work",), ("work", "offline")),
        (("work", "offline"), ("companion", "companion")),
    ],
)
async def test_work_never_returns_without_a_sealing_profile(
    refused: tuple[str, ...], expected: tuple[str, str]
) -> None:
    setup = _Setup("companion", Mode.WORK)
    engine = _Refusing(setup.engine.profiles, "companion")
    engine.refused = refused
    setup.engine = engine
    await _game(setup)
    assert _now(setup) == expected


async def test_a_switch_made_during_the_game_is_what_comes_back() -> None:
    setup = _Setup("work", Mode.WORK)
    await _game(setup, Mode.COMPANION, Mode.ROCKET_LEAGUE)
    assert _now(setup) == ("companion", "companion")


async def test_work_chosen_during_the_game_comes_back() -> None:
    setup = _Setup("companion", Mode.COMPANION)
    await _game(setup, Mode.WORK, Mode.ROCKET_LEAGUE)
    assert _now(setup) == ("work", "work")


@pytest.mark.parametrize(("profile", "switches"), [("companion", True), ("work", False)])
async def test_a_presets_work_step_counts_as_done_only_under_a_sealing_profile(
    profile: str, switches: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    import nox.presets.install as presets_install
    from tests.unit.node.test_satellite_wiring import _preset_core

    switched: list[str] = []

    async def switch_mode(_state: Any, _engine: Any, _bus: Any, mode: Any, **_kwargs: Any) -> None:
        switched.append(str(mode.value))

    monkeypatch.setattr(presets_install, "switch_mode", switch_mode)
    core = _preset_core(None)
    core.config.presets = PresetsConfig.model_validate(
        {"items": [{"id": "desk", "name": "Desk", "steps": [{"kind": "mode", "mode": "work"}]}]}
    )
    core.state = SimpleNamespace(get=lambda _key: "work")
    core.security = SimpleNamespace(
        engine=SimpleNamespace(active_profile=lambda: SimpleNamespace(id=profile))
    )
    runtime = presets_install.install(core)
    try:
        await runtime.runner.activate("desk", trigger="manual")
    finally:
        await runtime.stop()

    assert switched == (["work"] if switches else [])


# -- words that may not be the person's ---------------------------------------------------------


class _PresetWithModeStep:
    """A preset phrase whose step leaves for companion, as `nox.presets.install` runs it."""

    def __init__(self, setup: _Setup) -> None:
        self.setup = setup

    def claims(self, _text: str) -> bool:
        return True

    async def handle(self, _text: str, _language: str, _conversation: str = "") -> str:
        try:
            await self.setup.switch(Mode.COMPANION, by="preset", by_person=True)
        except ModeSealedError:
            return "nicht geklappt"
        return "erledigt"


@pytest.mark.parametrize("gate", ["mode_gate", "preset_gate"])
@pytest.mark.parametrize("untrusted", [True, False])
async def test_untrusted_chat_cannot_lift_the_work_mode(gate: str, untrusted: bool) -> None:
    setup = _Setup("work", Mode.WORK)
    orch = make_orchestrator()[0]
    if gate == "mode_gate":

        async def switch(mode: Mode) -> str:
            return await setup.switch(mode, by="voice", by_person=True)

        orch.mode_gate = ModeGate(
            switch=switch,
            current_mode=lambda: str(setup.state.get("assistant.mode")),
            stream_plugins=list,
            sealed=lambda: setup.engine.active == "work",
        )
    else:
        orch.preset_gate = _PresetWithModeStep(setup)

    await orch.handle_text(
        "normaler Modus", language="de", speak=False, channel="chat:x", untrusted=untrusted
    )

    assert setup.engine.active == ("work" if untrusted else "companion")


# -- the indicators -------------------------------------------------------------------------------


async def test_leaving_a_work_profile_restored_at_boot_is_announced() -> None:
    setup = _Setup("companion", Mode.WORK)
    setup.engine.active = "work"  # resume_profile, after the services are wired

    setup.engine.active = "companion"  # the person leaves work: the first change anyone sees
    await setup.privacy.announce_profile()

    assert [e.payload["cloud"] for e in setup.events] == [True]
