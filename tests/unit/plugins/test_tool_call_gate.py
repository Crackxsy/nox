"""`plugin.tool.call` runs through the core's `ToolExecutor`: validated, audited, under the time
limit and the kill switch like any other tool call."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from nox.core.events import E
from nox.ipc.errors import IpcError
from nox.plugins.manager import PluginToolCall
from nox.security.model import Decision, Risk
from nox.tools.registry import ToolSpec
from tests.unit.plugins.conftest import FakeEngine, write_manifest
from tests.unit.plugins.test_lifecycle import Harness, build, wait_until


class TextInput(BaseModel):
    text: str


@pytest.fixture
async def running(plugins_dir: Path) -> AsyncIterator[Harness]:
    write_manifest(plugins_dir, "demo")
    built = build(plugins_dir)
    await built.manager.start()
    await built.register()
    try:
        yield built
    finally:
        await built.manager.stop("test")


async def call(harness: Harness, name: str = "demo.ping", **arguments: Any) -> dict[str, Any]:
    return await harness.manager._h_tool_call(
        harness.context(), PluginToolCall(name=name, input=arguments)
    )


def forwarded(harness: Harness) -> list[Any]:
    return [r for r in harness.hub.requests if r[1] == "tool.call"]


def core_tool(harness: Harness, ran: list[dict[str, Any]]) -> None:
    async def handler(payload: dict[str, Any]) -> dict[str, Any]:
        ran.append(payload)
        return {"done": True}

    harness.manager.tools.register(
        ToolSpec(
            name="core.act",
            description="",
            input_model=TextInput,
            risk=Risk.LOW,
            handler=handler,
        )
    )


async def test_every_call_is_audited_with_the_plugin_as_actor(running: Harness) -> None:
    await call(running)

    entry = running.tool_audit.entries[-1]
    assert (entry["actor"], entry["tool"], entry["action"]) == ("plugin:demo", "demo", "ping")
    assert entry["result"] == "ok"


async def test_an_unknown_tool_is_refused_and_audited(running: Harness) -> None:
    with pytest.raises(IpcError) as exc:
        await call(running, "no.such")

    assert exc.value.code == "not_found"
    assert running.tool_audit.entries[-1]["result"] == "refused"


async def test_an_engaged_kill_switch_stops_the_call(running: Harness) -> None:
    await running.killswitch.trigger(by="test")

    with pytest.raises(IpcError) as exc:
        await call(running)

    assert exc.value.code == "permission.denied"
    assert forwarded(running) == []
    assert running.tool_audit.entries[-1]["result"] == "denied"


async def test_the_kill_switch_aborts_a_call_that_is_running(running: Harness) -> None:
    started = asyncio.Event()

    async def hang(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        started.set()
        await asyncio.sleep(30)
        return {}

    running.hub.request = hang  # type: ignore[method-assign]
    pending = asyncio.ensure_future(call(running))
    await started.wait()
    await wait_until(lambda: any(p == E.SECURITY_KILL_SWITCH for p, _ in running.bus.subs))

    await running.killswitch.trigger(by="test")

    with pytest.raises(IpcError) as exc:
        await pending
    assert exc.value.code == "unavailable"
    assert running.tool_audit.entries[-1]["result"] == "aborted"
    del running.hub.request


async def test_the_input_is_validated_before_a_core_tool_runs(running: Harness) -> None:
    ran: list[dict[str, Any]] = []
    core_tool(running, ran)

    with pytest.raises(IpcError) as exc:
        await call(running, "core.act", wrong="field")

    assert exc.value.code == "validation.failed"
    assert ran == []
    assert running.tool_audit.entries[-1]["result"] == "validation_failed"


async def test_the_rules_see_the_target_and_the_origin(running: Harness) -> None:
    await call(running, target="Pause")

    request = running.engine.checked[-1]
    assert (request.agent, request.origin, request.target) == ("plugin", "plugin", "Pause")


async def test_a_call_that_needs_a_confirmation_asks_nobody_and_is_audited(
    plugins_dir: Path,
) -> None:
    write_manifest(plugins_dir, "demo")
    built = build(plugins_dir, engine=FakeEngine(decision=Decision.CONFIRM))
    try:
        await built.manager.start()
        await built.register()
        with pytest.raises(IpcError, match="not implemented"):
            await call(built)
        assert forwarded(built) == []
        assert built.tool_audit.entries[-1]["result"] == "denied"
        assert built.tool_audit.entries[-1]["decision"] == "deny"
    finally:
        await built.manager.stop("test")


@pytest.mark.parametrize(
    ("code", "retryable"), [("unavailable", True), ("timeout", True), ("validation.failed", False)]
)
async def test_the_targets_error_code_and_retryability_reach_the_caller(
    running: Harness, code: str, retryable: bool
) -> None:
    running.hub.responses["tool.call"] = IpcError(code, "no", retryable=retryable)

    with pytest.raises(IpcError) as exc:
        await call(running)

    assert (exc.value.code, exc.value.retryable) == (code, retryable)
    assert running.tool_audit.entries[-1]["result"] == "failed"
    del running.hub.responses["tool.call"]
