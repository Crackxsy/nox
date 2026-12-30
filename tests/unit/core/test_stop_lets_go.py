"""A stop lets go of everything: the model request, and turns still waiting at shutdown."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest

from nox.ai.base import AiChunk, AiRequest, AiRole, ProviderInfo
from nox.ai.router import DefaultRouter, RouterConfig
from nox.core.events import E, HealthStatus
from tests.unit.fakes import make_orchestrator, wait_until


class EndlessModel:
    """Says one sentence and then keeps the request open."""

    def __init__(self) -> None:
        self.closed = False
        self.info = ProviderInfo(
            id="ollama",
            display_name="model",
            local=True,
            roles=set(AiRole),
            status=HealthStatus.AVAILABLE,
        )

    async def health(self) -> ProviderInfo:
        return self.info

    async def stream(self, request: AiRequest) -> AsyncIterator[AiChunk]:
        try:
            yield AiChunk(request_id=request.request_id, delta="Hallo Welt. ")
            await asyncio.sleep(30)
        finally:
            self.closed = True  # where a provider closes its connection or interrupts


class SlowSpeaker:
    def __init__(self) -> None:
        self.speaking = asyncio.Event()

    async def say(self, _request: Any) -> None:
        self.speaking.set()
        await asyncio.sleep(30)

    async def interrupt(self, *, reason: str) -> None:
        pass


@pytest.mark.parametrize("how", ["phrase", "kill_switch"])
async def test_a_stop_while_speaking_closes_the_model_request(how: str) -> None:
    orch, bus, _router, _speaker, _turns = make_orchestrator(speak=True)
    model = EndlessModel()
    orch.router = DefaultRouter([model], bus, RouterConfig(fallback_chain=["ollama"]))
    speaker = SlowSpeaker()
    orch.speaker = speaker
    await orch.start()
    turn = asyncio.create_task(orch.handle_text("erzähl mir etwas", channel="chat:a"))
    await asyncio.wait_for(speaker.speaking.wait(), 2.0)

    if how == "phrase":
        await asyncio.wait_for(orch.handle_text("stopp", channel="chat:a"), 2.0)
    else:
        await asyncio.wait_for(bus.fire(E.SECURITY_KILL_SWITCH, {}), 2.0)

    assert turn.done() and turn.cancelled()
    assert model.closed, "the model request is still open after the stop"
    await orch.stop()


async def test_no_waiting_turn_starts_once_shutdown_began() -> None:
    orch, bus, router, _speaker, _turns = make_orchestrator(speak=False)
    router.delay = 30.0
    await orch.start()
    first = asyncio.create_task(orch.handle_text("eins", channel="chat:a"))
    await wait_until(lambda: len(router.requests) == 1, what="the first request never started")
    waiting = [
        asyncio.create_task(orch.handle_text(text, channel="node:x", barge_in=False))
        for text in ("zwei", "drei")
    ]
    await asyncio.sleep(0.05)

    await asyncio.wait_for(bus.fire(E.SYSTEM_STOPPING, {}), 2.0)
    await asyncio.wait_for(orch.stop(), 2.0)
    await asyncio.sleep(0.2)
    asked = len(router.requests)
    for task in [first, *waiting]:
        task.cancel()
    await asyncio.gather(first, *waiting, return_exceptions=True)

    assert asked == 1
