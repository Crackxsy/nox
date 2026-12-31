"""A voice worker whose process ended is started again: after a wait, a few times, never while
Nox is stopped, and the person is told."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from nox import app
from nox.core.boot import workers as boot_workers
from nox.core.boot.workers import (
    RESTART_DELAYS_S,
    RESTART_WINDOW_S,
    WorkerRestarter,
    WorkerSupervisor,
)
from nox.core.config import NoxConfig


class FakeProcess:
    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.code: int | None = None

    def poll(self) -> int | None:
        return self.code

    def terminate(self) -> None:
        self.code = 1

    def kill(self) -> None:
        self.code = 1

    def wait(self, timeout: float | None = None) -> int:
        return self.code or 0


class Spawned:
    """Stands in for `subprocess.Popen`."""

    def __init__(self) -> None:
        self.processes: list[FakeProcess] = []
        self.broken = False

    def __call__(self, *_args: Any, **_kwargs: Any) -> FakeProcess:
        if self.broken:
            raise OSError("no such program")
        self.processes.append(FakeProcess(1000 + len(self.processes)))
        return self.processes[-1]

    def crash(self, code: int = 3) -> None:
        self.processes[-1].code = code


@pytest.fixture
def spawned(monkeypatch: pytest.MonkeyPatch) -> Spawned:
    fake = Spawned()
    monkeypatch.setattr(boot_workers.subprocess, "Popen", fake)
    return fake


def _workers(tmp_path: Path) -> WorkerSupervisor:
    workers = WorkerSupervisor(
        job=cast("Any", SimpleNamespace(assign=lambda _pid: True)),
        command=["worker"],
        cwd=tmp_path,
        hub_url=lambda: "ws://127.0.0.1:1/ws",
        data_dir=tmp_path,
    )
    workers.use_tokens(cast("Any", SimpleNamespace(worker_env=lambda _id: {})))
    return workers


class Watch:
    def __init__(self, tmp_path: Path) -> None:
        self.now = 0.0
        self.stopped = False
        self.reports: list[str] = []
        self.workers = _workers(tmp_path)
        self.restarter = WorkerRestarter(
            self.workers,
            "voice",
            may_start=lambda: not self.stopped,
            report=self._report,
            clock=lambda: self.now,
        )
        self.workers.spawn("voice")

    async def _report(self, what: str) -> None:
        self.reports.append(what)

    async def after(self, seconds: float) -> None:
        self.now += seconds
        await self.restarter.check()


async def _crash_and_restart(watch: Watch, spawned: Spawned, attempt: int) -> None:
    spawned.crash()
    await watch.after(0)
    await watch.after(RESTART_DELAYS_S[attempt])


async def test_an_ended_process_is_started_again_after_a_wait(
    tmp_path: Path, spawned: Spawned
) -> None:
    watch = Watch(tmp_path)
    spawned.crash()
    await watch.after(0)
    assert "voice" not in watch.workers and len(spawned.processes) == 1
    await watch.after(RESTART_DELAYS_S[0] / 2)
    assert len(spawned.processes) == 1
    await watch.after(RESTART_DELAYS_S[0])
    assert len(spawned.processes) == 2 and "voice" in watch.workers
    assert watch.reports == ["exited"]


async def test_after_the_limit_it_stays_down_and_says_so_once(
    tmp_path: Path, spawned: Spawned
) -> None:
    watch = Watch(tmp_path)
    for attempt in range(len(RESTART_DELAYS_S)):
        await _crash_and_restart(watch, spawned, attempt)
    spawned.crash()
    await watch.after(0)
    await watch.after(RESTART_WINDOW_S * 2)
    assert len(spawned.processes) == 1 + len(RESTART_DELAYS_S)
    assert watch.reports == ["exited", "gave_up"]


async def test_old_crashes_do_not_count(tmp_path: Path, spawned: Spawned) -> None:
    watch = Watch(tmp_path)
    for attempt in range(len(RESTART_DELAYS_S)):
        await _crash_and_restart(watch, spawned, attempt)
    watch.now += RESTART_WINDOW_S + 1
    await _crash_and_restart(watch, spawned, 0)
    assert len(spawned.processes) == 2 + len(RESTART_DELAYS_S)
    assert "gave_up" not in watch.reports


async def test_a_process_that_only_lost_its_connection_is_left_alone(
    tmp_path: Path, spawned: Spawned
) -> None:
    watch = Watch(tmp_path)
    watch.workers.attach("voice", "worker:voice")
    watch.workers.detach("worker:voice")
    await watch.after(RESTART_WINDOW_S)
    assert len(spawned.processes) == 1 and watch.reports == []


async def test_nothing_is_started_or_said_while_stopped(tmp_path: Path, spawned: Spawned) -> None:
    watch = Watch(tmp_path)
    watch.stopped = True
    spawned.crash()
    await watch.after(0)
    await watch.after(RESTART_WINDOW_S)
    assert len(spawned.processes) == 1 and watch.reports == []


async def test_a_stop_during_the_wait_holds_the_restart_back(
    tmp_path: Path, spawned: Spawned
) -> None:
    watch = Watch(tmp_path)
    spawned.crash()
    await watch.after(0)
    watch.stopped = True
    await watch.after(RESTART_WINDOW_S)
    assert len(spawned.processes) == 1
    watch.stopped = False
    await watch.after(0)
    assert len(spawned.processes) == 2


async def test_a_worker_started_elsewhere_meanwhile_is_not_doubled(
    tmp_path: Path, spawned: Spawned
) -> None:
    watch = Watch(tmp_path)
    spawned.crash()
    await watch.after(0)
    watch.workers.spawn("voice")  # a resume did it
    await watch.after(RESTART_WINDOW_S)
    assert len(spawned.processes) == 2


async def test_a_start_that_fails_counts_towards_the_limit(
    tmp_path: Path, spawned: Spawned
) -> None:
    watch = Watch(tmp_path)
    spawned.crash()
    spawned.broken = True
    await watch.after(0)
    for delay in RESTART_DELAYS_S:
        await watch.after(delay)
    await watch.after(RESTART_WINDOW_S)
    assert watch.reports == ["exited", "gave_up"]


async def test_the_watch_outlives_a_report_that_fails(tmp_path: Path, spawned: Spawned) -> None:
    async def broken(_what: str) -> None:
        raise RuntimeError("no toast")

    now = 0.0
    ticks = 0

    async def sleep(seconds: float) -> None:
        nonlocal now, ticks
        now += RESTART_DELAYS_S[0]
        ticks += 1
        if ticks > 3:
            raise asyncio.CancelledError
        await asyncio.sleep(0)

    workers = _workers(tmp_path)
    workers.spawn("voice")
    spawned.crash()
    restarter = WorkerRestarter(
        workers, "voice", may_start=lambda: True, report=broken, clock=lambda: now, sleep=sleep
    )
    with pytest.raises(asyncio.CancelledError):
        await restarter.run()
    assert len(spawned.processes) == 2


# -- the core -------------------------------------------------------------------------------------


class Proactive:
    def __init__(self) -> None:
        self.notices: list[tuple[str, str, str, bool]] = []
        self.service = self

    async def notify(self, kind: str, priority: str, text: str, *, speak: bool = True) -> None:
        self.notices.append((kind, priority, text, speak))


def _core(spawned: Spawned, tmp_path: Path, *, stopped: bool = False) -> app.NoxCore:
    core = app.NoxCore(NoxConfig(), voice=True, extensions=False)
    core.workers = _workers(tmp_path)
    switch = SimpleNamespace(is_engaged=lambda: stopped)
    core.security = cast("Any", SimpleNamespace(killswitch=switch))
    return core


async def test_resume_starts_a_worker_that_had_crashed(tmp_path: Path, spawned: Spawned) -> None:
    core = _core(spawned, tmp_path)
    core.workers.spawn("voice")
    spawned.crash()
    core.ensure_voice_worker()
    assert len(spawned.processes) == 2
    core.ensure_voice_worker()
    assert len(spawned.processes) == 2


async def test_no_start_when_a_stop_arrived_during_the_resume(
    tmp_path: Path, spawned: Spawned
) -> None:
    core = _core(spawned, tmp_path, stopped=True)
    core.ensure_voice_worker()
    assert spawned.processes == []


@pytest.mark.parametrize(("language", "word"), [("de", "Sprach"), ("en", "voice")])
@pytest.mark.parametrize("what", ["exited", "gave_up"])
async def test_the_person_is_told_about_the_voice(
    tmp_path: Path, spawned: Spawned, language: str, word: str, what: str
) -> None:
    core = _core(spawned, tmp_path)
    core.config.identity.ui_language = language
    proactive = Proactive()
    core.extensions = {"proactive": proactive}
    await core._report_voice_worker(what)
    ((kind, priority, text, speak),) = proactive.notices
    assert (kind, priority, speak) == ("urgent", "resources", False)
    assert word.lower() in text.lower()


async def test_the_core_restarts_its_voice_worker_and_shutdown_ends_the_watch(
    tmp_path: Path, spawned: Spawned, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(boot_workers, "WATCH_INTERVAL_S", 0.01)
    monkeypatch.setattr(boot_workers, "RESTART_DELAYS_S", (0.01, 0.01, 0.01))
    core = _core(spawned, tmp_path)
    core._start_voice_worker()
    assert len(spawned.processes) == 1
    spawned.crash()
    async with asyncio.timeout(10):
        while len(spawned.processes) < 2:  # noqa: ASYNC110 - the watch has no signal to wait for
            await asyncio.sleep(0.01)
    watching = list(core._tasks)
    for task in watching:
        task.cancel()
    await asyncio.gather(*watching, return_exceptions=True)
    assert all(task.done() for task in watching)


async def test_a_report_that_hangs_does_not_stop_the_watch(
    tmp_path: Path, spawned: Spawned, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(boot_workers, "WATCH_INTERVAL_S", 0.01)
    monkeypatch.setattr(boot_workers, "RESTART_DELAYS_S", (0.01, 0.01, 0.01))
    monkeypatch.setattr(boot_workers, "REPORT_TIMEOUT_S", 0.05, raising=False)

    async def hangs(_what: str) -> None:
        await asyncio.Event().wait()

    workers = _workers(tmp_path)
    workers.spawn("voice")
    spawned.crash()
    restarter = WorkerRestarter(workers, "voice", may_start=lambda: True, report=hangs)
    watch = asyncio.create_task(restarter.run())
    try:
        async with asyncio.timeout(5):
            while len(spawned.processes) < 2:  # noqa: ASYNC110 - the watch has no signal
                await asyncio.sleep(0.01)
    finally:
        watch.cancel()
        await asyncio.gather(watch, return_exceptions=True)


async def test_a_worker_that_ends_because_nox_stops_is_no_crash(
    tmp_path: Path, spawned: Spawned, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(boot_workers, "WATCH_INTERVAL_S", 0.01)
    monkeypatch.setattr(boot_workers, "RESTART_DELAYS_S", (0.01, 0.01, 0.01))
    core = _core(spawned, tmp_path)
    proactive = Proactive()
    core._start_voice_worker()

    class Leaving:
        async def publish(self, _event: Any) -> None:
            spawned.crash(0)  # the worker ends itself on `system.stopping`
            await asyncio.sleep(0.2)

    core.extensions = {"proactive": proactive}
    monkeypatch.setattr(app, "stop_extensions", _nothing)
    core.bus = cast("Any", Leaving())
    core.security = None  # only the switch was needed, and the watch already has it
    core._needs_stop = True
    await core.stop("test")
    assert len(spawned.processes) == 1
    assert proactive.notices == []


async def _nothing(*_args: Any) -> None:
    return None
