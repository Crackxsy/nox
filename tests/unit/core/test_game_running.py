"""A mode switch while a game runs does not end the game: what paused or went quiet for it
stays that way until the game itself ends."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nox.core.bus import AsyncEventBus
from nox.core.config import NoxConfig
from nox.core.events import E, Event
from nox.core.feedback import Feedback
from nox.core.modes import ModeGuard, switch_mode
from nox.core.state import Mode, NoxState
from nox.core.statemgr import NoxStateManager
from nox.core.tasks import TaskQueue
from nox.creative.service import CreativeModeService
from nox.data.db import Database
from nox.data.repos import StateCheckpointRepository, TaskRepository
from nox.paths import PROFILES_DIR
from nox.rl.services import RlModeBridge
from nox.security.profiles import YamlProfileProvider

PROFILES = YamlProfileProvider(PROFILES_DIR)


class Engine:
    def __init__(self) -> None:
        self.active = "companion"

    def set_profile(self, profile_id: str, *, by: str) -> None:
        self.active = profile_id

    def active_profile(self) -> Any:
        return PROFILES.get(self.active)


@dataclass
class World:
    bus: AsyncEventBus
    state: NoxStateManager
    engine: Engine
    guard: ModeGuard
    tasks: TaskQueue
    feedback: Feedback
    repo: StateCheckpointRepository

    async def game(self, event: str) -> None:
        await self.bus.publish(Event(name=event, payload={"game": "rocket_league"}))

    async def switch(self, mode: Mode) -> None:
        await switch_mode(
            self.state, self.engine, self.bus, mode, by="user", guard=self.guard, by_person=True
        )

    @property
    def game_on(self) -> bool:
        """Both see it the same way."""
        assert self.tasks.paused is self.feedback.quiet()
        return self.tasks.paused


async def _no_sign(*_args: Any) -> bool:
    return True


@pytest.fixture
async def world(tmp_path: Path) -> AsyncIterator[World]:
    db = Database(tmp_path / "nox.db")
    db.migrate()
    bus = AsyncEventBus()
    repo = StateCheckpointRepository(db)
    state = NoxStateManager(bus, repo, state=NoxState())
    engine = Engine()
    guard = ModeGuard(
        profile=PROFILES.get,
        baseline=lambda: "companion",
        pin_required=lambda: False,
        egress=tuple,
        loopback=tuple,
    )
    bridge = RlModeBridge(bus, state, engine, guard)
    bridge.start()
    tasks = TaskQueue(bus, TaskRepository(db))
    tasks.start()
    feedback = Feedback(config=NoxConfig(), state=state, play=_no_sign, flash=_no_sign)
    feedback.attach(bus)
    try:
        yield World(bus, state, engine, guard, tasks, feedback, repo)
    finally:
        await tasks.stop()
        await bridge.stop()
        db.close()


async def test_a_mode_switch_during_a_game_does_not_end_it(world: World) -> None:
    await world.game(E.GAME_DETECTED)
    assert world.game_on
    await world.switch(Mode.CODING)
    assert world.game_on
    await world.game(E.GAME_ENDED)
    assert not world.game_on
    await world.switch(Mode.COMPANION)
    assert not world.game_on


async def test_a_mode_nox_chooses_during_a_game_does_not_end_it(world: World) -> None:
    creative = CreativeModeService(SimpleNamespace(bus=world.bus, state=world.state))  # type: ignore[arg-type]
    await world.game(E.GAME_DETECTED)
    await world.switch(Mode.COMPANION)
    await creative._set_mode(Mode.COMPANION.value, Mode.CREATIVE.value)  # noqa: SLF001
    assert world.game_on


@pytest.mark.parametrize("gone", [E.PLUGIN_STOPPED, E.PLUGIN_FAILED])
async def test_a_game_whose_plugin_is_gone_is_released_by_the_next_switch(
    world: World, gone: str
) -> None:
    """A stopped game plugin never says `game.ended`."""
    await world.game(E.GAME_DETECTED)
    await world.bus.publish(Event(name=gone, payload={"plugin_id": "obs", "version": "1"}))
    await world.switch(Mode.CODING)
    assert world.game_on  # another plugin says nothing about the game
    await world.bus.publish(Event(name=gone, payload={"plugin_id": "rl", "version": "1"}))
    await world.switch(Mode.COMPANION)
    assert not world.game_on


async def test_a_restart_does_not_bring_a_game_back(world: World) -> None:
    await world.game(E.GAME_DETECTED)
    await world.state.checkpoint(immediate=True)
    restarted = NoxStateManager(AsyncEventBus(), world.repo, state=NoxState())
    assert await restarted.restore_latest()
    assert restarted.get("system.game_running") is False
