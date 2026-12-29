"""A skill whose sandbox is still starting is not reported as stopped, and never comes up."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from nox.plugins.manager import PluginState, PluginStopError

from .conftest import FakeProcess
from .test_self_built_sandbox import Spawner, self_built


class SlowSpawner(Spawner):
    def __init__(self) -> None:
        super().__init__()
        self.entered = asyncio.Event()
        self.gate = asyncio.Event()
        self.process = FakeProcess(pid=777)

    async def spawn(self, **kwargs: Any) -> FakeProcess:
        self.entered.set()
        await self.gate.wait()
        return self.process


async def starting(
    tmp_path: Path, plugins_dir: Path
) -> tuple[Any, SlowSpawner, asyncio.Task[None]]:
    spawner = SlowSpawner()
    harness, _ = self_built(tmp_path, plugins_dir, spawner)
    task = asyncio.create_task(harness.manager.start())
    await spawner.entered.wait()
    return harness, spawner, task


async def test_a_start_still_under_way_fails_the_stop_and_is_ended(
    tmp_path: Path, plugins_dir: Path
) -> None:
    harness, spawner, task = await starting(tmp_path, plugins_dir)

    with pytest.raises(PluginStopError, match="dice"):
        await asyncio.wait_for(harness.manager.stop_all("kill_switch"), 1.8)

    spawner.gate.set()
    await asyncio.wait_for(task, 5)
    assert spawner.process.poll() is not None
    assert harness.manager.records()["dice"].state is PluginState.STOPPED
    await harness.manager.stop("test")


async def test_a_start_that_ends_during_the_stop_is_ended_with_it(
    tmp_path: Path, plugins_dir: Path
) -> None:
    harness, spawner, task = await starting(tmp_path, plugins_dir)

    asyncio.get_running_loop().call_later(0.05, spawner.gate.set)
    await asyncio.wait_for(harness.manager.stop_all("kill_switch"), 1.8)

    assert spawner.process.poll() is not None
    assert harness.manager.records()["dice"].state is PluginState.STOPPED
    await asyncio.wait_for(task, 5)
    await harness.manager.stop("test")


async def test_a_skill_switched_off_while_it_starts_does_not_come_up(
    tmp_path: Path, plugins_dir: Path
) -> None:
    harness, spawner, task = await starting(tmp_path, plugins_dir)

    await harness.manager.disable("dice")
    spawner.gate.set()
    await asyncio.wait_for(task, 5)

    assert spawner.process.poll() is not None
    assert harness.manager.records()["dice"].state is PluginState.STOPPED
    await harness.manager.stop("test")
