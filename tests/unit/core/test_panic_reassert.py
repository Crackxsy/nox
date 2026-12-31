"""What the core says and asks around a panic: nothing twice, nothing about an OBS not in use."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from nox import app
from nox.core.bus import AsyncEventBus
from nox.core.config import NoxConfig
from nox.core.events import E, Event
from nox.security.killstate import KILL_STATE_FILE, KillStateStore
from nox.security.killswitch import KillSwitchService


async def _reasserted(killswitch: KillSwitchService, bus: AsyncEventBus) -> tuple[bool, bool]:
    events: list[bool] = []
    hooks: list[bool] = []
    bus.subscribe(E.SECURITY_KILL_SWITCH, lambda ev: events.append(ev.payload.get("panic", False)))

    async def hook() -> None:
        hooks.append(killswitch.stopping_for_panic)

    killswitch.register_stop_hook("probe", hook)
    await killswitch.reassert()
    return events[-1], hooks[-1]


async def test_a_panic_restored_from_disk_asks_nobody_to_act_again(tmp_path: Path) -> None:
    store = tmp_path / KILL_STATE_FILE
    await KillSwitchService(state=KillStateStore(store)).panic(by="hotkey")
    bus = AsyncEventBus()
    seen: list[Event] = []
    bus.subscribe(E.SECURITY_PANIC, seen.append)

    restarted = KillSwitchService(bus=bus, state=KillStateStore(store))

    assert await _reasserted(restarted, bus) == (False, False)
    assert len(seen) == 1  # still a panic for whoever hides or goes offline


async def test_a_panic_of_this_run_is_still_one_when_fired_again() -> None:
    bus = AsyncEventBus()
    killswitch = KillSwitchService(bus=bus)
    await killswitch.panic(by="hotkey")

    assert await _reasserted(killswitch, bus) == (True, True)


@pytest.mark.parametrize(
    ("enabled", "outcome", "said"),
    [([], "", False), (["obs"], "ok", False), (["obs"], "failed", False), (["obs"], "", True)],
)
async def test_the_core_speaks_up_only_where_the_obs_plugin_did_not(
    enabled: list[str], outcome: str, said: bool
) -> None:
    core = app.NoxCore(NoxConfig(), voice=False, extensions=False)
    core.config.plugins.enabled = enabled
    record = SimpleNamespace(manifest=None)
    core.plugins = cast("Any", SimpleNamespace(records=lambda: {"obs": record}))
    core.bus = AsyncEventBus()
    reported: list[Event] = []
    core.bus.subscribe(E.OBS_PRIVACY_SCENE_CHECKED, reported.append)

    core._report_unswitched_privacy_scene(outcome)
    await asyncio.gather(*core._tasks)

    assert bool(reported) is said


@pytest.mark.parametrize("panic_first", [True, False])
async def test_overlapping_stops_each_keep_what_they_are(panic_first: bool) -> None:
    killswitch = KillSwitchService(bus=AsyncEventBus())
    release = asyncio.Event()
    entered: list[None] = []
    seen: dict[int, bool] = {}

    async def hook() -> None:
        number = len(entered)
        entered.append(None)
        await release.wait()
        seen[number] = killswitch.stopping_for_panic

    async def entries(count: int) -> None:
        async with asyncio.timeout(5):
            while len(entered) < count:  # noqa: ASYNC110 - counting hook calls
                await asyncio.sleep(0)

    killswitch.register_stop_hook("probe", hook)
    panic = killswitch.panic
    plain = killswitch.engage
    first = asyncio.create_task(panic(by="hotkey") if panic_first else plain("tray"))
    await entries(1)
    second = asyncio.create_task(plain("tray") if panic_first else panic(by="hotkey"))
    await entries(2)
    release.set()
    await asyncio.gather(first, second)

    assert [seen[0], seen[1]] == [panic_first, not panic_first]
