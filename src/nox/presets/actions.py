"""Running one registered action - the only place in Nox that starts a program the user chose.

Three properties make this safe enough to exist at all, and all three are enforced here rather
than asked of the caller:

* No shell. The command is a list and reaches the operating system as a list, so there is no
  quoting to get wrong and no separator that could append a second command.
* No caller-supplied command. `run_action` takes a `PresetActionConfig` that came from the
  configuration file; nothing in the signature accepts a path or an argument from a model, from
  IPC, or from a spoken sentence.
* A deadline for what is waited for. A script that hangs is killed, and the caller is told that
  it was killed rather than being left waiting. A program that is only opened (see
  `waits_for_end`) is watched for a moment, so that a failed start is reported, and then left
  running: the routine that opens a game must not close it again.
"""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from nox.core.config.presets import PresetActionConfig
from nox.core.logging import get_logger
from nox.util.proc import end_process, kill_with_children

log = get_logger(__name__)

__all__ = ["ActionResult", "run_action", "waits_for_end"]

#: Keep the program's console window from flashing over whatever the user is doing. Only exists
#: on Windows; elsewhere (the test suite on a Linux runner) there is no flag to pass.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0

#: How much of the program's error output is worth showing. Enough to recognise the problem,
#: short enough to say out loud.
_ERROR_EXCERPT_CHARS = 400

#: Variables that belong to Nox itself are not passed on. Nothing secret is kept in the
#: environment - secrets live in the Windows Credential Manager - but an action is a foreign
#: program, and it has no business reading Nox's own settings.
_PRIVATE_PREFIX = "NOX_"

#: How long an opened program is watched for a start that fails right away.
_OPEN_SETTLE_S = 3.0
_OPEN_POLL_S = 0.05

#: Programs whose work is done when they end: script files and the interpreters that run one.
_SCRIPT_SUFFIXES = frozenset({".bat", ".cmd", ".ps1", ".py", ".sh", ".vbs", ".js"})
_INTERPRETERS = re.compile(
    r"^(cmd|powershell|pwsh|wscript|cscript|bash|sh|node|py|(python|pypy)[\d.]*)(\.exe)?$"
)

#: Opened programs still running, so that each is collected once it ends.
_OPENED: list[subprocess.Popen[bytes]] = []


@dataclass(frozen=True, slots=True)
class ActionResult:
    """What happened when the program ran."""

    ok: bool
    exit_code: int | None
    #: One sentence for the user when something went wrong, empty when it did not.
    error: str
    duration_ms: float
    timed_out: bool = False
    #: Opened and left running; there is no exit code yet.
    still_running: bool = False

    def as_dict(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "exit_code": self.exit_code,
            "error": self.error,
            "duration_ms": round(self.duration_ms, 1),
            "timed_out": self.timed_out,
            "still_running": self.still_running,
        }


def _child_environment() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if not key.startswith(_PRIVATE_PREFIX)}


def _working_directory(action: PresetActionConfig) -> str | None:
    if not action.working_dir:
        return None
    directory = Path(action.working_dir)
    return str(directory) if directory.is_dir() else None


def waits_for_end(action: PresetActionConfig) -> bool:
    """Whether this action is run to its end (a script) rather than opened (a program)."""
    if action.wait is not None:
        return action.wait
    program = Path(action.command[0])
    return (
        program.suffix.lower() in _SCRIPT_SUFFIXES
        or _INTERPRETERS.match(program.name.lower()) is not None
    )


def _not_started(action: PresetActionConfig, exc: OSError, duration_ms: float) -> ActionResult:
    if isinstance(exc, FileNotFoundError):
        log.warning("presets.action_missing", action=action.id, program=action.command[0])
        error = f"the program for {action.name!r} was not found: {action.command[0]}"
    else:
        log.warning("presets.action_start_failed", action=action.id, error=str(exc))
        error = f"{action.name!r} could not be started: {exc.strerror or exc}"
    return ActionResult(ok=False, exit_code=None, error=error, duration_ms=duration_ms)


