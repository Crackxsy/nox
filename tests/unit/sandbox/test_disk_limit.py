"""A run whose work folder grows past `Limits.disk_bytes` is ended.

The watcher is tested on its own and through both backends; the Linux one runs its command without
bwrap here, the Windows one is the real low-integrity backend.
"""

from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from nox.sandbox import linux as linux_mod
from nox.sandbox import process as process_mod
from nox.sandbox.model import EgressDecl, Limits, Result
from nox.sandbox.process import DiskWatch, measure_folder

LIMIT = 2_000_000
#: Writes until it is killed; flushes so the size is really on disk.
WRITE_LOOP = (
    "import time\n"
    "with open('big.bin', 'wb') as out:\n"
    "    for _ in range(3000):\n"
    "        out.write(b'x' * 65536); out.flush(); time.sleep(0.01)\n"
)


def test_the_folder_is_measured_with_open_files_and_without_following_links(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "large").write_bytes(b"x" * 1000)
    work = tmp_path / "work"
    (work / "deep").mkdir(parents=True)
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(outside), str(work / "link"))
    else:
        os.symlink(outside, work / "link", target_is_directory=True)

    with (work / "deep" / "open").open("wb") as handle:
        handle.write(b"y" * 300)
        handle.flush()
        assert measure_folder(work).bytes == 300


def test_only_growth_counts_and_it_ends_the_run(tmp_path: Path) -> None:
    (tmp_path / "there-before").write_bytes(b"x" * 5000)
    killed = threading.Event()
    watch = DiskWatch(tmp_path, measure_folder(tmp_path), 1000, killed.set)
    try:
        assert not killed.wait(0.7), "what was there before is not the run's"
        (tmp_path / "new").write_bytes(b"x" * 1001)
        assert killed.wait(5)
        assert watch.exceeded
    finally:
        watch.close()


def test_what_was_written_after_the_last_look_still_counts(tmp_path: Path) -> None:
    watch = DiskWatch(tmp_path, measure_folder(tmp_path), 10, lambda: None)
    (tmp_path / "new").write_bytes(b"x" * 11)

    assert watch.finish()


def _linux_backend(monkeypatch: pytest.MonkeyPatch, work: Path, script: str) -> Any:
    monkeypatch.setattr(linux_mod, "bwrap_path", lambda: "bwrap")
    backend = linux_mod.LinuxSandbox(probe=False)

    def prepare(*_args: Any, **_kwargs: Any) -> Any:
        return linux_mod._Launch(  # noqa: SLF001
            cmd=[sys.executable, "-c", script],
            env=dict(os.environ),
            work=str(work),
            created=False,
            cgroup=None,
        )

    def in_work(launch: Any, *, stdin: int) -> Any:
        return asyncio.create_subprocess_exec(
            *launch.cmd, cwd=launch.work, stdin=stdin, stdout=-1, stderr=-1
        )

    monkeypatch.setattr(backend, "_prepare", prepare)
    monkeypatch.setattr(backend, "_spawn", in_work)
    return backend


async def test_the_linux_backend_ends_a_write_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = _linux_backend(monkeypatch, tmp_path, WRITE_LOOP)
    started = time.monotonic()

    result = await backend.run(
        ["x"], cwd=None, egress=EgressDecl(), limits=Limits(timeout_s=60, disk_bytes=LIMIT)
    )

    assert result.disk_exceeded and not result.ok and not result.timed_out
    assert time.monotonic() - started < 25


async def test_the_linux_backend_ends_a_write_loop_of_a_long_running_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = _linux_backend(monkeypatch, tmp_path, WRITE_LOOP)
    io = await backend.start(["x"], cwd=None, egress=EgressDecl(), limits=Limits(disk_bytes=LIMIT))
    try:
        assert await asyncio.wait_for(io.wait(), 25) != 0
    finally:
        io.kill()
        await io.cleanup()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows sandbox")
@pytest.mark.parametrize("how", ["run", "start"])
async def test_the_windows_backend_ends_a_write_loop(how: str) -> None:
    from nox.sandbox import Sandbox
    from nox.sandbox.netguard import NetGuard
    from nox.sandbox.windows import WindowsSandbox

    box = Sandbox(WindowsSandbox(prefer_appcontainer=False), guard=NetGuard(), accept_weak=True)
    line = "x" * 1000
    loop = [r"C:\Windows\System32\cmd.exe", "/c", f"for /L %i in (1,0,2) do @echo {line}>>big.txt"]
    limits = Limits(timeout_s=40, disk_bytes=200_000)
    started = time.monotonic()

    if how == "run":
        result: Result = await box.run(loop, limits=limits)
        assert result.disk_exceeded and not result.ok and not result.timed_out
    else:
        process = await box.start(loop, limits=limits)
        try:
            await asyncio.wait_for(process.wait(), 30)
        finally:
            await process.stop(grace_s=0.0)

    assert time.monotonic() - started < 30


