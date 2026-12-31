"""A running skill build ends when the cloud stops being allowed: the process goes, no repair
round follows, and the reason is said. Fake CLI only."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psutil
import pytest

from nox.ai.cloudlog import CloudCall
from nox.core.events import E
from nox.skills.builder import BuildOutcome, BuildRequest, ClaudeCodeSkillBuilder
from nox.skills.install import SkillsRuntime
from nox.skills.service import SkillState
from tests._fake_skill_builder import FakeSkillBuilder
from tests.unit.fakes import FakeBus

from .test_service import service

FAKE_CLI = r"""
import json, os, sys, time
args = sys.argv[1:]
if "--version" in args:
    print("9.9.9 (fake)"); sys.exit(0)
if args[:2] == ["auth", "status"]:
    print(json.dumps({"loggedIn": True, "authMethod": "claude.ai"})); sys.exit(0)
sys.stdin.read()
open(os.environ["FAKE_PIDS"], "a").write(str(os.getpid()) + "\n")
print(json.dumps({"type": "system", "subtype": "init", "model": "fake-model", "session_id": "s",
                  "apiKeySource": "none"}), flush=True)
time.sleep(30)
"""


class Rig:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        script = tmp_path / "cli.py"
        script.write_text(FAKE_CLI, encoding="utf-8")
        self.pids = tmp_path / "pids"
        monkeypatch.setenv("FAKE_PIDS", str(self.pids))
        self.allowed = True
        self.calls: list[CloudCall] = []
        command = [sys.executable, str(script)]
        self.builder = ClaudeCodeSkillBuilder(
            command="claude",
            allows_cloud=lambda: self.allowed,
            max_turns=2,
            timeout_s=60,
            recorder=self.calls.append,
        )
        self.builder._argv = lambda: list(command)  # type: ignore[method-assign]
        self.builder._executable = lambda: command[0]  # type: ignore[method-assign]

    async def running(self) -> int:
        async with asyncio.timeout(20):
            while not (self.pids.exists() and self.pids.read_text().split()):  # noqa: ASYNC110
                await asyncio.sleep(0.05)
        return int(self.pids.read_text().split()[0])


async def gone(pid: int) -> None:
    async with asyncio.timeout(5):
        while psutil.pid_exists(pid):  # noqa: ASYNC110 - another process
            await asyncio.sleep(0.05)


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    return Rig(tmp_path, monkeypatch)


async def test_a_running_build_ends_when_the_cloud_is_no_longer_allowed(
    rig: Rig, tmp_path: Path
) -> None:
    task = asyncio.create_task(rig.builder.build(BuildRequest("dice", "w", tmp_path / "work")))
    pid = await rig.running()
    rig.allowed = False

    await rig.builder.withdraw()

    outcome = await asyncio.wait_for(task, 10)
    assert not outcome.ok and outcome.final and "privacy" in outcome.message
    await gone(pid)
    assert [call.outcome for call in rig.calls] == ["cancelled"]


async def test_a_privacy_change_that_keeps_the_cloud_leaves_the_build_alone(
    rig: Rig, tmp_path: Path
) -> None:
    task = asyncio.create_task(rig.builder.build(BuildRequest("dice", "w", tmp_path / "work")))
    pid = await rig.running()

    await rig.builder.withdraw()  # e.g. the microphone was switched off

    assert psutil.pid_exists(pid) and not task.done()
    await rig.builder.cancel()
    await asyncio.wait_for(task, 10)


async def test_no_repair_round_follows_even_when_the_cloud_comes_back(
    rig: Rig, tmp_path: Path
) -> None:
    svc, _, _, told, audit = service(tmp_path, rig.builder)  # type: ignore[arg-type]
    await svc.learn("Wuerfeln", capability="dice", by="companion")
    pid = await rig.running()
    rig.allowed = False
    await svc.withdraw_cloud()
    rig.allowed = True  # switched back before the service looks again

    await asyncio.wait_for(svc.wait(), 10)

    await gone(pid)
    assert rig.pids.read_text().split() == [str(pid)]
    record = svc.get("dice")
    assert record is not None and record.state is SkillState.FAILED and record.rounds == 1
    assert "privacy" in record.message
    assert told and "nicht mehr erlaubt" in told[0]
    assert any(row["result"] == "cloud_withdrawn" for row in audit.rows)


async def test_a_switch_between_rounds_ends_the_build_with_that_reason(tmp_path: Path) -> None:
    class Forbidden(FakeSkillBuilder):
        reason: str | None = None

        def unavailable(self) -> str | None:
            return self.reason

        async def build(self, request: BuildRequest) -> BuildOutcome:
            self.reason = "the current privacy mode does not allow it"
            return BuildOutcome(False, "no manifest was written")

    builder = Forbidden()
    svc, *_ = service(tmp_path, builder)
    await svc.learn("Wuerfeln", capability="dice", by="companion")
    await svc.wait()

    record = svc.get("dice")
    assert record is not None and record.rounds == 1
    assert record.message == "the current privacy mode does not allow it"


@pytest.mark.parametrize("event", [E.PRIVACY_MODE_CHANGED, E.PRIVACY_CAPTURE_CHANGED])
async def test_the_runtime_passes_privacy_changes_to_the_build(event: str) -> None:
    asked: list[str] = []

    async def withdraw_cloud() -> None:
        asked.append("withdraw")

    bus = FakeBus()
    core: Any = SimpleNamespace(
        bus=bus,
        security=SimpleNamespace(
            killswitch=SimpleNamespace(register_stop_hook=lambda *_args: lambda: None)
        ),
    )
    SkillsRuntime(SimpleNamespace(withdraw_cloud=withdraw_cloud)).watch(core)  # type: ignore[arg-type]

    await bus.fire(event)

    assert asked == ["withdraw"]
