"""What `install_client` hands the server manager."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nox.core.config import NoxConfig
from nox.mcp import install

TODAY = date(2031, 3, 10)


async def test_a_server_started_after_the_date_gets_no_weak_sandbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    today = [TODAY]
    monkeypatch.setattr("nox.core.config.hands._today", lambda: today[0])
    monkeypatch.setattr(install, "nox_home", lambda: tmp_path)
    started: list[bool] = []
    captured: dict[str, Any] = {}

    def build(*_args: Any, accept_weak: bool, **_kwargs: Any) -> Any:
        async def launch(*_a: Any, **_k: Any) -> None:
            started.append(accept_weak)

        return SimpleNamespace(sandboxed=True, launch=launch)

    class Manager:
        unsandboxed = False

        def __init__(self, **kwargs: Any) -> None:
            captured.update(kwargs)

        async def start(self) -> None:
            pass

    monkeypatch.setattr(install, "default_launcher", build)
    monkeypatch.setattr(install, "McpServerManager", Manager)
    core: Any = SimpleNamespace(
        tool_registry=object(),
        config=NoxConfig(
            hands={"accept_weak_sandbox": True, "accept_weak_sandbox_until": str(TODAY)}
        ),
        security=SimpleNamespace(
            audit=None,
            egress=SimpleNamespace(client=None),
            secrets=None,
            privacy=SimpleNamespace(allows_cloud=lambda: True),
            killswitch=SimpleNamespace(register_stop_hook=lambda _n, _h: lambda: None),
        ),
        registry=None,
        bus=SimpleNamespace(subscribe=lambda _n, _h: lambda: None),
    )
    runtime = install.install_client(core)
    assert runtime is not None and runtime.start_task is not None
    await runtime.start_task
    launcher = captured["launcher"]
    start = {"cwd": tmp_path, "env": {}, "network": False, "server_id": "demo"}

    await launcher.launch(["server"], **start)
    today[0] = TODAY + timedelta(days=1)
    await launcher.launch(["server"], **start)

    assert started == [True, False]
    assert launcher.sandboxed is True


@pytest.mark.parametrize("unsandboxed", [True, False])
async def test_programs_without_a_sandbox_show_on_the_health_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unsandboxed: bool
) -> None:
    monkeypatch.setattr(install, "nox_home", lambda: tmp_path)
    checks: list[Any] = []

    class Manager:
        def __init__(self, **_kwargs: Any) -> None:
            self.unsandboxed = unsandboxed

        async def start(self) -> None:
            pass

    monkeypatch.setattr(install, "McpServerManager", Manager)
    core: Any = SimpleNamespace(
        tool_registry=object(),
        config=NoxConfig(),
        security=SimpleNamespace(
            audit=None,
            egress=SimpleNamespace(client=None),
            secrets=None,
            privacy=SimpleNamespace(allows_cloud=lambda: True),
            killswitch=SimpleNamespace(register_stop_hook=lambda _n, _h: lambda: None),
        ),
        health=SimpleNamespace(add_check=checks.append),
        registry=None,
        bus=SimpleNamespace(subscribe=lambda _n, _h: lambda: None),
    )

    runtime = install.install_client(core)
    assert runtime is not None and runtime.start_task is not None
    await runtime.start_task

    shown = [check for check in checks if check.name == "mcp.sandbox"]
    assert len(shown) == int(unsandboxed)
    if shown:
        status, _reason = await shown[0].probe()
        assert status.value == "limited"
