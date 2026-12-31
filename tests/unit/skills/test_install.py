"""The dashboard's requests about self-built skills."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nox.core.config import NoxConfig
from nox.ipc.dispatch import RequestContext, RequestRegistry
from nox.ipc.protocol import Envelope, Kind, Source
from nox.skills import install as skills
from nox.tools.registry import ToolRegistry


async def test_a_removed_skill_can_be_asked_back_over_ipc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(skills, "nox_home", lambda: tmp_path)
    registry = RequestRegistry()
    core: Any = SimpleNamespace(
        config=NoxConfig(),
        plugins=SimpleNamespace(records=dict, sandboxed_spawner=None, global_egress_allowlist=()),
        tool_registry=ToolRegistry(),
        registry=registry,
        security=SimpleNamespace(
            privacy=SimpleNamespace(allows_cloud=lambda: False),
            gate=None,
            audit=None,
            killswitch=SimpleNamespace(register_stop_hook=lambda _n, _h: lambda: None),
        ),
        bus=SimpleNamespace(subscribe=lambda _n, _h: lambda: None),
        extensions={},
    )
    skills.install(core)

    request = Envelope(
        kind=Kind.REQUEST,
        name="skills.restore",
        src=Source(role="dashboard", id="dashboard:1"),
        payload={"id": "dice"},
    )
    context = RequestContext(client_id="dashboard:1", role="dashboard", request=request)
    reply = await registry.dispatch(context, request)

    assert reply.kind is Kind.RESPONSE, reply.payload
    assert reply.payload == {"ok": False, "reason": "there is no removed skill with this name"}
