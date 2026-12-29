"""The control token stops at the process it was handed to: the core takes it out of its
environment, so nothing the core starts inherits it, and the shell is never handed it (it reads the
protected token file)."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from nox.supervisor import messages as m
from nox.supervisor.client import SupervisorClient
from nox.supervisor.main import Supervisor

from .test_supervisor import settings, wait_until

TOKEN = "t" * 32  # noqa: S105 - test token

WRITE_ENV = (
    "import os, sys, pathlib; "
    "pathlib.Path(sys.argv[1]).write_text("
    "' '.join(sorted(k for k in os.environ if k.startswith('NOX_SUPERVISOR_'))), 'utf-8')"
)


def test_a_child_started_after_the_client_does_not_inherit_the_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(m.ENV_PORT, "4711")
    monkeypatch.setenv(m.ENV_TOKEN, TOKEN)

    assert SupervisorClient.from_env() is not None

    assert m.ENV_TOKEN not in os.environ
    child = subprocess.run(  # noqa: S603 - this interpreter, a fixed script
        [sys.executable, "-c", f"import os; print({m.ENV_TOKEN!r} in os.environ)"],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert child.stdout.strip() == "False"


def test_the_token_is_removed_even_without_a_port(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(m.ENV_PORT, raising=False)
    monkeypatch.setenv(m.ENV_TOKEN, TOKEN)

    assert SupervisorClient.from_env() is None

    assert m.ENV_TOKEN not in os.environ


@pytest.mark.parametrize("inherited", [False, True])
async def test_the_shell_is_not_handed_the_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, inherited: bool
) -> None:
    if inherited:  # the supervisor itself was started with the variable set
        monkeypatch.setenv(m.ENV_TOKEN, TOKEN)
    else:
        monkeypatch.delenv(m.ENV_TOKEN, raising=False)
    seen = tmp_path / "shell-env.txt"
    sup = Supervisor(settings(tmp_path, shell_command=[sys.executable, "-c", WRITE_ENV, str(seen)]))
    await sup.start()
    try:
        await wait_until(lambda: seen.exists() and bool(seen.read_text("utf-8")))
        await asyncio.sleep(0.05)
        assert seen.read_text("utf-8").split() == [m.ENV_HOST, m.ENV_PORT]
    finally:
        await sup.stop()
