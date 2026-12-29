"""Every part a kill has to stop is a stop hook, so a stop that failed shows in the report."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from nox.core.bus import AsyncEventBus
from nox.core.config import NoxConfig
from nox.desktop.computer_use import ComputerUse
from nox.desktop.install import _install_computer_use
from nox.mcp.install import McpClientRuntime, McpRuntime
from nox.security.killswitch import KillSwitchService
from nox.skills.install import SkillsRuntime
from nox.tools.registry import ToolRegistry


class Stop:
    """A part's stop that counts its calls and fails on request."""

    def __init__(self) -> None:
        self.calls = 0
        self.fails = True

    async def __call__(self) -> None:
        self.calls += 1
        if self.fails:
            raise OSError("still running")


def world() -> tuple[SimpleNamespace, KillSwitchService]:
    bus = AsyncEventBus()
    killswitch = KillSwitchService(bus=bus)
    core = SimpleNamespace(bus=bus, security=SimpleNamespace(killswitch=killswitch))
    return core, killswitch


def mcp_servers(stop: Stop) -> tuple[str, Any]:
    return "mcp.servers", McpClientRuntime(SimpleNamespace(halt=stop))  # type: ignore[arg-type]


def mcp_session(stop: Stop) -> tuple[str, Any]:
    provider = SimpleNamespace(conversation=SimpleNamespace(kill=stop))
    return "mcp.session", McpRuntime(None, provider)  # type: ignore[arg-type]


def skills(stop: Stop) -> tuple[str, Any]:
    return "skills.build", SkillsRuntime(SimpleNamespace(halt=stop))  # type: ignore[arg-type]


@pytest.mark.parametrize("part", [mcp_servers, mcp_session, skills])
async def test_a_failed_stop_is_in_the_report_and_runs_once(part) -> None:
    core, killswitch = world()
    stop = Stop()
    name, runtime = part(stop)
    runtime.watch(core)

    report = await killswitch.engage("tray")

    assert report.hooks[name] == "error:OSError"
    assert stop.calls == 1


async def test_a_failed_end_of_computer_use_is_in_the_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ended: list[str] = []

    def end_session(_self: ComputerUse, reason: str) -> None:
        ended.append(reason)
        raise OSError("input still held")

    monkeypatch.setattr(ComputerUse, "end_session", end_session)
    core, killswitch = world()
    nothing = lambda *_a, **_k: None  # noqa: E731
    core.config = NoxConfig()
    core.security.engine = SimpleNamespace(pending=list, grant_temporary=nothing, revoke=nothing)
    core.security.audit = SimpleNamespace(append=nothing)
    core.tool_registry = ToolRegistry()
    core.registry = None
    _install_computer_use(core)  # type: ignore[arg-type]

    report = await killswitch.engage("tray")

    assert report.hooks["desktop.computer_use"] == "error:OSError"
    assert ended == ["kill switch"]


async def test_a_hook_that_swallows_its_timeout_is_not_reported_as_done() -> None:
    killswitch = KillSwitchService(hook_timeout_s=0.05)

    async def swallows() -> None:
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            return

    killswitch.register_stop_hook("part", swallows)

    report = await asyncio.wait_for(killswitch.engage("tray"), 2.0)

    assert report.hooks["part"] == "timeout"