async def _open(action: PresetActionConfig) -> ActionResult:
    """Start a program and leave it running, unless it fails or the call is cancelled while it
    is still being watched."""
    started = time.perf_counter()

    def elapsed_ms() -> float:
        return (time.perf_counter() - started) * 1000.0

    _OPENED[:] = [process for process in _OPENED if process.poll() is None]
    try:
        # `Popen`, not asyncio: an asyncio handle kills its program when it is collected. No
        # pipes: a program that stays must not depend on one Nox holds.
        process = subprocess.Popen(  # noqa: S603, ASYNC220 - a list, no shell, returns at once
            action.command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd=_working_directory(action),
            env=_child_environment(),
            creationflags=_NO_WINDOW,
        )
    except OSError as exc:
        return _not_started(action, exc, elapsed_ms())
    _OPENED.append(process)

    watch_until = time.monotonic() + min(action.timeout_s, _OPEN_SETTLE_S)
    try:
        # Polled: a Popen cannot be awaited, and a thread waiting for it would ignore a stop.
        while process.poll() is None and time.monotonic() < watch_until:  # noqa: ASYNC110
            await asyncio.sleep(_OPEN_POLL_S)
    except asyncio.CancelledError:
        if process.poll() is None:
            kill_with_children(process)
        raise

    code = process.poll()
    if code in (None, 0):
        log.info("presets.action_opened", action=action.id, running=code is None)
        return ActionResult(
            ok=True,
            exit_code=code,
            error="",
            duration_ms=elapsed_ms(),
            still_running=code is None,
        )
    log.warning("presets.action_failed", action=action.id, exit_code=code)
    return ActionResult(
        ok=False,
        exit_code=code,
        error=f"{action.name!r} ended with code {code}",
        duration_ms=elapsed_ms(),
    )


async def run_action(action: PresetActionConfig) -> ActionResult:
    """Start one registered action: open it, or wait for it up to its own timeout.

    A script still running at the timeout, or when this call is cancelled, is ended together
    with everything it started. What it leaves behind after it has ended itself (an application
    it opened) stays. An opened program is only ended when the call is cancelled while it is
    still being watched."""
    if not waits_for_end(action):
        return await _open(action)
    started = time.perf_counter()

    def elapsed_ms() -> float:
        return (time.perf_counter() - started) * 1000.0

    try:
        process = await asyncio.create_subprocess_exec(
            *action.command,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            cwd=_working_directory(action),
            env=_child_environment(),
            creationflags=_NO_WINDOW,
        )
    except OSError as exc:
        return _not_started(action, exc, elapsed_ms())

    try:
        _, stderr = await asyncio.wait_for(process.communicate(), timeout=action.timeout_s)
    except TimeoutError:
        await end_process(process)
        log.warning("presets.action_timeout", action=action.id, timeout_s=action.timeout_s)
        return ActionResult(
            ok=False,
            exit_code=None,
            error=f"{action.name!r} did not finish within {action.timeout_s:g} s and was stopped",
            duration_ms=elapsed_ms(),
            timed_out=True,
        )
    finally:
        await end_process(process)  # cancelled: the kill switch, a stop, the tool's time limit

    if process.returncode == 0:
        log.info("presets.action_ran", action=action.id, duration_ms=round(elapsed_ms(), 1))
        return ActionResult(ok=True, exit_code=0, error="", duration_ms=elapsed_ms())

    detail = stderr.decode("utf-8", errors="replace").strip()[:_ERROR_EXCERPT_CHARS]
    log.warning("presets.action_failed", action=action.id, exit_code=process.returncode)
    return ActionResult(
        ok=False,
        exit_code=process.returncode,
        error=(
            f"{action.name!r} ended with code {process.returncode}"
            + (f": {detail}" if detail else "")
        ),
        duration_ms=elapsed_ms(),
    )
