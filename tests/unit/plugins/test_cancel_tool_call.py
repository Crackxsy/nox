"""A tool call the core gives up on ends in the plugin's worker too.

Cancelling (stop, new input) or timing out a `tool.call` in the core has to reach the process that
does the work. The notice names one request on one connection, so it ends nothing else.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from nox.ipc.client import IpcClient
from nox.ipc.errors import ERR_TIMEOUT, IpcError
from nox.ipc.protocol import Envelope, Kind
from nox.ipc.server import IpcHub
from nox.ipc.tokens import TokenStore
from nox.plugins.manifest import parse_manifest
from nox.worker.plugin import PluginWorker
from tests.unit.ipc.conftest import RawClient, SimpleBus, build_registry

from .conftest import VALID_MANIFEST

pytestmark = pytest.mark.timeout(30)


class Tool:
    """A tool handler that runs until it is released, and says how it ended."""

    def __init__(self, *, swallows: bool = False) -> None:
        self.swallows = swallows
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.finished = asyncio.Event()
        self.release = asyncio.Event()

    async def __call__(self, _payload: dict[str, Any], _req: Any = None) -> dict[str, Any]:
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            if not self.swallows:
                raise
            await self.release.wait()
        self.finished.set()
        return {"done": True}


Connect = Callable[..., Awaitable[IpcClient]]


@pytest.fixture
async def hub(tmp_path: Path) -> AsyncIterator[tuple[IpcHub, TokenStore]]:
    from nox.ipc.server import HubSettings

    ref: dict[str, IpcHub] = {}
    tokens = TokenStore()
    made = IpcHub(HubSettings(port=0), tokens, build_registry(ref), SimpleBus(), tmp_path)
    await made.start()
    ref["hub"] = made
    yield made, tokens
    await made.stop()


@pytest.fixture
async def connect(hub: tuple[IpcHub, TokenStore]) -> AsyncIterator[Connect]:
    made, tokens = hub
    clients: list[IpcClient] = []

    async def open_plugin(plugin_id: str = "demo", **handlers: Any) -> IpcClient:
        client_id = f"plugin:{plugin_id}"
        client = IpcClient(made.url, tokens.issue_worker_token(client_id), "plugin", client_id)
        for name, handler in handlers.items():
            client.handle(name.replace("_", "."), handler)
        await client.connect()
        clients.append(client)
        return client

    yield open_plugin
    for client in clients:
        await client.close()


async def _call(made: IpcHub, tool: Tool, plugin_id: str = "demo", **kwargs: Any) -> Any:
    task = asyncio.create_task(
        made.request(f"plugin:{plugin_id}", "tool.call", {}, **{"timeout": 20, **kwargs})
    )
    await asyncio.wait_for(tool.started.wait(), 3)
    return task


async def test_cancelling_the_call_cancels_the_handler_in_the_worker(
    hub: tuple[IpcHub, TokenStore], connect: Connect
) -> None:
    made, _ = hub
    tool = Tool()
    await connect(tool_call=tool)
    task = await _call(made, tool)

    task.cancel()

    await asyncio.wait_for(tool.cancelled.wait(), 3)
    await asyncio.wait_for(made.wait_abandoned("plugin:demo"), 3)
    assert task.cancelled()
    assert not tool.finished.is_set()


async def test_a_call_that_times_out_cancels_the_handler(
    hub: tuple[IpcHub, TokenStore], connect: Connect
) -> None:
    made, _ = hub
    tool = Tool()
    await connect(tool_call=tool)
    task = await _call(made, tool, timeout=0.2)

    with pytest.raises(IpcError) as error:
        await task

    assert error.value.code == ERR_TIMEOUT
    await asyncio.wait_for(tool.cancelled.wait(), 3)


async def test_only_the_cancelled_call_ends(
    hub: tuple[IpcHub, TokenStore], connect: Connect
) -> None:
    made, _ = hub
    tools = {"first": Tool(), "second": Tool(), "other": Tool()}

    async def by_name(payload: dict[str, Any], req: Any = None) -> dict[str, Any]:
        return await tools[payload["name"]](payload, req)

    await connect("demo", tool_call=by_name)
    await connect("else", tool_call=tools["other"])

    def start(plugin_id: str, name: str) -> asyncio.Task[dict[str, Any]]:
        request = made.request(f"plugin:{plugin_id}", "tool.call", {"name": name}, timeout=20)
        return asyncio.create_task(request)

    first, second = start("demo", "first"), start("demo", "second")
    other = start("else", "other")
    for tool in tools.values():
        await asyncio.wait_for(tool.started.wait(), 3)

    first.cancel()
    await asyncio.wait_for(tools["first"].cancelled.wait(), 3)
    for tool in tools.values():
        tool.release.set()

    assert await asyncio.wait_for(second, 3) == {"done": True}
    assert await asyncio.wait_for(other, 3) == {"done": True}


async def test_a_handler_that_swallows_the_cancellation_does_not_hold_the_core(
    hub: tuple[IpcHub, TokenStore], connect: Connect
) -> None:
    made, _ = hub
    tool = Tool(swallows=True)
    await connect(tool_call=tool)
    task = await _call(made, tool)

    task.cancel()
    done, _pending = await asyncio.wait({task}, timeout=1)

    assert done == {task}
    await asyncio.wait_for(tool.cancelled.wait(), 3)
    ended = asyncio.ensure_future(made.wait_abandoned("plugin:demo"))
    await asyncio.sleep(0.2)
    assert not ended.done(), "the work is still going on, so it must not be reported as ended"
    tool.release.set()
    await asyncio.wait_for(ended, 3)


async def test_a_worker_that_does_not_know_the_notice_keeps_working(
    hub: tuple[IpcHub, TokenStore],
) -> None:
    from websockets.asyncio.client import connect as ws_connect

    from nox.ipc.protocol import Source

    made, tokens = hub
    conn = await ws_connect(made.url, open_timeout=5)
    client = RawClient(conn, Source(role="plugin", id="plugin:demo"))
    try:
        await client.auth(tokens.issue_worker_token("plugin:demo"))
        task = asyncio.create_task(made.request("plugin:demo", "tool.call", {}, timeout=20))
        request = await client.recv_named("tool.call")
        task.cancel()
        notice = await client.recv_named("tool.call")
        assert (notice.kind, notice.corr) == (Kind.CANCEL, request.id)
        ended = asyncio.ensure_future(made.wait_abandoned("plugin:demo"))
        await asyncio.sleep(0.1)
        assert not ended.done()

        # The late answer is taken as what it is, and the connection stays usable.
        await client.send(Kind.RESPONSE, "tool.call", {}, corr=request.id)
        await asyncio.wait_for(ended, 3)
        next_call = asyncio.create_task(made.request("plugin:demo", "tool.call", {}, timeout=20))
        request = await client.recv_named("tool.call")
        await client.send(Kind.RESPONSE, "tool.call", {"ok": True}, corr=request.id)
        assert await asyncio.wait_for(next_call, 3) == {"ok": True}
    finally:
        await conn.close()


async def test_an_unknown_or_finished_request_id_changes_nothing(
    hub: tuple[IpcHub, TokenStore], connect: Connect
) -> None:
    made, _ = hub
    tool = Tool()
    client = await connect(tool_call=tool)
    task = await _call(made, tool)

    for corr in ("no-such-request", None):
        client._dispatch(Envelope(kind=Kind.CANCEL, name="tool.call", corr=corr, src=client.source))
    await asyncio.sleep(0.1)

    assert not tool.cancelled.is_set()
    tool.release.set()
    assert await asyncio.wait_for(task, 3) == {"done": True}


async def test_a_client_cannot_cancel_through_the_hub(
    hub: tuple[IpcHub, TokenStore], connect: Connect
) -> None:
    """A plugin sending the notice itself reaches nobody: not another plugin, not the core."""
    made, _ = hub
    tool = Tool()
    await connect("demo", tool_call=tool)
    intruder = await connect("else")
    task = await _call(made, tool)
    request_id = next(iter(made._find("plugin:demo").pending))  # type: ignore[union-attr]

    await intruder._send(
        Envelope(kind=Kind.CANCEL, name="tool.call", corr=request_id, src=intruder.source)
    )
    await asyncio.sleep(0.2)

    assert not tool.cancelled.is_set()
    tool.release.set()
    assert await asyncio.wait_for(task, 3) == {"done": True}


async def test_only_tool_calls_are_cancelled(
    hub: tuple[IpcHub, TokenStore], connect: Connect
) -> None:
    made, _ = hub
    tool = Tool()
    await connect(other_job=tool)
    task = asyncio.create_task(made.request("plugin:demo", "other.job", {}, timeout=20))
    await asyncio.wait_for(tool.started.wait(), 3)

    task.cancel()
    await asyncio.sleep(0.2)

    assert not tool.cancelled.is_set()
    tool.release.set()


async def test_a_worker_that_loses_the_core_stops_its_tool_calls(
    hub: tuple[IpcHub, TokenStore], connect: Connect
) -> None:
    """Nobody can receive the answer or cancel the work any more."""
    made, tokens = hub
    tool = Tool()
    client_id = "plugin:demo"
    client = IpcClient(
        made.url,
        tokens.issue_worker_token(client_id),
        "plugin",
        client_id,
        on_connection_change=lambda up: worker.on_connection_change(up),
    )
    worker = PluginWorker(
        client=client, manifest=parse_manifest(VALID_MANIFEST), factory=lambda _api: None
    )
    client.handle("tool.call", tool)
    await client.connect()
    try:
        task = await _call(made, tool)

        await made.disconnect(client_id)

        await asyncio.wait_for(tool.cancelled.wait(), 3)
        with pytest.raises(IpcError):
            await task
    finally:
        await client.close()
