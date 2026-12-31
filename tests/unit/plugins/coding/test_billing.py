"""A coding session runs on the subscription only, and reports how much it sent and got back."""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psutil
import pytest
import yaml
from nox_plugin_coding import create
from nox_plugin_coding.session import (
    SessionOutcome,
    SessionRunner,
    SessionStage,
    SessionUnavailableError,
)

from nox.core.state import PrivacyMode
from nox.plugins.api import PluginApi

from .conftest import FakeClient, make_api

MANIFEST = Path(__file__).resolve().parents[4] / "plugins" / "coding" / "manifest.yaml"


async def test_a_session_counts_what_it_sent_and_got(
    tmp_path: Path, fake_cli_command: list[str]
) -> None:
    runner = SessionRunner(command_override=fake_cli_command)

    record = await runner.start(workspace=str(tmp_path), prompt="Tu etwas")

    assert record.chars_in == len("Tu etwas") and record.model == "fake-model"


async def test_no_session_starts_on_a_paid_login(
    tmp_path: Path, fake_cli_command: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CLI_AUTH_METHOD", "console")
    runner = SessionRunner(command_override=fake_cli_command)
    started: list[str] = []

    with pytest.raises(SessionUnavailableError, match="paid login blocked"):
        await runner.start(
            workspace=str(tmp_path), prompt="x", on_started=lambda r: started.append(r.session_id)
        )
    assert started == []


def _environment(**extra: str) -> dict[str, str]:
    return {**os.environ, **extra}


@pytest.mark.parametrize(
    ("env", "cost"),
    [
        ({"FAKE_CLI_MODE": "overage"}, "extra_usage"),
        ({"FAKE_CLI_MODE": "paid_key", "FAKE_CLI_KEY_SOURCE": "ANTHROPIC_API_KEY"}, "api"),
    ],
    ids=["extra usage", "api key"],
)
async def test_a_session_that_would_be_billed_is_ended_and_not_repaired(
    tmp_path: Path, fake_cli_command: list[str], env: dict[str, str], cost: str
) -> None:
    pidfile = tmp_path / "pid"
    runner = SessionRunner(
        command_override=fake_cli_command,
        env=_environment(FAKE_CLI_PIDFILE=str(pidfile), **env),
    )

    async with asyncio.timeout(15):  # the fake sleeps 30 s unless it is ended
        record = await runner.run_with_repair(workspace=str(tmp_path), prompt="x")

    assert record.outcome is SessionOutcome.FAILED and record.cost == cost
    assert record.repair_attempts == 0 and "billed" in record.last_error
    await _gone(int(pidfile.read_text("utf-8")))


async def test_a_repair_is_not_started_on_a_login_that_turned_paid(
    tmp_path: Path, fake_cli_command: list[str]
) -> None:
    pidfile = tmp_path / "pid"
    env = _environment(FAKE_CLI_MODE="always_fail", FAKE_CLI_PIDFILE=str(pidfile))
    runner = SessionRunner(command_override=fake_cli_command, env=env)

    def switch(_record: object, stage: SessionStage, _tool: object) -> None:
        if stage is SessionStage.REPAIRING:
            pidfile.unlink()
            runner._env = {**env, "FAKE_CLI_AUTH_METHOD": "console"}

    record = await runner.run_with_repair(workspace=str(tmp_path), prompt="x", on_progress=switch)

    assert record.outcome is SessionOutcome.FAILED and record.repair_attempts == 1
    assert "paid login blocked" in record.last_error
    assert not pidfile.exists()  # no second CLI


async def test_resuming_checks_the_login_again(tmp_path: Path, fake_cli_command: list[str]) -> None:
    pidfile = tmp_path / "pid"
    env = _environment(FAKE_CLI_PIDFILE=str(pidfile))
    runner = SessionRunner(command_override=fake_cli_command, env=env)
    record = await runner.start(workspace=str(tmp_path), prompt="x")
    pidfile.unlink()
    runner._env = {**env, "FAKE_CLI_AUTH_METHOD": "console"}

    again = await runner.resume(record.session_id, prompt="y")

    assert again.outcome is SessionOutcome.FAILED and "paid login blocked" in again.last_error
    assert not pidfile.exists()


def _plugin(
    fake_client: FakeClient, fake_cli_command: list[str], tmp_path: Path, **env: str
) -> tuple[PluginApi, Any]:
    api = make_api(fake_client, filesystem_roots=[str(tmp_path)])
    plugin = create(api)
    plugin.runner._command_override = fake_cli_command
    plugin.runner._env = _environment(**env)
    return api, plugin


async def _call(api: PluginApi, tmp_path: Path) -> dict[str, Any]:
    return await api.tools.call("coding.session.start", {"target": str(tmp_path), "prompt": "x"})


async def _gone(pid: int) -> None:
    """A killed process ends a moment after the kill; the fake would otherwise sleep 30 s."""
    async with asyncio.timeout(5):
        while psutil.pid_exists(pid):  # noqa: ASYNC110 - another process
            await asyncio.sleep(0.05)


def _text_of(path: Path) -> str:
    return path.read_text("utf-8") if path.exists() else ""


async def _written(pidfile: Path) -> int:
    async with asyncio.timeout(20):
        while not (text := _text_of(pidfile)):  # noqa: ASYNC110 - another process writes it
            await asyncio.sleep(0.05)
    return int(text)


@pytest.mark.parametrize("mode", [PrivacyMode.PRIVATE, PrivacyMode.OFFLINE])
async def test_a_switch_to_private_or_offline_ends_a_running_session(
    fake_client: FakeClient, fake_cli_command: list[str], tmp_path: Path, mode: PrivacyMode
) -> None:
    pidfile = tmp_path / "pid"
    api, plugin = _plugin(
        fake_client,
        fake_cli_command,
        tmp_path,
        FAKE_CLI_MODE="hang",
        FAKE_CLI_PIDFILE=str(pidfile),
    )
    await plugin.start()
    try:
        task = asyncio.create_task(_call(api, tmp_path))
        pid = await _written(pidfile)
        api.privacy.set(mode)
        await fake_client.fire("privacy.mode_changed", {"current": mode.value})
        async with asyncio.timeout(20):
            await task
        await _gone(pid)
        (failed,) = [p for n, p in fake_client.events if n == "coding.session_failed"]
        assert "privacy mode" in failed["reason"]
        with pytest.raises(Exception, match="privacy mode"):
            await _call(api, tmp_path)
    finally:
        await plugin.stop()


async def test_no_repair_is_started_after_a_privacy_switch(
    tmp_path: Path, fake_cli_command: list[str]
) -> None:
    pidfile = tmp_path / "pid"
    blocked: list[str] = []
    runner = SessionRunner(
        command_override=fake_cli_command,
        env=_environment(FAKE_CLI_MODE="always_fail", FAKE_CLI_PIDFILE=str(pidfile)),
        gate=lambda: blocked[0] if blocked else "",
    )

    def switch(_record: object, stage: SessionStage, _tool: object) -> None:
        if stage is SessionStage.REPAIRING:
            pidfile.unlink()
            blocked.append("privacy mode private does not allow the cloud")

    record = await runner.run_with_repair(workspace=str(tmp_path), prompt="x", on_progress=switch)

    assert record.outcome is SessionOutcome.FAILED and "privacy mode" in record.last_error
    assert not pidfile.exists()


async def test_a_used_up_plan_blocks_new_sessions(
    fake_client: FakeClient, fake_cli_command: list[str], tmp_path: Path
) -> None:
    pidfile = tmp_path / "pid"
    api, plugin = _plugin(fake_client, fake_cli_command, tmp_path, FAKE_CLI_PIDFILE=str(pidfile))
    await plugin.start()
    try:
        until = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
        limit = {"provider": "claude_code", "kind": "overage", "until": until}
        await fake_client.fire("ai.provider_limited", limit)
        with pytest.raises(Exception, match="limit"):
            await _call(api, tmp_path)
        assert not pidfile.exists()
    finally:
        await plugin.stop()


async def test_after_its_own_extra_usage_no_new_session_starts(
    tmp_path: Path, fake_cli_command: list[str]
) -> None:
    pidfile = tmp_path / "pid"
    env = _environment(FAKE_CLI_MODE="overage", FAKE_CLI_PIDFILE=str(pidfile))
    runner = SessionRunner(command_override=fake_cli_command, env=env)
    async with asyncio.timeout(15):
        await runner.start(workspace=str(tmp_path), prompt="x")
    pidfile.unlink()

    with pytest.raises(SessionUnavailableError, match="limit"):
        await runner.start(workspace=str(tmp_path), prompt="y")

    assert not pidfile.exists()


def test_the_manifest_asks_for_the_limit_event() -> None:
    manifest = yaml.safe_load(MANIFEST.read_text("utf-8"))
    assert "ai.provider_limited" in manifest["events"]["listens"]
