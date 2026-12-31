"""A kill ends a running skill build at once, within the time a stop hook has."""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import Any

import pytest

from nox.ai.billing import CostKind
from nox.skills import builder as builder_module
from nox.skills.builder import BuildOutcome, BuildRequest, ClaudeCodeSkillBuilder
from nox.skills.testing import SandboxTestRunner
from tests._fake_skill_builder import FakeSkillBuilder

from .test_service import service
from .test_testing import MODULE, FakeProcess, FakeSandbox


class HangingBuilder(FakeSkillBuilder):
    """A build that never ends by itself; `cancel_hangs` makes its process refuse to die."""

    def __init__(self, *, cancel_hangs: bool = False) -> None:
        super().__init__()
        self.cancel_hangs = cancel_hangs
        self.order: list[str] = []
        self.building_now = asyncio.Event()

    async def build(self, request: BuildRequest) -> BuildOutcome:
        self.building_now.set()
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            self.order.append("task cancelled")
            raise
        return BuildOutcome(True)

    async def cancel(self) -> None:
        self.order.append("process ended")
        if self.cancel_hangs:
            await asyncio.sleep(3600)


async def test_halt_cancels_the_task_and_reports_within_the_budget(tmp_path: Path) -> None:
    builder = HangingBuilder(cancel_hangs=True)
    svc, *_ = service(tmp_path, builder)
    await svc.learn("Wuerfeln", capability="dice", by="companion")
    await builder.building_now.wait()

    with pytest.raises(RuntimeError, match="did not stop"):
        await asyncio.wait_for(svc.halt(), 1.9)

    assert sorted(builder.order) == ["process ended", "task cancelled"]


async def test_no_further_process_is_started_after_a_halt(tmp_path: Path) -> None:
    class Swallows(HangingBuilder):
        builds = 0

        async def build(self, request: BuildRequest) -> BuildOutcome:
            self.builds += 1
            if self.builds == 1:
                self.building_now.set()
                with contextlib.suppress(asyncio.CancelledError):
                    await asyncio.sleep(3600)
            return BuildOutcome(True)

    ran: list[str] = []

    class Tests:
        sandboxed = True

        def unavailable(self) -> str | None:
            return None

        async def run(self, plugin_dir: Path, **_kwargs: Any) -> Any:
            ran.append("tests")
            raise AssertionError("no process may start after a halt")

    builder = Swallows()
    svc, *_ = service(tmp_path, builder, tests=Tests())
    await svc.learn("Wuerfeln", capability="dice", by="companion")
    await builder.building_now.wait()

    await asyncio.wait_for(svc.halt(), 1.5)

    assert builder.builds == 1 and ran == []
    record = svc.get("dice")
    assert record is not None and record.message == "stopped"


async def test_a_cancelled_build_takes_its_process_tree_with_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    killed: list[int] = []
    started = asyncio.Event()

    class Pipe:
        def write(self, _data: bytes) -> None:
            pass

        async def drain(self) -> None:
            pass

        def close(self) -> None:
            pass

        async def readline(self) -> bytes:
            started.set()
            await asyncio.sleep(3600)
            return b""

    class Process:
        pid = 4711
        returncode: int | None = None
        stdin = stdout = Pipe()
        stderr = None

        async def wait(self) -> int:
            return 0

    async def spawn(*_args: Any, **_kwargs: Any) -> Process:
        return Process()

    async def subscription(*_args: Any, **_kwargs: Any) -> tuple[CostKind, str]:
        return CostKind.SUBSCRIPTION, ""

    monkeypatch.setattr(builder_module, "login_refusal", subscription)
    monkeypatch.setattr(builder_module.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(builder_module, "kill_tree", killed.append)
    builder = ClaudeCodeSkillBuilder(
        command="python", allows_cloud=lambda: True, max_turns=1, timeout_s=60
    )
    monkeypatch.setattr(builder, "_executable", lambda: "claude")
    task = asyncio.create_task(builder.build(BuildRequest("dice", "w", tmp_path / "work")))
    await started.wait()

    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task

    assert killed == [4711]


async def test_a_cancelled_test_run_kills_its_process_before_any_grace(tmp_path: Path) -> None:
    calls: list[str] = []
    reading = asyncio.Event()

    class Process(FakeProcess):
        async def readline(self) -> bytes:
            reading.set()
            await asyncio.sleep(3600)
            return b""

        def kill(self) -> None:
            calls.append("kill")

        async def stop(self, grace_s: float = 2.0) -> int | None:
            calls.append("stop")
            return None

    class Sandbox(FakeSandbox):
        async def start(self, argv: list[str], **kwargs: Any) -> FakeProcess:
            return Process("", "", None)

    plugin = tmp_path / "skill"
    (plugin / "tests").mkdir(parents=True)
    runner = SandboxTestRunner(Sandbox(), MODULE)
    task = asyncio.create_task(runner.run(plugin, timeout_s=60, skill_id="dice"))
    await reading.wait()

    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task

    assert calls == ["kill", "stop"]


@pytest.mark.parametrize("action", ["deactivate", "forget"])
async def test_a_skill_is_withdrawn_even_when_its_plugin_cannot_be_stopped(
    tmp_path: Path, action: str
) -> None:
    svc, plugins, enabled, _told, audit = service(tmp_path, FakeSkillBuilder())
    await svc.learn("Wuerfeln", capability="dice", by="companion")
    await svc.wait()
    plugins.allow_egress("dice", ["api.example.com:443"])

    async def refuse(*_args: Any) -> None:
        raise RuntimeError("still running")

    plugins.disable = plugins.remove = refuse  # type: ignore[method-assign]

    with pytest.raises(RuntimeError, match="still running"):
        await getattr(svc, action)("dice", by="dashboard")

    assert enabled[-1] == ("dice", False) and "dice" not in plugins.egress
    assert audit.rows[-1]["result"] == "failed"


async def test_a_skill_is_switched_off_although_an_approval_cannot_be_withdrawn(
    tmp_path: Path,
) -> None:
    svc, plugins, enabled, *_ = service(tmp_path, FakeSkillBuilder())
    await svc.learn("Wuerfeln", capability="dice", by="companion")
    await svc.wait()

    def refuse(_skill_id: str) -> None:
        raise OSError("not writable")

    plugins.revoke_egress = refuse  # type: ignore[method-assign]

    with pytest.raises(OSError, match="not writable"):
        await svc.deactivate("dice", by="dashboard")

    assert enabled[-1] == ("dice", False)
    assert ("disable", "dice") in plugins.calls
