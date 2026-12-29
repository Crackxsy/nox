"""Fake process ids must never be looked up among the machine's real processes."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def no_real_process_tree(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("nox.desktop.computer_use._runs_shell", lambda _pid: False, raising=False)
