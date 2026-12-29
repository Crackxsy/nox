"""A kill ends a running skill build at once, within the time a stop hook has."""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import Any

import pytest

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

    class Process:
        pid = 4711
        returncode: int | None = None

        async def communicate(self, _data: bytes) -> tuple[bytes, bytes]:
            started.set()
            await asyncio.sleep(3600)
            return b"", b""

        async def wait(self) -> int:
            return 0

    async def spawn(*_args: Any, **_kwargs: Any) -> Process:
        return Process()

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
