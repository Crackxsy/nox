"""A server counts as stopped only once its process is confirmed gone, and a start that is under way
while everything stops does not get through."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from nox.mcp.launch import LaunchedServer, ProcessLauncher
from nox.mcp.policy import fingerprint
from nox.mcp.servers import ApprovalStore, McpServerManager, ServerState
from nox.tools.registry import ToolRegistry

from .test_servers import Audit, Holder, manager, server


class Launcher(ProcessLauncher):
    """Real processes, counted; `gate` holds a launch back, `refuse` makes a stop fail."""

    def __init__(self) -> None:
        super().__init__()
        self.launched: list[LaunchedServer] = []
        self.entered = asyncio.Event()
        self.gate = asyncio.Event()
        self.gate.set()
        self.refuse = 0
        self._real: list[Any] = []

    async def launch(self, *args: Any, **kwargs: Any) -> LaunchedServer:
        self.entered.set()
        await self.gate.wait()
        process = await super().launch(*args, **kwargs)
        terminate = process.terminate
        self._real.append(terminate)

        async def refusable(timeout_s: float = 2.0) -> None:
            if self.refuse:
                self.refuse -= 1
                raise OSError("access denied")
            await terminate(timeout_s)

        process.terminate = refusable  # type: ignore[method-assign]
        self.launched.append(process)
        return process

    async def cleanup(self) -> None:
        for terminate in self._real:
            await terminate()


@pytest.fixture
def registry() -> ToolRegistry:
    return ToolRegistry()


@pytest.fixture
async def launcher():
    launcher = Launcher()
    yield launcher
    launcher.gate.set()
    await launcher.cleanup()


def build(tmp_path: Path, registry: ToolRegistry, launcher: Launcher) -> McpServerManager:
    return manager(tmp_path, registry, Holder([server()]), launcher=launcher)


async def test_a_second_halt_tries_the_unconfirmed_process_again(
    tmp_path: Path, registry: ToolRegistry, launcher: Launcher
) -> None:
    mgr = build(tmp_path, registry, launcher)
    await mgr.start()
    launcher.refuse = 1
    with pytest.raises(RuntimeError, match="fake"):
        await mgr.halt()
    assert launcher.launched[0].returncode is None

    await mgr.halt()

    assert launcher.launched[0].returncode is not None


async def test_nothing_is_started_while_the_old_process_is_held(
    tmp_path: Path, registry: ToolRegistry, launcher: Launcher
) -> None:
    mgr = build(tmp_path, registry, launcher)
    await mgr.start()
    launcher.refuse = 100
    with pytest.raises(RuntimeError):
        await mgr.halt()

    await mgr.resume()

    assert len(launcher.launched) == 1
    assert mgr.status()[0]["state"] == ServerState.FAILED.value
    assert registry.names() == []


@pytest.mark.parametrize("action", ["remove", "disable"])
async def test_removing_or_switching_off_says_when_the_process_stays(
    tmp_path: Path, registry: ToolRegistry, launcher: Launcher, action: str
) -> None:
    mgr = build(tmp_path, registry, launcher)
    await mgr.start()
    launcher.refuse = 1

    if action == "remove":
        answer = await mgr.remove("fake", by="dashboard")
    else:
        answer = await mgr.set_enabled("fake", False, by="dashboard")

    assert answer["ok"] is False
    assert mgr.server_ids() == ["fake"]
    assert registry.names() == []
    await mgr.halt()  # the handle is still there, so this can end it
    assert launcher.launched[0].returncode is not None


async def test_a_start_still_under_way_does_not_count_as_stopped(
    tmp_path: Path, registry: ToolRegistry, launcher: Launcher
) -> None:
    mgr = build(tmp_path, registry, launcher)
    launcher.gate.clear()
    starting = asyncio.create_task(mgr.start())
    await launcher.entered.wait()

    with pytest.raises(RuntimeError, match="fake"):
        await asyncio.wait_for(mgr.halt(), 1.8)

    launcher.gate.set()
    await asyncio.wait_for(starting, 20)
    assert launcher.launched[0].returncode is not None
    assert mgr.status()[0]["state"] != ServerState.RUNNING.value
    assert registry.names() == []


async def test_a_start_that_ends_during_the_halt_is_ended_with_it(
    tmp_path: Path, registry: ToolRegistry, launcher: Launcher
) -> None:
    mgr = build(tmp_path, registry, launcher)
    launcher.gate.clear()
    starting = asyncio.create_task(mgr.start())
    await launcher.entered.wait()

    asyncio.get_running_loop().call_later(0.05, launcher.gate.set)
    await asyncio.wait_for(mgr.halt(), 1.8)

    assert launcher.launched[0].returncode is not None
    assert registry.names() == []
    await asyncio.wait_for(starting, 20)
    assert mgr.status()[0]["state"] == ServerState.STOPPED.value


async def test_two_stops_at_once_both_succeed(
    tmp_path: Path, registry: ToolRegistry, launcher: Launcher
) -> None:
    mgr = build(tmp_path, registry, launcher)
    await mgr.start()

    await asyncio.gather(mgr.halt(), mgr.halt())

    assert launcher.launched[0].returncode is not None


async def test_a_removal_that_could_not_stop_the_process_is_lasting(
    tmp_path: Path, registry: ToolRegistry, launcher: Launcher
) -> None:
    holder, audit, revoked = Holder([server()]), Audit(), []
    mgr = manager(tmp_path, registry, holder, launcher=launcher, audit=audit, revoked=revoked)
    await mgr.start()
    launcher.refuse = 1

    answer = await mgr.remove("fake", by="dashboard")

    assert answer["ok"] is False
    assert [s.enabled for s in holder.config.servers] == [False]
    approvals = ApprovalStore(tmp_path / "approved.json")
    assert not approvals.approved("fake", fingerprint(server()))
    assert "session:mcp/fake." in revoked
    assert (audit.rows[-1]["action"], audit.rows[-1]["result"]) == ("server.remove", "failed")

    restarted = manager(tmp_path, registry, holder, launcher=launcher, approve=False)
    await restarted.start()
    assert restarted.status()[0]["state"] == ServerState.DISABLED.value
    assert len(launcher.launched) == 1 and registry.names() == []

    assert (await mgr.remove("fake", by="dashboard"))["ok"] is True
    assert holder.config.servers == [] and launcher.launched[0].returncode is not None


async def cannot_write(_servers: Any) -> None:
    raise OSError("disk full")


@pytest.mark.parametrize("action", ["remove", "disable"])
async def test_a_setting_that_cannot_be_saved_does_not_keep_the_server_running(
    tmp_path: Path, registry: ToolRegistry, launcher: Launcher, action: str
) -> None:
    audit, revoked = Audit(), []
    mgr = manager(
        tmp_path, registry, Holder([server()]), launcher=launcher, audit=audit, revoked=revoked
    )
    await mgr.start()
    mgr._persist = cannot_write

    if action == "remove":
        answer = await mgr.remove("fake", by="dashboard")
    else:
        answer = await mgr.set_enabled("fake", False, by="dashboard")

    assert answer["ok"] is False
    assert launcher.launched[0].returncode is not None and registry.names() == []
    assert "session:mcp/fake." in revoked
    assert audit.rows[-1]["result"] == "failed"
    assert mgr.server_ids() == ["fake"]


async def test_a_tool_that_cannot_be_unregistered_does_not_keep_the_process(
    tmp_path: Path, registry: ToolRegistry, launcher: Launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    mgr = build(tmp_path, registry, launcher)
    await mgr.start()

    def refuse(_name: str) -> None:
        raise KeyError("gone")

    monkeypatch.setattr(registry, "unregister", refuse)

    await mgr.halt()

    assert launcher.launched[0].returncode is not None


async def test_a_grant_that_cannot_be_revoked_does_not_keep_the_server_switched_on(
    tmp_path: Path, registry: ToolRegistry, launcher: Launcher
) -> None:
    holder = Holder([server()])
    mgr = manager(tmp_path, registry, holder, launcher=launcher)
    await mgr.start()

    def refuse(_scope: str) -> None:
        raise OSError("not writable")

    mgr._revoke_grants = refuse

    answer = await mgr.remove("fake", by="dashboard")

    assert answer["ok"] is False
    assert [s.enabled for s in holder.config.servers] == [False]
    assert launcher.launched[0].returncode is not None
    approvals = ApprovalStore(tmp_path / "approved.json")
    assert not approvals.approved("fake", fingerprint(server()))
