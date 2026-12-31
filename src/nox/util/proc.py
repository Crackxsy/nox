"""Subprocess details that must be identical everywhere: the Windows creation flags that keep a
console window from flashing up, locating an external binary on PATH, and ending a program
together with everything it started.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import subprocess
import sys
from collections.abc import Iterable
from typing import Protocol

import psutil


class Killable(Protocol):
    """A handle on a started program: `subprocess.Popen` and asyncio's `Process` both are."""

    @property
    def pid(self) -> int: ...
    def kill(self) -> None: ...


def descendants_of(pid: int) -> list[psutil.Process]:
    """Everything below `pid`, a program this process started. Empty when it is gone or is not a
    child of this process: a pid is reused once its program has ended."""
    try:
        parent = psutil.Process(pid)
        if parent.ppid() != os.getpid():
            return []
        return parent.children(recursive=True)
    except (psutil.Error, ValueError):
        return []


def kill_processes(processes: Iterable[psutil.Process]) -> None:
    for process in processes:
        with contextlib.suppress(psutil.Error):
            process.kill()


def kill_with_children(process: Killable) -> None:
    """Kill `process` and everything it started, now. Nothing is awaited, so no further
    cancellation can come in between."""
    children = descendants_of(process.pid)
    with contextlib.suppress(ProcessLookupError):
        process.kill()
    kill_processes(children)


async def end_process(process: asyncio.subprocess.Process, *, timeout_s: float = 2.0) -> None:
    """`kill_with_children`, then wait (at most `timeout_s`) until the program is gone. Does
    nothing when it has already ended, so it belongs in a `finally`."""
    if process.returncode is not None:
        return
    kill_with_children(process)
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(process.wait(), timeout_s)


def creation_flags() -> int:
    """Flags for `subprocess`/`asyncio.create_subprocess_exec` so no console window appears.

    Windows opens a console for every child of a GUI-less process; `CREATE_NO_WINDOW` suppresses
    it. On other platforms there is nothing to suppress, hence 0.
    """
    if sys.platform != "win32":
        return 0
    return subprocess.CREATE_NO_WINDOW


def find_binary(name: str) -> str | None:
    """Full path of an external tool on PATH, or None when it is not installed.

    Deliberately probed at call time rather than cached: a driver or tool installed while Nox is
    running becomes usable without a restart, and one uninstalled stops being reported as present.
    """
    return shutil.which(name)
