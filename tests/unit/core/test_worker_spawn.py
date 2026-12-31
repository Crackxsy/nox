"""What a worker process is started with, and how many there are."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from nox.core.boot import workers as boot_workers
from nox.core.boot.workers import WorkerSupervisor


class FakeProcess:
    def __init__(self, pid: int, env: dict[str, str]) -> None:
        self.pid = pid
        self.env = env
        self.code: int | None = None

    def poll(self) -> int | None:
        return self.code

    def terminate(self) -> None:
        self.code = 1

    def kill(self) -> None:
        self.code = 1

    def wait(self, timeout: float | None = None) -> int:
        return self.code or 0


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[FakeProcess]:
    processes: list[FakeProcess] = []

    def popen(*_args: Any, **kwargs: Any) -> FakeProcess:
        processes.append(FakeProcess(1000 + len(processes), dict(kwargs["env"])))
        return processes[-1]

    monkeypatch.setattr(boot_workers.subprocess, "Popen", popen)
    return processes


def _workers(tmp_path: Path) -> WorkerSupervisor:
    workers = WorkerSupervisor(
        job=cast("Any", SimpleNamespace(assign=lambda _pid: True)),
        command=["worker"],
        cwd=tmp_path,
        hub_url=lambda: "ws://127.0.0.1:1/ws",
        data_dir=tmp_path,
    )
    tokens = SimpleNamespace(worker_env=lambda name: {"NOX_WORKER_TOKEN": f"token-{name}"})
    workers.use_tokens(cast("Any", tokens))
    return workers


# -- the environment ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    ["MY_API_KEY", "ANTHROPIC_API_KEY", "NOX_SUPERVISOR_TOKEN", "HTTPS_PROXY", "GITHUB_TOKEN"],
)
def test_a_worker_does_not_get_the_cores_other_variables(
    tmp_path: Path, started: list[FakeProcess], monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setenv(name, "made-up-value")

    assert _workers(tmp_path).spawn("voice")

    assert name not in started[0].env
    assert "made-up-value" not in started[0].env.values()


def test_a_worker_keeps_what_it_needs_to_run(
    tmp_path: Path, started: list[FakeProcess], monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("NOX_HOME", "NOX_CONFIG_DEFAULTS", "PULSE_SERVER", "CUDA_VISIBLE_DEVICES"):
        monkeypatch.setenv(name, "kept")
    monkeypatch.setenv("PATH", "made-up-path")

    assert _workers(tmp_path).spawn("voice")

    env = {key.upper(): value for key, value in started[0].env.items()}
    for name in ("NOX_HOME", "NOX_CONFIG_DEFAULTS", "PULSE_SERVER", "CUDA_VISIBLE_DEVICES"):
        assert env[name] == "kept"
    assert env["PATH"] == "made-up-path"
    assert env["NOX_WORKER_TOKEN"] == "token-worker:voice"
    assert env["NOX_HUB_URL"] == "ws://127.0.0.1:1/ws"
    assert env["NOX_DATA_DIR"] == str(tmp_path)


# -- one process per service ----------------------------------------------------------------------


def test_a_second_spawn_leaves_exactly_one_process(
    tmp_path: Path, started: list[FakeProcess]
) -> None:
    workers = _workers(tmp_path)
    assert workers.spawn("voice")
    first = workers.get("voice")

    assert workers.spawn("voice"), "there is a worker, so this is no failure"

    assert len(started) == 1
    assert workers.get("voice") is first


def test_a_worker_that_connected_on_its_own_is_not_doubled(
    tmp_path: Path, started: list[FakeProcess]
) -> None:
    workers = _workers(tmp_path)
    workers.attach("voice", "client-1")

    assert workers.spawn("voice")

    assert started == []
    worker = workers.get("voice")
    assert worker is not None and worker.client_id == "client-1"


@pytest.mark.parametrize("how", ["ended", "disconnected"])
def test_a_worker_that_is_gone_is_replaced(
    tmp_path: Path, started: list[FakeProcess], how: str
) -> None:
    workers = _workers(tmp_path)
    if how == "ended":
        workers.spawn("voice")
        started[0].code = 3
    else:
        workers.attach("voice", "client-1")
        workers.detach("client-1")

    before = len(started)
    assert workers.spawn("voice")

    assert len(started) == before + 1


async def test_a_worker_started_while_all_are_ending_is_not_forgotten(
    tmp_path: Path, started: list[FakeProcess], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stop that is still waiting must not drop a process it never asked to end."""
    monkeypatch.setattr(boot_workers, "descendants_of", lambda _pid: [])
    workers = _workers(tmp_path)
    workers.spawn("voice")
    old = started[0]
    release = asyncio.Event()
    loop = asyncio.get_running_loop()

    def slow_wait(timeout: float | None = None) -> int:
        asyncio.run_coroutine_threadsafe(release.wait(), loop).result(5)
        return 1

    old.wait = slow_wait  # type: ignore[method-assign]
    stop = asyncio.create_task(workers.terminate_all())
    await asyncio.sleep(0.05)
    assert workers.spawn("voice")  # the old one was asked to end and has
    release.set()
    await asyncio.wait_for(stop, 5)

    new = workers.get("voice")
    assert new is not None and new.process is started[1]
    assert started[1].poll() is None
