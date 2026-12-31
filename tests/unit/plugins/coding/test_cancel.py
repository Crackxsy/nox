"""A cancelled `coding.session.start` ends the Claude Code CLI and everything it started."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import psutil
import pytest
from nox_plugin_coding import create

from .conftest import FakeClient, make_api
from .test_kill_switch import _wait_for_pid

pytestmark = pytest.mark.timeout(30)


async def _gone(pid: int) -> bool:
    for _ in range(100):
        try:
            if psutil.Process(pid).status() == psutil.STATUS_ZOMBIE:
                return True
        except psutil.NoSuchProcess:
            return True
        await asyncio.sleep(0.05)
    return False


def _plugin(client: FakeClient, command: list[str], workspace: Path, mode: str):
    api = make_api(client, filesystem_roots=[str(workspace)])
    plugin = create(api)
    plugin.runner._command_override = command
    plugin.runner._env = {
        **os.environ,
        "FAKE_CLI_MODE": mode,
        "FAKE_CLI_PIDFILE": str(workspace / "pid"),
        "FAKE_CLI_CHILD_PIDFILE": str(workspace / "child"),
    }
    return api, plugin


async def test_cancelling_the_tool_call_ends_the_session(
    fake_client: FakeClient, fake_cli_command: list[str], tmp_path: Path
) -> None:
    api, plugin = _plugin(fake_client, fake_cli_command, tmp_path, "hang")
    await plugin.start()
    try:
        task = asyncio.create_task(
            api.tools.call("coding.session.start", {"target": str(tmp_path), "prompt": "hang"})
        )
        pid = await _wait_for_pid(tmp_path / "pid")

        task.cancel()
        await asyncio.wait({task}, timeout=10)

        assert task.cancelled()
        assert await _gone(pid)
        (record,) = plugin.runner.sessions.values()
        assert record.outcome.value == "cancelled"
        assert record.process is None
        ended = [p for n, p in fake_client.events if n == "coding.session_ended"]
        assert [p["outcome"] for p in ended] == ["cancelled"]
    finally:
        await plugin.stop()


@pytest.mark.parametrize("how", ["cancel", "session_stop", "plugin_stop"])
async def test_what_the_cli_started_ends_with_it(
    fake_client: FakeClient, fake_cli_command: list[str], tmp_path: Path, how: str
) -> None:
    api, plugin = _plugin(fake_client, fake_cli_command, tmp_path, "child")
    await plugin.start()
    child = 0
    try:
        task = asyncio.create_task(
            api.tools.call("coding.session.start", {"target": str(tmp_path), "prompt": "hang"})
        )
        pid = await _wait_for_pid(tmp_path / "pid")
        child = await _wait_for_pid(tmp_path / "child")

        if how == "cancel":
            task.cancel()
        elif how == "session_stop":
            (session_id,) = plugin.runner.sessions
            await api.tools.call("coding.session.stop", {"session_id": session_id})
        else:
            await plugin.stop()
        await asyncio.wait({task}, timeout=10)

        assert task.done()
        assert await _gone(pid)
        assert await _gone(child)
    finally:
        await plugin.stop()
        if child and psutil.pid_exists(child):
            psutil.Process(child).kill()


@pytest.mark.parametrize("how", ["cancel", "session_stop", "kill_switch"])
async def test_a_repair_attempt_is_ended_too(
    fake_client: FakeClient, fake_cli_command: list[str], tmp_path: Path, how: str
) -> None:
    api, plugin = _plugin(fake_client, fake_cli_command, tmp_path, "fail_then_hang")
    await plugin.start()
    try:
        task = asyncio.create_task(
            api.tools.call("coding.session.start", {"target": str(tmp_path), "prompt": "fix"})
        )
        pid = await _wait_for_pid(tmp_path / "pid.repair")

        if how == "cancel":
            task.cancel()
        elif how == "session_stop":
            (session_id,) = plugin.runner.sessions
            await api.tools.call("coding.session.stop", {"session_id": session_id})
        else:
            await fake_client.fire("security.kill_switch")
        await asyncio.wait({task}, timeout=10)

        assert task.done()
        assert await _gone(pid)
        (record,) = plugin.runner.sessions.values()
        assert record.outcome.value == "cancelled"
        assert record.repair_attempts == 1
    finally:
        await plugin.stop()