async def test_a_run_within_the_limit_is_not_touched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = _linux_backend(monkeypatch, tmp_path, "open('small', 'w').write('x' * 100)")

    result = await backend.run(
        ["x"], cwd=None, egress=EgressDecl(), limits=Limits(timeout_s=60, disk_bytes=LIMIT)
    )

    assert result.ok and not result.disk_exceeded


def _killed(folder: Path, write: Callable[[], None], within: float = 5.0) -> bool:
    """Whether a watch that starts now ends the run for what `write` then does."""
    killed = threading.Event()
    watch = DiskWatch(folder, measure_folder(folder), 1_000_000, killed.set)
    try:
        write()
        return killed.wait(within)
    finally:
        watch.close()


def test_the_pause_between_two_looks_stays_short() -> None:
    assert process_mod._pause(100.0) == 2.0  # noqa: SLF001
    assert process_mod._pause(0.0) == 0.25  # noqa: SLF001


def test_too_many_new_entries_count_as_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(process_mod, "_DISK_MAX_NEW_ENTRIES", 5)
    for index in range(20):
        (tmp_path / f"old{index}").touch()

    assert not _killed(tmp_path, lambda: None, within=0.7), "what was there before is not new"
    assert _killed(tmp_path, lambda: [(tmp_path / f"new{i}").touch() for i in range(6)])


def test_a_look_that_takes_too_long_counts_as_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "one").touch()
    monkeypatch.setattr(process_mod, "_DISK_SCAN_S", -1.0)
    monkeypatch.setattr(process_mod, "_SCAN_ALLOWANCE", 0.0)

    assert _killed(tmp_path, lambda: None)


def test_an_entry_that_cannot_be_read_counts_as_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = os.lstat

    def lstat(path: Any, *args: Any, **kwargs: Any) -> Any:
        if str(path).endswith("locked"):
            raise PermissionError(13, "made up", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(process_mod.os, "lstat", lstat)

    assert _killed(tmp_path, (tmp_path / "locked").touch)
    assert not _killed(tmp_path, lambda: None, within=0.7), "unreadable before the run already"


def test_a_look_is_given_up_when_the_watch_is_told_to_stop(tmp_path: Path) -> None:
    (tmp_path / "one").touch()
    stop = threading.Event()
    stop.set()

    size = measure_folder(tmp_path, stop=stop)

    assert not size.complete and size.entries == 0


@pytest.mark.parametrize("disk_full", [False, True], ids=["quiet", "after-writing"])
async def test_a_linux_run_over_its_time_still_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, disk_full: bool
) -> None:
    monkeypatch.setattr(process_mod, "_DISK_INTERVAL_S", 30.0)  # the time limit comes first
    write = f"open('big', 'wb').write(b'x' * {LIMIT + 1}); " if disk_full else ""
    backend = _linux_backend(monkeypatch, tmp_path, f"import time; {write}time.sleep(30)")

    result = await backend.run(
        ["x"], cwd=None, egress=EgressDecl(), limits=Limits(timeout_s=1.5, disk_bytes=LIMIT)
    )

    assert result.timed_out and result.disk_exceeded is disk_full


@pytest.mark.skipif(sys.platform != "win32", reason="Windows sandbox")
@pytest.mark.parametrize("how", ["run", "start"])
async def test_the_windows_backend_never_waits_for_the_watch_on_the_event_loop(
    how: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nox.sandbox import Sandbox
    from nox.sandbox.netguard import NetGuard
    from nox.sandbox.windows import WindowsSandbox

    loop_thread = threading.current_thread()
    closed_on: list[bool] = []
    close = DiskWatch.close

    def recording(watch: DiskWatch) -> None:
        closed_on.append(threading.current_thread() is loop_thread)
        close(watch)

    monkeypatch.setattr(DiskWatch, "close", recording)
    box = Sandbox(WindowsSandbox(prefer_appcontainer=False), guard=NetGuard(), accept_weak=True)
    command = [r"C:\Windows\System32\cmd.exe", "/c", "echo ok"]

    if how == "run":
        await box.run(command, limits=Limits(timeout_s=30))
    else:
        process = await box.start(command, limits=Limits(timeout_s=30))
        await asyncio.wait_for(process.wait(), 20)
        await process.stop(grace_s=0.0)

    assert closed_on and not any(closed_on)
