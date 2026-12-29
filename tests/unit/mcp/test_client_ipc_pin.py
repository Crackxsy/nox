"""Adding, approving and switching on an external server runs code: with a PIN set, each of
them needs it. Listing, switching off and removing only narrow and stay free."""

from __future__ import annotations

from typing import Any, cast

import pytest

from nox.ipc.dispatch import RequestContext, RequestRegistry
from nox.ipc.errors import ERR_PERMISSION
from nox.ipc.protocol import Envelope, Kind, Source
from nox.mcp.client_ipc import register_mcp_client_ipc
from nox.security.access import AccessPolicy
from nox.security.gate import SecurityChangeGate
from nox.security.secrets import InMemorySecretStore, PinManager

PIN = "first-111"

RUNNING: list[tuple[str, dict[str, Any]]] = [
    ("mcp.servers.add", {"id": "weather", "command": ["weather-server"], "version": "1.0"}),
    ("mcp.servers.approve", {"id": "weather"}),
    ("mcp.servers.enable", {"id": "weather", "enabled": True}),
]


class Manager:
    sandboxed = False

    def __init__(self) -> None:
        self.calls: list[str] = []

    def status(self) -> list[dict[str, Any]]:
        return []

    async def add(self, cfg: Any, *, by: str) -> dict[str, Any]:
        self.calls.append("add")
        return {"ok": True}

    async def approve(self, server_id: str, *, by: str) -> dict[str, Any]:
        self.calls.append("approve")
        return {"ok": True}

    async def set_enabled(self, server_id: str, enabled: bool, *, by: str) -> dict[str, Any]:
        self.calls.append("enable" if enabled else "disable")
        return {"ok": True}

    async def remove(self, server_id: str, *, by: str) -> dict[str, Any]:
        self.calls.append("remove")
        return {"ok": True}


def setup(*, pin_set: bool, wired: bool = True) -> tuple[RequestRegistry, Manager]:
    pin = PinManager(InMemorySecretStore(), prefer_argon2=False)
    if pin_set:
        pin.set_pin(PIN)
    gate = SecurityChangeGate(pin, required=True)
    registry = RequestRegistry(AccessPolicy(gate=lambda: gate) if wired else AccessPolicy())
    manager = Manager()
    register_mcp_client_ipc(registry, cast("Any", manager))
    return registry, manager


async def send(registry: RequestRegistry, name: str, payload: dict[str, Any]) -> Envelope:
    request = Envelope(
        kind=Kind.REQUEST, name=name, src=Source(role="dashboard", id="ui"), payload=payload
    )
    ctx = RequestContext(client_id="ui", role="dashboard", request=request)
    return await registry.dispatch(ctx, request)


@pytest.mark.parametrize(("name", "payload"), RUNNING)
async def test_with_a_pin_set_it_needs_that_pin(name: str, payload: dict[str, Any]) -> None:
    registry, manager = setup(pin_set=True)

    for extra in ({}, {"pin": "wrong-000"}):
        response = await send(registry, name, {**payload, **extra})
        assert response.kind is Kind.ERROR
        assert response.payload["code"] == ERR_PERMISSION
    assert manager.calls == []

    response = await send(registry, name, {**payload, "pin": PIN})
    assert response.kind is Kind.RESPONSE
    assert len(manager.calls) == 1


@pytest.mark.parametrize(("name", "payload"), RUNNING)
async def test_without_a_pin_nothing_is_asked(name: str, payload: dict[str, Any]) -> None:
    registry, manager = setup(pin_set=False)

    assert (await send(registry, name, payload)).kind is Kind.RESPONSE
    assert len(manager.calls) == 1


@pytest.mark.parametrize(("name", "payload"), RUNNING)
async def test_without_a_pin_gate_it_is_refused(name: str, payload: dict[str, Any]) -> None:
    registry, manager = setup(pin_set=False, wired=False)

    assert (await send(registry, name, payload)).kind is Kind.ERROR
    assert manager.calls == []


async def test_narrowing_needs_no_pin() -> None:
    registry, manager = setup(pin_set=True)

    await send(registry, "mcp.servers.list", {})
    await send(registry, "mcp.servers.enable", {"id": "weather", "enabled": False})
    await send(registry, "mcp.servers.remove", {"id": "weather"})

    assert manager.calls == ["disable", "remove"]
