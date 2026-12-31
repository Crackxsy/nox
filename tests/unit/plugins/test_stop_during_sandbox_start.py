"""A skill whose sandbox is still starting is not reported as stopped, and never comes up."""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import Any

import pytest

from nox.plugins.manager import PluginState, PluginStopError

from .conftest import FakeProcess, make_profile, write_manifest
from .test_lifecycle import build
from .test_self_built_sandbox import Spawner, self_built


class SlowSpawner(Spawner):
    def __init__(self) -> None:
        super().__init__()
        self.entered = asyncio.Event()
        self.gate = asyncio.Event()
        self.process = FakeProcess(pid=777)
        self.calls = 0  # type: ignore[assignment]

    async def spawn(self, **kwargs: Any) -> FakeProcess:
        self.calls += 1
        self.entered.set()
        await self.gate.wait()
        return self.process


class Unstoppable(SlowSpawner):
    """A start that cannot be given up: it finishes whatever is asked of it."""

    async def spawn(self, **kwargs: Any) -> FakeProcess:
        self.calls += 1
        self.entered.set()
        while not self.gate.is_set():
            with contextlib.suppress(asyncio.CancelledError):
                await self.gate.wait()
        return self.process


class Stubborn(FakeProcess):
    stubborn = True

    def terminate(self) -> None:
        if not self.stubborn:
            super().terminate()

    def kill(self) -> None:
        if not self.stubborn:
            super().kill()


def dice(skills: Path, **overrides: Any) -> None:
    write_manifest(
        skills,
        "dice",
        entry="nox_skill_dice:create",
        permissions=[{"tool": "dice.roll", "risk": "medium"}],
        events={"emits": [], "listens": []},
        **overrides,
    )


async def starting(
    tmp_path: Path, plugins_dir: Path, spawner: SlowSpawner | None = None
) -> tuple[Any, SlowSpawner, asyncio.Task[None]]:
    spawner = spawner or SlowSpawner()
    harness, _ = self_built(tmp_path, plugins_dir, spawner)
    task = asyncio.create_task(harness.manager.start())
    await spawner.entered.wait()
    return harness, spawner, task


async def test_a_slow_start_is_given_up_and_the_stop_succeeds_within_budget(
    tmp_path: Path, plugins_dir: Path
) -> None:
    """A stop that fails here would make the supervisor end the whole core."""
    harness, spawner, task = await starting(tmp_path, plugins_dir)
    began = asyncio.get_running_loop().time()

    await asyncio.wait_for(harness.manager.stop_all("kill_switch", ack_timeout_s=1.5), 1.8)

    assert asyncio.get_running_loop().time() - began < 0.5
    await asyncio.wait_for(task, 5)  # the start itself ends quietly, nothing is raised
    record = harness.manager.records()["dice"]
    assert record.state is PluginState.STOPPED and record.process is None
    await harness.manager.stop("test")


async def test_cancelling_the_start_from_outside_still_cancels_it(
    tmp_path: Path, plugins_dir: Path
) -> None:
    harness, _spawner, task = await starting(tmp_path, plugins_dir)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    await harness.manager.stop("test")


async def test_waiting_for_a_start_and_for_the_workers_does_not_add_up(
    tmp_path: Path, plugins_dir: Path
) -> None:
    """A worker slow to stop and a start that will not end, together, stay inside the 2 s."""
    write_manifest(plugins_dir, "demo")
    spawner = Unstoppable()
    harness, _ = self_built(tmp_path, plugins_dir, spawner)
    task = asyncio.create_task(harness.manager.start())
    await asyncio.wait_for(spawner.entered.wait(), 5)

    async def slow_end(*_args: Any, **_kwargs: Any) -> None:
        await asyncio.sleep(1.5)

    harness.manager._end = slow_end  # type: ignore[method-assign]
    demo = harness.manager.records()["demo"]
    demo.state = PluginState.RUNNING

    with pytest.raises(PluginStopError, match="dice"):
        await asyncio.wait_for(harness.manager.stop_all("kill_switch"), 1.9)

    del harness.manager._end  # type: ignore[attr-defined]
    demo.state = PluginState.STOPPED
    spawner.gate.set()
    await asyncio.wait_for(task, 5)
    await harness.manager.stop("test")


async def test_a_start_still_under_way_fails_the_stop_and_is_ended(
    tmp_path: Path, plugins_dir: Path
) -> None:
    harness, spawner, task = await starting(tmp_path, plugins_dir, Unstoppable())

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
    harness, spawner, task = await starting(tmp_path, plugins_dir, Unstoppable())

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


