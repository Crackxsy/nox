"""A slow listener must not hold back the stop hooks."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from typing import Any

import pytest

from nox.core.bus import AsyncEventBus
from nox.core.events import E
from nox.security.killswitch import KillSwitchService


@pytest.fixture
async def release() -> AsyncIterator[asyncio.Event]:
    release = asyncio.Event()
    try:
        yield release
    finally:
        release.set()
        await asyncio.sleep(0.01)


def hung_bus(release: asyncio.Event) -> AsyncEventBus:
    bus = AsyncEventBus()

    async def hangs(_: Any) -> None:
        await release.wait()

    bus.subscribe(E.SECURITY_KILL_SWITCH, hangs)
    return bus


async def test_hooks_start_while_a_listener_still_hangs(release: asyncio.Event) -> None:
    service = KillSwitchService(bus=hung_bus(release))
    started = asyncio.Event()

    async def hook() -> None:
        started.set()

    service.register_stop_hook("workers.terminate", hook)
    stopping = asyncio.create_task(service.engage("hotkey"))

    # The listener is waited for up to two seconds; the hooks do not wait with it.
    await asyncio.wait_for(started.wait(), 0.5)

    report = await asyncio.wait_for(stopping, 5.0)
    assert report.hooks["workers.terminate"] == "ok"
    assert [v for n, v in report.hooks.items() if n.startswith("listener.")] == ["timeout"]


async def test_hooks_still_run_when_the_caller_gives_up(release: asyncio.Event) -> None:
    service = KillSwitchService(bus=hung_bus(release))
    started = asyncio.Event()

    async def hook() -> None:
        started.set()

    service.register_stop_hook("workers.terminate", hook)
    stopping = asyncio.create_task(service.engage("hotkey"))
    await asyncio.sleep(0)
    stopping.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await stopping

    await asyncio.wait_for(started.wait(), 0.5)


async def test_a_quick_listener_has_heard_the_stop_before_the_hooks_run() -> None:
    bus = AsyncEventBus()
    order: list[str] = []
    bus.subscribe(E.SECURITY_KILL_SWITCH, lambda _: order.append("listener"))
    service = KillSwitchService(bus=bus)

    async def hook() -> None:
        order.append("hook")

    service.register_stop_hook("plugins.stop", hook)
    await service.engage("hotkey")

    assert order == ["listener", "hook"]


async def test_two_stops_at_once_both_run_their_hooks(release: asyncio.Event) -> None:
    service = KillSwitchService(bus=hung_bus(release))
    runs: list[str] = []

    async def hook() -> None:
        runs.append("hook")

    service.register_stop_hook("plugins.stop", hook)
    reports = await asyncio.wait_for(
        asyncio.gather(service.engage("hotkey"), service.engage("tray")), 5.0
    )

    assert runs == ["hook", "hook"]
    assert all(r.hooks["plugins.stop"] == "ok" for r in reports)
