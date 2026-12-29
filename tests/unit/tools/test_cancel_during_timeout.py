"""A caller that is cancelled while a timed-out tool is still tidying up stays cancelled, and a
stop ends a turn even if that turn has outlived an earlier cancellation."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from typing import Any

import pytest

from nox.ai.base import AiChunk, AiRequest, ToolCallRequest
from nox.ai.tooluse import OfferedTool
from nox.core.events import E
from nox.core.toolloop import ToolLoop
from nox.security.audit import SqliteAuditLog
from nox.security.model import Risk
from nox.security.permissions import DefaultPermissionEngine
from nox.tools.executor import ToolExecutor, ToolResult
from nox.tools.registry import ToolRegistry, ToolSpec
from tests.unit.fakes import FakeBus, FakeRouter, make_orchestrator, wait_until
from tests.unit.tools.conftest import FakeKillSwitch
from tests.unit.tools.test_executor import EmptyInput

NAME = "demo.slow"


class SlowToStop:
    """A handler that hangs, and takes a while to let go once it is cancelled."""

    def __init__(self) -> None:
        self.tidying = asyncio.Event()
        self.release = asyncio.Event()

    async def __call__(self, _arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            await asyncio.sleep(30)
        finally:
            self.tidying.set()
            await self.release.wait()
        return {}


class AsksForTheTool(FakeRouter):
    """First step: one tool call. Every later step: an answer that takes its time."""

    async def stream(self, request: AiRequest) -> AsyncIterator[AiChunk]:
        if not self.requests:
            self.requests.append(request)
            call = ToolCallRequest(id="c1", name=NAME, arguments={})
            yield AiChunk(request_id=request.request_id, delta="", done=True, tool_calls=[call])
            return
        async for chunk in super().stream(request):
            yield chunk


@pytest.fixture
def handler(registry: ToolRegistry) -> SlowToStop:
    slow = SlowToStop()
    registry.register(
        ToolSpec(name=NAME, description="", input_model=EmptyInput, risk=Risk.READ, handler=slow)
    )
    return slow


@pytest.fixture
def executor(
    registry: ToolRegistry,
    engine: DefaultPermissionEngine,
    audit: SqliteAuditLog,
    bus: FakeBus,
    killswitch: FakeKillSwitch,
) -> ToolExecutor:
    return ToolExecutor(registry, engine, audit, bus, killswitch, timeout_s=0.01)


async def test_a_cancel_during_the_timeout_clean_up_reaches_the_caller(
    executor: ToolExecutor, handler: SlowToStop, audit: SqliteAuditLog
) -> None:
    caller = asyncio.create_task(executor.call("core", NAME, {}, mode="normal"))
    await asyncio.wait_for(handler.tidying.wait(), 1.0)

    caller.cancel()
    handler.release.set()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(caller, 1.0)
    assert [entry.result for entry in audit.entries()][-1] == "aborted"


async def test_a_failing_audit_log_does_not_turn_a_cancel_into_a_tool_error(
    executor: ToolExecutor,
    handler: SlowToStop,
    audit: SqliteAuditLog,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(**_entry: Any) -> None:
        raise RuntimeError("audit store gone")

    monkeypatch.setattr(audit, "append", broken)
    executor._timeout_s = 5.0
    handler.release.set()
    caller = asyncio.create_task(executor.call("core", NAME, {}, mode="normal"))
    await asyncio.sleep(0.02)

    caller.cancel()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(caller, 1.0)


@pytest.fixture
def orch_with_tool(executor: ToolExecutor):
    orch, bus, _router, speaker, _turns = make_orchestrator(speak=False)
    router = AsksForTheTool(bus)
    router.delay = 30.0
    orch.router = router

    async def call(name: str, arguments: dict[str, Any]) -> ToolResult:
        return await executor.call("core", name, arguments, mode="normal")

    offered = OfferedTool(name=NAME, description="", schema={})
    orch.tool_loop = ToolLoop(offer=lambda: [offered], call=call)
    return orch, bus, router


async def test_a_barge_in_during_the_timeout_clean_up_ends_the_turn(
    orch_with_tool, handler: SlowToStop
) -> None:
    orch, _bus, router = orch_with_tool
    await orch.start()
    turn = asyncio.create_task(orch.handle_text("nimm das Werkzeug", channel="chat:a"))
    await asyncio.wait_for(handler.tidying.wait(), 1.0)

    cancelling = asyncio.create_task(orch.cancel(reason="barge_in"))
    await asyncio.sleep(0)
    handler.release.set()

    await asyncio.wait_for(cancelling, 1.0)
    assert turn.done() and turn.cancelled()
    assert len(router.requests) == 1
    await orch.stop()


async def test_the_kill_switch_after_a_barge_in_during_the_clean_up_ends_the_turn(
    orch_with_tool, handler: SlowToStop
) -> None:
    orch, bus, router = orch_with_tool
    await orch.start()
    turn = asyncio.create_task(orch.handle_text("nimm das Werkzeug", channel="chat:a"))
    await asyncio.wait_for(handler.tidying.wait(), 1.0)

    barge = asyncio.create_task(orch.cancel(reason="barge_in"))
    await asyncio.sleep(0)
    kill = asyncio.create_task(bus.fire(E.SECURITY_KILL_SWITCH, {}))
    await asyncio.sleep(0)
    handler.release.set()

    await asyncio.wait_for(asyncio.gather(barge, kill), 1.0)
    assert turn.done() and turn.cancelled()
    assert len(router.requests) == 1
    await orch.stop()


@pytest.mark.parametrize("earlier", ["barge_in", "new_input"])
@pytest.mark.parametrize(
    "stop", ["kill_switch", "kill", "stopping", "stop", "user_stop", "private_mode_off"]
)
async def test_a_stop_ends_a_turn_that_outlived_an_earlier_cancel(stop: str, earlier: str) -> None:
    orch, bus, router, _speaker, _turns = make_orchestrator(speak=False)
    router.delay = 30.0
    survived = asyncio.Event()
    stream = router.stream

    async def swallows_one_cancel(request: AiRequest) -> AsyncIterator[AiChunk]:
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.sleep(30)
        survived.set()
        async for chunk in stream(request):
            yield chunk

    router.stream = swallows_one_cancel
    await orch.start()
    turn = asyncio.create_task(orch.handle_text("erzähl mir etwas", channel="chat:a"))
    await asyncio.sleep(0.02)
    barge = asyncio.create_task(orch.cancel(reason=earlier))
    await asyncio.wait_for(survived.wait(), 1.0)

    if stop == "kill_switch":
        await asyncio.wait_for(bus.fire(E.SECURITY_KILL_SWITCH, {}), 1.0)
    elif stop == "stopping":
        await asyncio.wait_for(bus.fire(E.SYSTEM_STOPPING, {}), 1.0)
    elif stop == "kill":
        await asyncio.wait_for(orch.cancel(reason="kill"), 1.0)
    elif stop == "stop":
        await asyncio.wait_for(orch.stop(), 1.0)
    elif stop == "user_stop":
        await asyncio.wait_for(orch.handle_text("stopp", channel="chat:a"), 1.0)
    else:
        await asyncio.wait_for(orch.end_private_session(), 1.0)

    await wait_until(turn.done, what="the turn ends")
    assert turn.cancelled()
    await asyncio.wait_for(barge, 1.0)
    if stop != "stop":
        await orch.stop()


async def test_the_kill_switch_ends_the_tools_before_it_waits_for_the_turn() -> None:
    orch, bus, router, _speaker, _turns = make_orchestrator(speak=False)
    router.delay = 30.0
    order: list[str] = []
    ended = asyncio.Event()
    stream = router.stream

    async def lets_go_only_after_the_tools(request: AiRequest) -> AsyncIterator[AiChunk]:
        try:
            async for chunk in stream(request):
                yield chunk
        finally:
            await ended.wait()
            order.append("turn over")

    class Tools(ToolLoop):
        async def end_all(self) -> None:
            order.append("tools ended")
            ended.set()

    async def unused(_name: str, _arguments: dict[str, Any]) -> ToolResult:
        raise AssertionError("no tool is called")

    orch.tool_loop = Tools(offer=lambda: [], call=unused)
    router.stream = lets_go_only_after_the_tools
    await orch.start()
    turn = asyncio.create_task(orch.handle_text("erzähl mir etwas", channel="chat:a"))
    await wait_until(lambda: bool(router.requests), what="the model is asked")

    await asyncio.wait_for(bus.fire(E.SECURITY_KILL_SWITCH, {}), 1.0)

    assert order == ["tools ended", "turn over"]
    await asyncio.gather(turn, return_exceptions=True)
    await orch.stop()
