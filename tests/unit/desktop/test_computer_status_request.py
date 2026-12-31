"""`desktop.computer.status`: a shell that starts or reconnects learns of a running session."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from nox.core.config import NoxConfig
from nox.desktop.game_guard import GameGuard
from nox.desktop.install import _install_computer_use
from nox.ipc.roles import LOCAL_UI_ROLES
from nox.tools.registry import ToolRegistry


class Requests:
    def __init__(self) -> None:
        self.handlers: dict[str, tuple[type, Any, tuple[str, ...]]] = {}
        self.policy = SimpleNamespace(add_condition=lambda _condition: None)

    def register(self, name: str, model: type, handler: Any, *, roles: tuple[str, ...]) -> None:
        self.handlers[name] = (model, handler, roles)


async def test_the_status_says_whether_a_session_on_this_pc_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(GameGuard, "running", lambda _self: False)
    config = NoxConfig()
    config.desktop.computer_use.enabled = True
    nothing = lambda *_a, **_k: None  # noqa: E731
    engine = SimpleNamespace(pending=list, grant_temporary=nothing, revoke=nothing)
    requests = Requests()
    core = SimpleNamespace(
        config=config,
        security=SimpleNamespace(
            engine=engine,
            audit=SimpleNamespace(append=nothing),
            killswitch=SimpleNamespace(register_stop_hook=nothing),
        ),
        tool_registry=ToolRegistry(),
        registry=requests,
        bus=None,
    )
    computer = _install_computer_use(core)  # type: ignore[arg-type]

    model, handler, roles = requests.handlers["desktop.computer.status"]
    assert roles == LOCAL_UI_ROLES  # not for paired devices
    assert await handler(None, model()) == {"active": False}
    computer.start_session(minutes=1, max_actions=1, program="editor")
    assert await handler(None, model()) == {"active": True}
    computer.end_session("test")
    assert await handler(None, model()) == {"active": False}
