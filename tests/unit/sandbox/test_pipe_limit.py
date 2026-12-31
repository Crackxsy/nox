"""The egress pipe serves only so many connections at once. Windows only."""

from __future__ import annotations

import asyncio
import sys
from typing import Any

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="named pipes")


def _open(path: str) -> Any:
    return open(path, "r+b", buffering=0)


async def test_no_more_instances_than_the_limit_and_a_freed_one_serves_again() -> None:
    from nox.sandbox._win32 import current_user_sid
    from nox.sandbox._winpipe import PipeListener, pipe_sddl

    served = 0

    async def echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal served
        served += 1
        while data := await reader.read(1024):
            writer.write(data)
            await writer.drain()

    listener = PipeListener(sddl=pipe_sddl(current_user_sid()), handler=echo, max_instances=2)
    path = await listener.start()
    clients: list[Any] = []
    try:
        for _ in range(2):
            clients.append(await asyncio.to_thread(_open, path))
            await asyncio.sleep(0.1)
        assert served == 2

        with pytest.raises(OSError):
            clients.append(await asyncio.to_thread(_open, path))

        clients.pop(0).close()
        for _ in range(100):
            await asyncio.sleep(0.05)
            try:
                clients.append(await asyncio.to_thread(_open, path))
                break
            except OSError:
                continue
        else:
            pytest.fail("the freed instance was never offered again")
        await asyncio.to_thread(clients[-1].write, b"hello")
        assert await asyncio.wait_for(asyncio.to_thread(clients[-1].read, 5), 5) == b"hello"
        assert served == 3
    finally:
        for client in clients:
            client.close()
        await asyncio.wait_for(listener.close(), 10)


async def test_the_proxys_pipe_is_limited_like_its_connections() -> None:
    from nox.sandbox._winpipe import MAX_INSTANCES
    from nox.sandbox.proxy import MAX_CONNECTIONS

    assert MAX_INSTANCES == MAX_CONNECTIONS < 255
