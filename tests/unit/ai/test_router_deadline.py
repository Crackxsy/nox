"""A model that does not answer leaves time for the way around it.

These run on the real clock on purpose: a clock that does not move hides a fallback that gets no
time at all.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator

import pytest

from nox.ai.base import AiChunk, AiRequest, AiRole
from nox.ai.config import RouterConfig
from nox.ai.errors import NoProviderAvailableError, NoProviderCause
from nox.core.events import E, HealthStatus

from .conftest import FakeBus, FakeProvider, make_request
from .test_router import build


def config(*providers: FakeProvider, first_chunk: float = 0.1) -> RouterConfig:
    return RouterConfig(
        fallback_chain=[p.pid for p in providers], first_chunk_timeout_s=first_chunk
    )


async def answer(router, request) -> str:
    return "".join([c.delta async for c in router.stream(request)])


async def test_a_hanging_first_choice_leaves_the_fallback_time_to_answer(bus: FakeBus) -> None:
    hanging = FakeProvider("claude_code", local=False, delay_s=30)
    slow = FakeProvider("ollama", delay_s=0.1, chunks=["lokal"])
    router = build(bus, hanging, slow, clock=time.monotonic)

    assert await answer(router, make_request(timeout_s=1.0)) == "lokal"

    states = {info.id: info.status for info in await router.providers()}
    assert states["ollama"] is HealthStatus.AVAILABLE


async def test_the_wait_for_the_first_word_is_shorter_than_the_turn(bus: FakeBus) -> None:
    hanging = FakeProvider("claude_code", local=False, delay_s=30)
    local = FakeProvider("ollama", chunks=["lokal"])
    router = build(bus, hanging, local, config=config(hanging, local), clock=time.monotonic)

    started = time.monotonic()
    assert await answer(router, make_request(timeout_s=30)) == "lokal"

    assert time.monotonic() - started < 2.0
    assert "timeout" in bus.of(E.AI_REQUEST_FAILED)[0].payload["error"]


async def test_a_hanging_cloud_model_without_a_local_one_ends_in_a_timeout(bus: FakeBus) -> None:
    hanging = FakeProvider("claude_code", local=False, delay_s=30)
    router = build(bus, hanging, config=config(hanging), clock=time.monotonic)

    with pytest.raises(NoProviderAvailableError) as failed:
        await answer(router, make_request(timeout_s=30))

    assert failed.value.cause is NoProviderCause.TIMEOUT


async def test_the_fixed_answers_are_reached_also_when_the_time_is_used_up(bus: FakeBus) -> None:
    hanging = FakeProvider("ollama", delay_s=30)
    rules = FakeProvider("rules", chunks=["offline"])
    router = build(bus, hanging, rules, clock=time.monotonic)

    assert await answer(router, make_request(timeout_s=0.1)) == "offline"


async def test_the_only_local_model_may_take_its_time_to_start(bus: FakeBus) -> None:
    cold = FakeProvider("ollama", delay_s=0.3, chunks=["warm"])
    rules = FakeProvider("rules", chunks=["offline"])
    router = build(bus, cold, rules, config=config(cold, rules), clock=time.monotonic)

    assert await answer(router, make_request(timeout_s=5)) == "warm"


async def test_a_reasoning_model_may_think_longer_than_the_first_word_limit(bus: FakeBus) -> None:
    thinking = FakeProvider("claude_code", local=False, delay_s=0.3, chunks=["gründlich"])
    local = FakeProvider("ollama", chunks=["lokal"])
    router = build(bus, thinking, local, config=config(thinking, local), clock=time.monotonic)

    assert await answer(router, make_request(role=AiRole.REASON, timeout_s=5)) == "gründlich"


@pytest.mark.parametrize("privacy_mode", ["private", "offline"])
async def test_the_way_around_never_leads_to_the_cloud_in_a_private_mode(
    bus: FakeBus, privacy_mode: str
) -> None:
    local = FakeProvider("ollama", delay_s=30)
    cloud = FakeProvider("claude_code", local=False, chunks=["cloud"])
    rules = FakeProvider("rules", chunks=["offline"])
    router = build(
        bus, local, cloud, rules, config=config(local, cloud, rules), clock=time.monotonic
    )

    request = make_request(privacy_mode=privacy_mode, timeout_s=0.3)
    assert await answer(router, request) == "offline"
    assert cloud.stream_calls == 0


class ActsThenHangs(FakeProvider):
    """Starts a tool and then never says anything."""

    async def stream(self, request: AiRequest) -> AsyncIterator[AiChunk]:
        self.stream_calls += 1
        yield AiChunk(request_id=request.request_id, delta="", tool_activity=["lights"])
        async for chunk in super().stream(request):
            yield chunk


async def test_a_model_that_has_started_a_tool_is_not_asked_again_elsewhere(bus: FakeBus) -> None:
    """The second model would do the same thing a second time."""
    acting = ActsThenHangs("claude_code", local=False, delay_s=30)
    local = FakeProvider("ollama", chunks=["lokal"])
    router = build(bus, acting, local, config=config(acting, local), clock=time.monotonic)

    with pytest.raises(NoProviderAvailableError):
        await answer(router, make_request(timeout_s=0.3))

    assert local.stream_calls == 0
