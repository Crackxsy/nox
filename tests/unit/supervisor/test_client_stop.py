"""`SupervisorClient.stop()` must return even when it lands while a connection is being torn down.

Each test parks the client task at one await of the teardown path and cancels it right there. A
cancellation swallowed at that point leaves the reconnect loop running and `stop()` never returns.
"""

from __future__ import annotations

import asyncio

import pytest

from nox.ipc.protocol import Source
from nox.supervisor import messages as m
from nox.supervisor.client import SupervisorClient

SUP_SRC = Source(role="supervisor", id="s")


class FakeWriter:
    def __init__(self, *, block_close: bool = False) -> None:
        self.closing = asyncio.Event()
        self.block_close = block_close

    def write(self, data: bytes) -> None:
        pass

    async def drain(self) -> None:
        pass

    def close(self) -> None:
        pass

    async def wait_closed(self) -> None:
        self.closing.set()
        if self.block_close:
            await asyncio.Event().wait()


def connect_to(
    monkeypatch: pytest.MonkeyPatch, reader: asyncio.StreamReader, writer: FakeWriter
) -> SupervisorClient:
    async def open_connection(host: str, port: int) -> tuple[asyncio.StreamReader, FakeWriter]:
        return reader, writer

    monkeypatch.setattr(asyncio, "open_connection", open_connection)
    return SupervisorClient("127.0.0.1", 1, "t" * 32, reconnect_delay_s=0.01)


async def assert_stop_returns(client: SupervisorClient, writer: FakeWriter) -> None:
    task = client._task
    assert task is not None
    stopping = asyncio.create_task(client.stop())
    done, _ = await asyncio.wait({stopping}, timeout=2.0)
    if not done:  # do not leave a reconnect loop behind to hang the loop's teardown
        writer.block_close = False
        for _ in range(100):
            task.cancel()
            if (await asyncio.wait({task}, timeout=0.05))[0]:
                break
    assert done, "stop() hung: the client task swallowed its cancellation"
    assert task.done()


async def test_stop_while_closing_a_rejected_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    reader = asyncio.StreamReader()
    reader.feed_eof()  # no auth_ok: authentication fails and the writer is closed
    writer = FakeWriter(block_close=True)
    client = connect_to(monkeypatch, reader, writer)
    client.start()
    await asyncio.wait_for(writer.closing.wait(), 2.0)

    await assert_stop_returns(client, writer)


async def test_stop_while_the_heartbeat_is_winding_down(monkeypatch: pytest.MonkeyPatch) -> None:
    reader = asyncio.StreamReader()
    reader.feed_data(m.encode(m.make(m.NAME_AUTH_OK, {"ok": True}, SUP_SRC)))
    writer = FakeWriter()
    client = connect_to(monkeypatch, reader, writer)
    winding_down = asyncio.Event()

    async def slow_to_cancel(writer: asyncio.StreamWriter) -> None:
        try:
            reader.feed_eof()  # now that the heartbeat runs, end the session: it cancels it
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            winding_down.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(client, "_heartbeat_loop", slow_to_cancel)
    client.start()
    await asyncio.wait_for(winding_down.wait(), 2.0)

    await assert_stop_returns(client, writer)
