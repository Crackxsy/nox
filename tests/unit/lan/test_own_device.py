"""Which paired device is asking comes from the connection, not from reading its client id."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from nox.ipc.dispatch import RequestContext
from nox.ipc.roles import DEVICE_ROLE
from nox.lan.install import _register_requests
from nox.security.access import ClientContext, ClientKind, PeerClass

DEVICE = "a" * 32


class _Devices:
    async def expire_idle(self) -> None:
        return None

    def devices(self) -> list[Any]:
        return [
            SimpleNamespace(
                id=DEVICE,
                name="Tablet",
                paired_at=SimpleNamespace(isoformat=lambda: ""),
                last_seen_at=None,
                revoked_at=None,
            )
        ]


async def test_the_own_device_is_marked_by_what_the_connection_says() -> None:
    handlers: dict[str, Any] = {}
    core = SimpleNamespace(
        registry=SimpleNamespace(
            register=lambda name, _model, handler, roles=None: handlers.__setitem__(name, handler)
        )
    )
    _register_requests(core, SimpleNamespace(devices=_Devices(), enabled=True))  # type: ignore[arg-type]
    connection = ClientContext(
        "browser-1", DEVICE_ROLE, ClientKind.DEVICE, DEVICE, "", PeerClass.LOCAL
    )
    ctx = RequestContext("browser-1", DEVICE_ROLE, None, connection=connection)  # type: ignore[arg-type]
    listed = await handlers["lan.devices.list"](ctx, None)
    assert [row["current"] for row in listed["devices"]] == [True]
