"""A stop that interrupts the browser's own shutdown or start still takes everything down."""

from __future__ import annotations

import asyncio
import contextlib
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from nox.hands import browser
from nox.hands.browser import BrowserSession


class Part:
    """A context, driver or proxy: records that it was shut, optionally never returning."""

    def __init__(self, *, hangs: bool = False) -> None:
        self.hangs = hangs
        self.entered = asyncio.Event()
        self.shut = False

    async def _down(self) -> None:
        self.entered.set()
        if self.hangs:
            await asyncio.sleep(30)
        self.shut = True

    close = stop = _down


async def test_a_cancelled_close_still_stops_the_driver_and_the_proxy() -> None:
    session = BrowserSession.__new__(BrowserSession)
    context, driver, proxy = Part(hangs=True), Part(), Part()
    session._context, session._pw, session._proxy, session._page = context, driver, proxy, None

    closing = asyncio.create_task(session.close())
    await asyncio.wait_for(context.entered.wait(), 2.0)
    closing.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await closing

    assert driver.shut and proxy.shut


async def test_a_cancelled_start_leaves_neither_driver_nor_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launching = asyncio.Event()
    driver, proxy = Part(), Part()

    async def never_launches(*_args: Any, **_kwargs: Any) -> Any:
        launching.set()
        await asyncio.sleep(30)

    driver.chromium = SimpleNamespace(launch_persistent_context=never_launches)  # type: ignore[attr-defined]

    class Proxy:
        credentials = ("user", "secret")

        def __init__(self, **_kwargs: Any) -> None: ...

        @staticmethod
        def new_credentials() -> tuple[str, str]:
            return ("user", "secret")

        async def start(self) -> int:
            return 1

        async def stop(self) -> None:
            await proxy.stop()

    async def start_driver() -> Part:
        return driver

    monkeypatch.setattr(browser, "EgressProxy", Proxy)
    # Stand-in modules: the test needs no installed Playwright.
    async_api = ModuleType("playwright.async_api")
    async_api.async_playwright = lambda: SimpleNamespace(start=start_driver)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "playwright", ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.async_api", async_api)
    session = BrowserSession.__new__(BrowserSession)
    session._settings = lambda: SimpleNamespace(profile_dir=str(tmp_path / "profile"))
    session._guard = session._resolver = session._open_connection = None

    starting = asyncio.create_task(session._launch())
    await asyncio.wait_for(launching.wait(), 2.0)
    starting.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await starting

    assert driver.shut and proxy.shut
