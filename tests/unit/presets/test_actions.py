"""Starting a registered program: the promises the starter has to keep.

This is the one place in Nox that runs something the user chose, so the tests are about the
guarantees rather than the happy path: a program that hangs is killed instead of hanging the
assistant with it, a program that is not there is reported by name, and a started program never
inherits Nox's own environment variables.

The test programs are this interpreter with a `-c` snippet, which is the only executable every
machine running the suite is guaranteed to have.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
from pathlib import Path
from typing import Any

import psutil
import pytest

from nox.core.config.presets import PresetActionConfig
from nox.presets.actions import _child_environment, run_action, waits_for_end


def action(script: str, **overrides: Any) -> PresetActionConfig:
    payload: dict[str, Any] = {
        "id": "probe",
        "name": "Probe",
        "command": [sys.executable, "-c", script],
        **overrides,
    }
    return PresetActionConfig.model_validate(payload)


@pytest.mark.asyncio
async def test_a_program_that_succeeds_reports_success() -> None:
    result = await run_action(action("pass"))

    assert result.ok
    assert result.exit_code == 0
    assert result.error == ""
    assert not result.timed_out


@pytest.mark.asyncio
async def test_a_non_zero_exit_is_a_failure_with_its_code() -> None:
    result = await run_action(action("import sys; sys.exit(3)"))

    assert not result.ok
    assert result.exit_code == 3
    assert "code 3" in result.error


@pytest.mark.asyncio
async def test_error_output_is_included_so_the_reason_is_visible() -> None:
    script = "import sys; sys.stderr.write('no such window'); sys.exit(1)"

    result = await run_action(action(script))

    assert not result.ok
    assert "no such window" in result.error


@pytest.mark.asyncio
async def test_a_hanging_program_is_stopped_at_its_deadline() -> None:
    """Without this, one bad entry would hold up every later step of the preset."""
    result = await run_action(action("import time; time.sleep(30)", timeout_s=0.5))

    assert not result.ok
    assert result.timed_out
    assert "0.5 s" in result.error
    assert result.duration_ms < 5_000


#: An absolute path that exists nowhere, in the form of the system the tests run on.
_NOWHERE = "C:/nowhere/at/all.exe" if sys.platform == "win32" else "/nowhere/at/all"


@pytest.mark.asyncio
async def test_a_missing_program_is_named_rather_than_crashing() -> None:
    missing = PresetActionConfig.model_validate(
        {"id": "ghost", "name": "Ghost", "command": [_NOWHERE]}
    )

    result = await run_action(missing)

    assert not result.ok
    assert result.exit_code is None
    assert _NOWHERE in result.error


@pytest.mark.asyncio
async def test_a_missing_working_directory_does_not_prevent_the_start() -> None:
    """A stale directory is a reason to start in the default one, not to refuse the action."""
    result = await run_action(action("pass", working_dir="C:/nowhere/at/all"))

    assert result.ok


def test_nox_own_variables_are_not_passed_to_the_program(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOX_INTERNAL_PROBE", "private")
    monkeypatch.setenv("PATH_PROBE", "ordinary")

    environment = _child_environment()

    assert "NOX_INTERNAL_PROBE" not in environment
    assert environment["PATH_PROBE"] == "ordinary"
    # The rest of the environment still reaches the program: a tool that needs PATH keeps working.
    ordinary = {name for name in os.environ if not name.upper().startswith("NOX_")}
    assert set(environment) >= ordinary


# ---- opening a program versus waiting for a script -------------------------------------------


def _sleeper(pid_file: Path, **overrides: Any) -> PresetActionConfig:
    script = (
        "import os, pathlib, time; "
        f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid())); time.sleep(30)"
    )
    return action(script, **overrides)


def _written_pid(pid_file: Path) -> int | None:
    if pid_file.is_file() and (text := pid_file.read_text()):
        return int(text)
    return None


async def _pid_from(pid_file: Path) -> int:
    for _ in range(200):
        if (pid := _written_pid(pid_file)) is not None:
            return pid
        await asyncio.sleep(0.05)
    raise AssertionError("the program never started")


def _alive(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


@pytest.mark.asyncio
async def test_an_opened_program_keeps_running_past_its_limit(tmp_path: Path) -> None:
    """A routine that opens a program must not end it again (BEF-werkzeuge-W062)."""
    pid_file = tmp_path / "pid"

    result = await run_action(_sleeper(pid_file, timeout_s=1.5, wait=False))
    pid = await _pid_from(pid_file)
    try:
        assert result.ok
        assert result.still_running
        assert not result.timed_out
        assert result.duration_ms < 5_000
        await asyncio.sleep(2.0)
        assert _alive(pid)
    finally:
        with contextlib.suppress(psutil.NoSuchProcess):
            psutil.Process(pid).kill()


@pytest.mark.asyncio
async def test_an_opened_program_that_fails_at_once_is_reported() -> None:
    result = await run_action(action("import sys; sys.exit(4)", wait=False))

    assert not result.ok
    assert result.exit_code == 4
    assert "code 4" in result.error


@pytest.mark.asyncio
async def test_a_stop_while_a_program_is_opening_ends_it(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"
    run = asyncio.create_task(run_action(_sleeper(pid_file, wait=False)))
    pid = await _pid_from(pid_file)

    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run

    for _ in range(100):
        if not _alive(pid):
            break
        await asyncio.sleep(0.05)
    assert not _alive(pid)


_ROOT = "C:/Tools" if sys.platform == "win32" else "/opt/tools"


@pytest.mark.parametrize(
    ("command", "waits"),
    [
        ([f"{_ROOT}/Game.exe"], False),
        ([f"{_ROOT}/music-player"], False),
        ([f"{_ROOT}/dpi.cmd"], True),
        ([f"{_ROOT}/setup.ps1"], True),
        ([f"{_ROOT}/powershell.exe", "-File", "x.ps1"], True),
        ([f"{_ROOT}/python3.12", "job.py"], True),
    ],
)
def test_only_scripts_are_waited_for_unless_the_entry_says_otherwise(
    command: list[str], waits: bool
) -> None:
    entry = {"id": "x", "name": "X", "command": command}

    assert waits_for_end(PresetActionConfig.model_validate(entry)) is waits
    assert waits_for_end(PresetActionConfig.model_validate({**entry, "wait": not waits})) is (
        not waits
    )