async def test_a_rescan_during_a_start_starts_nothing_twice(
    tmp_path: Path, plugins_dir: Path
) -> None:
    harness, spawner, task = await starting(tmp_path, plugins_dir)

    again = asyncio.create_task(harness.manager.rescan())
    await asyncio.sleep(0.05)
    spawner.gate.set()
    await asyncio.wait_for(asyncio.gather(task, again), 5)

    assert spawner.calls == 1
    record = harness.manager.records()["dice"]
    assert record.process is spawner.process and record.state is PluginState.SPAWNED
    await harness.manager.stop("test")


async def test_a_skill_removed_while_it_starts_does_not_come_up(
    tmp_path: Path, plugins_dir: Path
) -> None:
    harness, spawner, task = await starting(tmp_path, plugins_dir)

    await harness.manager.remove("dice")
    spawner.gate.set()
    await asyncio.wait_for(task, 5)

    assert spawner.process.poll() is not None
    assert "dice" not in harness.manager.records()
    await harness.manager.stop("test")


async def test_a_profile_switch_during_a_start_ends_what_the_profile_does_not_want(
    tmp_path: Path, plugins_dir: Path
) -> None:
    spawner = SlowSpawner()
    harness, skills = self_built(tmp_path, plugins_dir, spawner)
    dice(skills, profiles=["companion"])
    task = asyncio.create_task(harness.manager.start())
    await spawner.entered.wait()

    harness.manager._engine.profile = make_profile("stream")  # type: ignore[attr-defined]
    await harness.manager.apply_profile()
    spawner.gate.set()
    await asyncio.wait_for(task, 5)

    assert spawner.process.poll() is not None
    assert harness.manager.records()["dice"].state is PluginState.STOPPED
    await harness.manager.stop("test")


async def test_a_host_withdrawn_during_a_start_ends_it(tmp_path: Path, plugins_dir: Path) -> None:
    spawner = SlowSpawner()
    harness, skills = self_built(tmp_path, plugins_dir, spawner)
    dice(skills, network={"egress": ["api.example.com:443"]})
    harness.manager.allow_egress("dice", ["api.example.com:443"])
    task = asyncio.create_task(harness.manager.start())
    await asyncio.wait_for(spawner.entered.wait(), 5)

    harness.manager.revoke_egress("dice")
    spawner.gate.set()
    await asyncio.wait_for(task, 5)

    assert spawner.process.poll() is not None
    await harness.manager.stop("test")


async def test_a_process_that_will_not_die_is_kept_and_tried_again(
    tmp_path: Path, plugins_dir: Path
) -> None:
    spawner = SlowSpawner()
    spawner.process = Stubborn(pid=777)
    spawner.gate.set()
    harness, _ = self_built(tmp_path, plugins_dir, spawner)
    await harness.manager.start()

    with pytest.raises(PluginStopError, match="dice"):
        await harness.manager.remove("dice")
    await harness.manager.enable("dice")

    assert spawner.calls == 1
    assert harness.manager.records()["dice"].process is spawner.process
    spawner.process.stubborn = False
    await harness.manager.stop_all("kill_switch")
    assert spawner.process.poll() is not None
    await harness.manager.stop("test")


async def test_a_stop_also_ends_the_process_of_a_failed_plugin(
    tmp_path: Path, plugins_dir: Path
) -> None:
    write_manifest(plugins_dir, "demo")
    harness = build(plugins_dir)
    await harness.manager.start()
    record = harness.manager.records()["demo"]
    await harness.manager._fail(record, "tool registration rejected")

    await harness.manager.stop_all("kill_switch")

    assert harness.processes[0].poll() is not None
    await harness.manager.stop("test")


async def test_one_failing_stop_does_not_keep_the_profile_from_the_others(
    tmp_path: Path, plugins_dir: Path
) -> None:
    for name in ("demo", "other"):
        write_manifest(
            plugins_dir,
            name,
            entry=f"nox_plugin_{name}:create",
            profiles=["companion"],
            permissions=[{"tool": f"{name}.ping", "risk": "read"}],
            events={"emits": [], "listens": []},
        )
    harness = build(plugins_dir, enabled=("demo", "other"))
    await harness.manager.start()

    def refuse() -> None:
        raise OSError("access denied")

    harness.processes[0].terminate = refuse  # type: ignore[method-assign]
    harness.manager._engine.profile = make_profile("stream")  # type: ignore[attr-defined]

    await harness.manager.apply_profile()

    assert harness.processes[1].poll() is not None
    harness.processes[0].exit(0)
    await harness.manager.stop("test")
