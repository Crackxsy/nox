"""`scripts/setup.ps1` run for real, with a stand-in `python` that installs nothing."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[3] / "scripts" / "setup.ps1"

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the script is for Windows")


def _run(tmp_path: Path, platform: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """The script's result and the `python` calls other than the platform question."""
    calls = tmp_path / "calls.txt"
    answer = f"echo {platform}\r\n  exit /b 0" if platform else "exit /b 9"
    (tmp_path / "python.cmd").write_text(
        f'@echo off\r\nif "%~1"=="-c" (\r\n  {answer}\r\n)\r\n'
        f'echo %~1 %~2 %~3>>"%~dp0calls.txt"\r\nexit /b 1\r\n',
        encoding="ascii",
        newline="",
    )
    system32 = Path(os.environ["SystemRoot"]) / "System32"
    powershell = system32 / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    assert shutil.which(powershell)
    env = {**os.environ, "PATH": f"{tmp_path};{system32}", "PATHEXT": ".EXE;.CMD"}
    argv = [str(powershell), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT)]
    result = subprocess.run(  # noqa: S603 - fixed argv
        argv, capture_output=True, text=True, errors="replace", env=env, timeout=120, check=False
    )
    made = calls.read_text(encoding="ascii").splitlines() if calls.exists() else []
    return result, made


def test_an_arm64_python_is_refused_before_anything_is_installed(tmp_path: Path) -> None:
    result, calls = _run(tmp_path, "win-arm64")

    assert result.returncode == 1
    assert "ARM64" in result.stdout and "x86-64" in result.stdout
    assert "python.org" in result.stdout
    assert calls == []


def test_an_x64_python_goes_on_to_install_uv(tmp_path: Path) -> None:
    result, calls = _run(tmp_path, "win-amd64")

    assert [call.strip() for call in calls] == ["-m pip install"]
    assert "failed: uv" in result.stdout  # the stand-in installs nothing
    assert result.returncode == 1


def test_a_python_that_does_not_start_is_said_so(tmp_path: Path) -> None:
    result, calls = _run(tmp_path, "")

    assert result.returncode == 1
    assert "could not be started" in result.stdout
    assert calls == []
