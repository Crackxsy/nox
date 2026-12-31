"""A stop goes through to the end even when whoever asked for it is stopped by it."""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from nox.security.killswitch import KillSwitchService


class Privacy:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def set_panic(self, on: bool, *, by: str) -> None:
        self.calls.append(f"panic={on}")

    async def set_mode(self, mode: Any, *, by: str) -> None:
        self.calls.append(f"mode={mode.value}")


async def run_and_lose_the_caller(service: KillSwitchService, call: str) -> list[str]:
    done: list[str] = []
    finished = asyncio.Event()

    async def ends_the_caller() -> None:
        caller.cancel()
        done.append("first")

    async def slow() -> None:
        await asyncio.sleep(0.05)
        done.append("slow")
        finished.set()

    service.register_stop_hook("plugins.stop", ends_the_caller)
    service.register_stop_hook("other", slow)
    coro = service.engage("telegram") if call == "engage" else service.panic(by="telegram")
    caller = asyncio.create_task(coro)
    with contextlib.suppress(asyncio.CancelledError):
        await caller
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(finished.wait(), 1)
    await asyncio.sleep(0.05)
    return done


async def test_every_stop_hook_finishes_although_the_caller_is_gone() -> None:
    service = KillSwitchService()

    assert await run_and_lose_the_caller(service, "engage") == ["first", "slow"]
    assert service.is_engaged()


async def test_a_panic_still_takes_privacy_offline() -> None:
    privacy = Privacy()
    service = KillSwitchService(privacy=privacy)  # type: ignore[arg-type]

    assert await run_and_lose_the_caller(service, "panic") == ["first", "slow"]
    assert privacy.calls == ["mode=offline", "panic=True"]


async def test_a_hook_that_hangs_while_cleaning_up_does_not_hold_the_stop() -> None:
    privacy = Privacy()
    service = KillSwitchService(privacy=privacy, hook_timeout_s=0.1)  # type: ignore[arg-type]
    release = asyncio.Event()

    async def hangs_twice() -> None:
        try:
            await release.wait()
        finally:
            await release.wait()  # the clean-up after the cancellation hangs as well

    service.register_stop_hook("stuck", hangs_twice)
    try:
        report = await asyncio.wait_for(service.panic(by="telegram"), 3.0)
    finally:
        release.set()

    assert report.hooks["stuck"] == "timeout"
    assert privacy.calls == ["mode=offline", "panic=True"]
