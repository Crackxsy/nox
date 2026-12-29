"""Removing the PIN ends node access too: the node listener closes and connected nodes are cut."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from websockets.exceptions import ConnectionClosed

from nox.data.db import Database
from nox.ipc.handlers.core import CoreHandlers, SecurityPinSet
from nox.lan.tls import ensure_tls
from nox.security.secrets import InMemorySecretStore, PinManager
from tests.unit.node.support import (
    ADDRESSES,
    NAMES,
    client_context,
    greet,
    open_node,
    pair_node,
    recv_until,
)
from tests.unit.node.support_wiring import installed

pytestmark = pytest.mark.asyncio


@pytest.fixture
def db(tmp_path: Path) -> Any:
    database = Database(tmp_path / "nox.db")
    database.migrate()
    try:
        yield database
    finally:
        database.close()


async def test_removing_the_pin_closes_the_node_port_and_ends_node_sessions(
    tmp_path: Path, db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOX_USER_CONFIG", str(tmp_path / "user.yaml"))
    async with installed(tmp_path, db) as (core, runtime):
        tls = ensure_tls(tmp_path / "data" / "tls", names=NAMES, addresses=ADDRESSES)
        core.lan_runtime.tls, core.lan_runtime.running = tls, True
        listener = runtime.listener
        assert listener is not None
        for _ in range(100):
            if listener.running:
                break
            await asyncio.sleep(0.02)
        node = await pair_node(runtime.pairing, tmp_path)
        context = client_context(tls, node)
        ws = await open_node(listener, context)
        await greet(ws)
        port = listener.port

        async def stop_lan() -> None:
            pass

        pin = PinManager(InMemorySecretStore(), prefer_argon2=False)
        pin.set_pin("first-111")
        handlers = CoreHandlers(
            cast(
                "Any",
                SimpleNamespace(
                    security=SimpleNamespace(pin=pin),
                    config=core.config,
                    lan_runtime=SimpleNamespace(enabled=True, stop=stop_lan),
                    extensions={"node": runtime},
                    bus=None,
                ),
            )
        )
        ctx = cast("Any", SimpleNamespace(role="shell"))
        await handlers.pin_set(ctx, SecurityPinSet(current_pin="first-111", new_pin=""))

        assert not runtime.enabled and not runtime.running and not listener.sessions
        with pytest.raises(ConnectionClosed):
            await recv_until(ws, lambda _message: False)
        with pytest.raises(OSError):
            await asyncio.open_connection("127.0.0.1", port)
