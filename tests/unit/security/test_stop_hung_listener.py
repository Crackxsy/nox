"""A listener that never returns must not keep the kill switch from stopping the rest."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from typing import Any

import pytest

from nox.core import bus as bus_module
from nox.core.bus import AsyncEventBus
from nox.core.events import E
from nox.security.killswitch import KillSwitchService


@pytest.fixture
async def release(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[asyncio.Event]:
    monkeypatch.setattr(bus_module, "STOP_HANDLER_WAIT_S", 0.1, raising=False)
    release = asyncio.Event()
    try:
        yield release
    finally:
        release.set()  # whatever was left waiting may end now
        await asyncio.sleep(0)


async def test_a_hung_listener_does_not_hold_back_hooks_or_later_listeners(
    release: asyncio.Event,
) -> None:
    bus = AsyncEventBus()
    heard: list[str] = []

    async def hangs(_: Any) -> None:
        await release.wait()
        heard.append("hung listener finished")

    bus.subscribe(E.SECURITY_KILL_SWITCH, hangs)
    bus.subscribe(E.SECURITY_KILL_SWITCH, lambda _: heard.append("later listener"))
    service = KillSwitchService(bus=bus, hook_timeout_s=0.1)

    async def hook() -> None:
        heard.append("hook")

    service.register_stop_hook("plugins.stop", hook)

    report = await asyncio.wait_for(service.engage("hotkey"), 2.0)

    assert report.hooks == {"plugins.stop": "ok"}
    assert heard == ["later listener", "hook"]
    release.set()  # it was not cancelled: its own stop work still completes
    await asyncio.sleep(0.01)
    assert heard[-1] == "hung listener finished"


async def test_a_listener_that_raises_cancelled_does_not_abort_the_stop(
    release: asyncio.Event,
) -> None:
    bus = AsyncEventBus()
    ran: list[str] = []

    async def cancelled(_: Any) -> None:
        raise asyncio.CancelledError

    async def hook() -> None:
        ran.append("hook")

    bus.subscribe(E.SECURITY_KILL_SWITCH, cancelled)
    service = KillSwitchService(bus=bus, hook_timeout_s=0.1)
    service.register_stop_hook("plugins.stop", hook)

    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.wait_for(service.engage("hotkey"), 2.0)
    await asyncio.sleep(0.05)

    assert ran == ["hook"]


async def test_a_hung_privacy_step_does_not_skip_the_rest_of_a_panic(
    release: asyncio.Event,
) -> None:
    bus = AsyncEventBus()
    steps: list[str] = []
    bus.subscribe(E.SECURITY_PANIC, lambda _: steps.append("panic event"))

    class Privacy:
        async def set_mode(self, mode: Any, *, by: str) -> None:
            await release.wait()

        async def set_panic(self, on: bool, *, by: str) -> None:
            steps.append("panic flag")

    service = KillSwitchService(bus=bus, privacy=Privacy(), hook_timeout_s=0.1)  # type: ignore[arg-type]

    await asyncio.wait_for(service.panic(by="hotkey"), 3.0)

    assert steps == ["panic flag", "panic event"]
