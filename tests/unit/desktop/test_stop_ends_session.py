"""Saying stop ends a computer-use session and takes its grant back."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from nox.core.config import NoxConfig
from nox.desktop.game_guard import GameGuard
from nox.desktop.install import _install_computer_use
from nox.tools.registry import ToolRegistry


async def test_a_stop_ends_the_session_and_its_grant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(GameGuard, "running", lambda _self: False)
    config = NoxConfig()
    config.desktop.computer_use.enabled = True
    nothing = lambda *_a, **_k: None  # noqa: E731
    granted: list[str] = []
    revoked: list[str] = []
    hooks: dict[str, Any] = {}
    core = SimpleNamespace(
        config=config,
        security=SimpleNamespace(
            engine=SimpleNamespace(
                pending=list,
                grant_temporary=lambda grant: granted.append(grant.grant_id),
                revoke=revoked.append,
                revoke_scope=nothing,
            ),
            audit=SimpleNamespace(append=nothing),
            killswitch=SimpleNamespace(register_stop_hook=nothing),
        ),
        tool_registry=ToolRegistry(),
        orchestrator=SimpleNamespace(add_user_stop_hook=hooks.__setitem__),
        bus=None,
    )
    computer = _install_computer_use(core)  # type: ignore[arg-type]
    start = core.tool_registry.get("computer.session_start")
    assert start is not None
    await start.handler({"purpose": "write a note", "program": "editor.exe"})
    assert computer.active and len(granted) == 1

    for hook in hooks.values():
        hook()

    assert not computer.active and revoked == granted
    assert computer.typing_stopped() == "stopped"
