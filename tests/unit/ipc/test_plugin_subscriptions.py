"""A plugin client follows only the events its manifest declares, whatever it asks the hub for."""

from __future__ import annotations

import asyncio

from nox.ipc.errors import ERR_PERMISSION
from nox.ipc.protocol import NAME_SUBSCRIBE, Kind
from nox.ipc.server import IpcHub
from nox.ipc.tokens import TokenStore

from .conftest import RawClient, SimpleBus


async def plugin_client(raw: object, tokens: TokenStore, plugin_id: str) -> RawClient:
    client: RawClient = await raw("plugin", f"plugin:{plugin_id}")  # type: ignore[operator]
    reply = await client.auth(tokens.issue_worker_token(f"plugin:{plugin_id}"))
    assert reply.kind is Kind.RESPONSE, reply.payload
    return client


async def test_a_plugin_gets_only_what_it_declared(
    hub: IpcHub, raw: object, tokens: TokenStore
) -> None:
    hub.plugin_subscriptions = lambda client_id: (
        ("security.*", "x.y") if client_id == "plugin:dice" else ()
    )
    client = await plugin_client(raw, tokens, "dice")
    asked = ["*", "**", "voice.*", "voice.transcript_ready", "twitch.chat_message", "x.y",
             "security.*", "security.kill_switch"]  # fmt: skip
    reply = await client.request(NAME_SUBSCRIBE, {"patterns": asked})
    assert reply.kind is Kind.RESPONSE
    assert reply.payload["patterns"] == ["system.*", "x.y", "security.*", "security.kill_switch"]


async def test_without_a_policy_a_plugin_gets_the_system_defaults_only(
    hub: IpcHub, raw: object, tokens: TokenStore
) -> None:
    client = await plugin_client(raw, tokens, "dice")
    reply = await client.request(NAME_SUBSCRIBE, {"patterns": ["*", "voice.*"]})
    assert reply.payload["patterns"] == ["system.*"]


async def test_a_plugin_publishes_only_the_names_it_declared(
    hub: IpcHub, raw: object, tokens: TokenStore, bus: SimpleBus
) -> None:
    client = await plugin_client(raw, tokens, "dice")
    # The last one shows that the hub keeps the namespace rule whatever it was handed.
    hub.declare_events("plugin:dice", ["dice.rolled", "stream.started", "desktop.computer_use"])
    for name in ("dice.other", "stream.ended", "desktop.computer_use"):
        await client.send(Kind.EVENT, name)
        reply = await client.recv()
        assert reply.payload["code"] == ERR_PERMISSION, name
    await client.send(Kind.EVENT, "dice.rolled")
    await client.send(Kind.EVENT, "stream.started")
    await asyncio.sleep(0.2)
    published = [e.name for e in bus.published if not e.name.startswith("ipc.")]
    assert published == ["dice.rolled", "stream.started"]


def test_a_plugin_token_never_authenticates_as_a_worker() -> None:
    store = TokenStore()
    token = store.issue_worker_token("plugin:dice")
    assert not store.authenticate(token, "worker", "plugin:dice").ok
    worker = store.issue_worker_token("worker:stt")
    assert not store.authenticate(worker, "plugin", "worker:stt").ok
    ok = store.issue_worker_token("plugin:dice")
    assert store.authenticate(ok, "plugin", "plugin:dice").ok
