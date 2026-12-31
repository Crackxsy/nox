"""The egress proxy's ceilings: idle time, connections at once, and bytes per run.

Everything stays on this computer's loopback: the "upstream" is a local stand-in.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest

from nox.sandbox import proxy as proxy_module
from nox.sandbox.netguard import NetGuard
from nox.sandbox.proxy import EgressProxy, ProxyDecision

CONNECT = b"CONNECT example.com:443 HTTP/1.1\r\n\r\n"
Streams = tuple[asyncio.StreamReader, asyncio.StreamWriter]


class Upstream:
    """Echoes what it gets; `flood` instead sends without being asked."""

    def __init__(self) -> None:
        self.flood = False
        self.port = 0
        self.received = 0
        self.writers: list[asyncio.StreamWriter] = []

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.writers.append(writer)
        with contextlib.suppress(OSError):
            while self.flood:
                writer.write(b"x" * 65536)
                await writer.drain()
            while data := await reader.read(65536):
                self.received += len(data)
                writer.write(data)
                await writer.drain()
        writer.close()


@pytest.fixture
async def upstream() -> AsyncIterator[Upstream]:
    stand_in = Upstream()
    server = await asyncio.start_server(stand_in.serve, "127.0.0.1", 0)
    stand_in.port = int(server.sockets[0].getsockname()[1])
    yield stand_in
    for writer in stand_in.writers:
        writer.transport.abort()
    server.close()


@pytest.fixture
async def make(upstream: Upstream) -> AsyncIterator[Callable[..., Any]]:
    made: list[EgressProxy] = []

    async def build(**limits: Any) -> tuple[EgressProxy, list[ProxyDecision]]:
        decisions: list[ProxyDecision] = []
        proxy = EgressProxy(
            allow=("example.com:443", "example.com:80"),
            guard=NetGuard(),
            audit=decisions.append,
            resolver=lambda _h, _p: [ipaddress.ip_address("93.184.216.34")],
            open_connection=lambda _h, _p: asyncio.open_connection("127.0.0.1", upstream.port),
            **limits,
        )
        await proxy.start()
        made.append(proxy)
        return proxy, decisions

    yield build
    for proxy in made:
        await asyncio.wait_for(proxy.stop(), 10)


async def _open(proxy: EgressProxy, request: bytes = CONNECT) -> tuple[Streams, bytes]:
    reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
    writer.write(request)
    await writer.drain()
    status = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
    return (reader, writer), status


async def _ended(reader: asyncio.StreamReader, within: float = 5.0) -> bytes:
    """What still arrives until the connection is over."""
    data = bytearray()
    try:
        async with asyncio.timeout(within):
            while chunk := await reader.read(65536):
                data += chunk
    except ConnectionError:
        pass
    return bytes(data)


def _limits(decisions: list[ProxyDecision]) -> list[str]:
    return [d.reason for d in decisions if not d.allowed]


async def test_a_tunnel_that_goes_quiet_is_closed_and_audited(make: Any) -> None:
    proxy, decisions = await make(idle_timeout_s=0.3)
    (reader, writer), status = await _open(proxy)
    assert status.startswith(b"HTTP/1.1 200")

    await _ended(reader)

    assert any("idle" in reason for reason in _limits(decisions))
    writer.close()


async def test_a_tunnel_with_traffic_outlives_the_idle_time(make: Any) -> None:
    proxy, decisions = await make(idle_timeout_s=0.5)
    (reader, writer), _ = await _open(proxy)

    for _ in range(6):
        writer.write(b"ping")
        assert await asyncio.wait_for(reader.readexactly(4), 5) == b"ping"
        await asyncio.sleep(0.2)

    assert _limits(decisions) == []
    writer.close()


async def test_a_reader_that_stops_reading_does_not_hold_the_tunnel(
    make: Any, upstream: Upstream
) -> None:
    upstream.flood = True
    proxy, decisions = await make(idle_timeout_s=0.5)
    (_reader, writer), _ = await _open(proxy)

    async with asyncio.timeout(15):
        while not _limits(decisions):  # noqa: ASYNC110 - the audit is the signal
            await asyncio.sleep(0.05)

    assert "idle" in _limits(decisions)[0]
    writer.close()


async def test_only_so_many_connections_at_once(make: Any) -> None:
    proxy, decisions = await make(max_connections=2)
    first, _ = await _open(proxy)
    second, _ = await _open(proxy)

    third, status = await _open(proxy)

    assert status.startswith(b"HTTP/1.1 503")
    assert any("connections" in reason for reason in _limits(decisions))
    first[1].close()
    await _ended(first[0])
    await asyncio.sleep(0.1)
    fourth, status = await _open(proxy)
    assert status.startswith(b"HTTP/1.1 200")
    for _reader, writer in (second, third, fourth):
        writer.close()


async def test_a_client_that_never_finishes_its_request_is_let_go(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(proxy_module, "_HEAD_TIMEOUT_S", 0.5)
    proxy, _ = await make(max_connections=1)
    reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
    writer.write(b"CONNECT example.com:443 HTTP/1.1\r\n")

    async def drip() -> None:
        with contextlib.suppress(OSError):
            while True:
                await asyncio.sleep(0.2)
                writer.write(b"X-More: 1\r\n")

    dripping = asyncio.create_task(drip())
    try:
        await _ended(reader, within=4.0)
    finally:
        dripping.cancel()
        writer.close()


async def test_the_byte_budget_ends_the_tunnel_and_allows_no_new_one(
    make: Any, upstream: Upstream
) -> None:
    proxy, decisions = await make(max_bytes=100_000)
    (reader, writer), _ = await _open(proxy)

    writer.write(b"y" * 400_000)
    echoed = await _ended(reader)

    assert upstream.received <= 100_000 and len(echoed) <= 100_000
    assert any("byte budget" in reason for reason in _limits(decisions))
    later, status = await _open(proxy)
    assert status.startswith(b"HTTP/1.1 403")
    writer.close()
    later[1].close()


async def test_the_byte_budget_counts_plain_http_too(make: Any, upstream: Upstream) -> None:
    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 400000\r\n\r\n" + b"z" * 400_000)
        with contextlib.suppress(OSError):
            await writer.drain()
        writer.close()

    server = await asyncio.start_server(answer, "127.0.0.1", 0)
    upstream.port = int(server.sockets[0].getsockname()[1])
    try:
        proxy, decisions = await make(max_bytes=100_000, forward_plain_http=True)
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
        writer.write(b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n")

        received = await _ended(reader)

        assert len(received) <= 101_000
        assert any("byte budget" in reason for reason in _limits(decisions))
        writer.close()
    finally:
        server.close()


async def test_stopping_the_proxy_ends_the_tunnels_that_are_open(make: Any) -> None:
    proxy, _ = await make()
    (reader, writer), _ = await _open(proxy)

    await asyncio.wait_for(proxy.stop(), 5)

    assert await _ended(reader) == b""
    writer.close()
