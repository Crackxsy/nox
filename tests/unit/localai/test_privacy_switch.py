"""A switch to `offline` or `private` stops a model download that is already running."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from nox.core.events.base import Event
from nox.core.events.names import E
from nox.core.state import PrivacyMode
from nox.ipc.dispatch import RequestRegistry
from nox.localai import install as localai_install
from nox.localai.ipc import LocalAiService
from tests.unit.localai.fake_ollama import FakeOllama
from tests.unit.localai.test_setup import _deps


class HangingPull(FakeOllama):
    """A pull that reports once and then stays mid-download until the client hangs up."""

    def __init__(self) -> None:
        super().__init__()
        self.pulling = asyncio.Event()
        self.hung_up = False

    async def _body(self) -> AsyncIterator[bytes]:
        try:
            yield b'{"status": "pulling abc", "digest": "d", "total": 100, "completed": 1}\n'
            self.pulling.set()
            await asyncio.Event().wait()
        finally:
            self.hung_up = True

    def factory(self) -> Callable[..., httpx.AsyncClient]:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/pull":
                return httpx.Response(200, content=self._body())
            return self.handler(request)

        def make(**_kwargs: Any) -> httpx.AsyncClient:
            return httpx.AsyncClient(transport=httpx.MockTransport(handler))

        return make


class FakeBus:
    def __init__(self) -> None:
        self.handlers: dict[str, list[Any]] = {}

    def subscribe(self, pattern: str, handler: Any) -> Any:
        self.handlers.setdefault(pattern, []).append(handler)
        return lambda: self.handlers[pattern].remove(handler)

    async def switch(self, mode: str) -> None:
        payload = {"previous": "balanced", "current": mode, "by": "user"}
        for handler in list(self.handlers.get(E.PRIVACY_MODE_CHANGED, [])):
            await handler(Event(name=E.PRIVACY_MODE_CHANGED, payload=payload))


async def _pulling(tmp_path: Path) -> tuple[HangingPull, LocalAiService, FakeBus]:
    fake = HangingPull()
    service = LocalAiService(lambda: _deps(fake, tmp_path))
    bus = FakeBus()
    service.watch(bus)
    service.start(install_ollama=False)
    await asyncio.wait_for(fake.pulling.wait(), timeout=2)
    return fake, service, bus


@pytest.mark.parametrize("mode", ["offline", "private"])
async def test_a_switch_to_a_blocking_level_stops_the_pull(tmp_path: Path, mode: str) -> None:
    fake, service, bus = await _pulling(tmp_path)

    await bus.switch(mode)

    assert fake.hung_up
    assert not service.running
    status = service.status()
    assert status["outcome"] == "privacy_blocked" and status["detail"] == mode
    assert status["running"] is False and status["pull_blocked"] is True
    assert status["progress"] is None
    assert not (tmp_path / "user.yaml").exists()


async def test_a_switch_to_a_permissive_level_lets_the_pull_run(tmp_path: Path) -> None:
    fake, service, bus = await _pulling(tmp_path)

    await bus.switch("full")

    assert service.running and not fake.hung_up
    await service.stop()
    assert bus.handlers[E.PRIVACY_MODE_CHANGED] == []


def test_install_watches_privacy_changes_on_the_core_bus() -> None:
    bus = FakeBus()
    core: Any = SimpleNamespace(
        config=SimpleNamespace(ai=SimpleNamespace(model_dump=dict)),
        security=SimpleNamespace(privacy=SimpleNamespace(mode=PrivacyMode.BALANCED)),
        state=SimpleNamespace(get=lambda _key: "companion"),
        registry=RequestRegistry(),
        tool_registry=None,
        tool_executor=None,
        bus=bus,
    )
    localai_install.install(core)
    assert bus.handlers[E.PRIVACY_MODE_CHANGED]
