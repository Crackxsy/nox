"""A hanging `icacls` does not hang the start: it counts as not restricted."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import structlog

from nox.ipc import tokens
from nox.node.device import home


@pytest.fixture
def limits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """An `icacls` that never returns by itself; holds the time limit of every call. Recorded
    rather than asserted inside: the caller swallows whatever the call raises."""
    seen: list[float] = []

    def hanging(cmd: Any, **kwargs: Any) -> Any:
        seen.append(kwargs.get("timeout") or 0)
        raise subprocess.TimeoutExpired(cmd, seen[-1])

    monkeypatch.setattr(subprocess, "run", hanging)
    return seen


def test_a_hanging_icacls_reads_as_not_restricted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limits: list[float]
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(tokens, "_current_user_sid", lambda: "S-1-5-21-1-2-3-1001")
    assert tokens.restrict_to_owner(tmp_path / "token") is False
    assert len(limits) == 1 and 0 < limits[0] <= 60


def test_a_hanging_icacls_on_a_node_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limits: list[float]
) -> None:
    monkeypatch.setenv("USERNAME", "mira")
    with structlog.testing.capture_logs() as captured:
        assert home.restrict_dir_to_owner(tmp_path) is False
    assert len(limits) == 1 and 0 < limits[0] <= 60
    assert [entry["event"] for entry in captured] == ["node.icacls_timeout"]


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows ACL")
def test_a_node_start_says_that_its_folder_stayed_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nox.node.device.cli import runtime as cli_runtime

    monkeypatch.setattr(cli_runtime, "restrict_dir_to_owner", lambda p: False)
    node = home.NodeHome(tmp_path / "h")
    node.path.mkdir()
    with structlog.testing.capture_logs() as captured:
        cli_runtime.build(node, sandbox=lambda: None).audit._conn.close()  # type: ignore[attr-defined]
    assert "node.folder_not_restricted" in [entry["event"] for entry in captured]
