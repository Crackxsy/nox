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
from pathlib import Path
from typing import Any

import pytest

from nox.sandbox import linux as linux_mod
from nox.sandbox.model import EgressDecl, Limits, Result
from nox.sandbox.process import DiskWatch, folder_bytes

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
        assert folder_bytes(work) == 300


def test_only_growth_counts_and_it_ends_the_run(tmp_path: Path) -> None:
    (tmp_path / "there-before").write_bytes(b"x" * 5000)
    killed = threading.Event()
    watch = DiskWatch(tmp_path, folder_bytes(tmp_path), 1000, killed.set)
    try:
        assert not killed.wait(0.7), "what was there before is not the run's"
        (tmp_path / "new").write_bytes(b"x" * 1001)
        assert killed.wait(5)
        assert watch.exceeded
    finally:
        watch.close()


def test_what_was_written_after_the_last_look_still_counts(tmp_path: Path) -> None:
    watch = DiskWatch(tmp_path, 0, 10, lambda: None)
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
