"""The test suite is cut off from the machine it runs on: no test, and no Python process a test
starts, reaches the real keyring or anything beyond loopback (`tests/_guard`).

Only the *type* of a keyring backend is looked at, never an entry. Addresses are from the range
reserved for documentation.
"""

from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
from collections.abc import Callable

import keyring
import pytest

from nox.plugins.manager import worker_environment

BLOCKED = ("OutboundBlockedError", "NameBlockedError")
ELSEWHERE = ("192.0.2.1", 9)

BACKEND = "import keyring; print(type(keyring.get_keyring()).__module__)"
CONNECT = """
import socket
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
    try:
        s.connect(("192.0.2.1", 9))
        print("reached")
    except OSError as exc:
        print(type(exc).__name__)
"""
CHILD_ENVIRONMENTS: list[Callable[[], dict[str, str]]] = [
    lambda: dict(os.environ),  # core workers, nodes, command line
    worker_environment,  # plugin workers and foreign tool servers
]


def _child(code: str, env: dict[str, str]) -> str:
    done = subprocess.run(  # noqa: S603 - this interpreter, a fixed script
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=30
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return done.stdout.strip()


def test_the_keyring_of_a_test_is_not_the_one_of_the_machine() -> None:
    assert type(keyring.get_keyring()).__module__ == "nox_test_guard"


@pytest.mark.parametrize("environment", CHILD_ENVIRONMENTS, ids=["inherited", "plugin-worker"])
def test_a_started_process_gets_no_real_keyring_either(
    environment: Callable[[], dict[str, str]],
) -> None:
    assert _child(BACKEND, environment()) == "nox_test_guard"


def test_a_socket_cannot_be_pointed_elsewhere() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock, pytest.raises(OSError) as caught:
        sock.connect(ELSEWHERE)
    assert caught.type.__name__ in BLOCKED


async def test_asyncio_cannot_connect_elsewhere() -> None:
    loop = asyncio.get_running_loop()
    with pytest.raises(OSError) as caught:
        transport, _ = await loop.create_datagram_endpoint(
            asyncio.DatagramProtocol, remote_addr=ELSEWHERE
        )
        transport.close()
    assert caught.type.__name__ in BLOCKED


async def test_asyncio_cannot_send_elsewhere() -> None:
    loop = asyncio.get_running_loop()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setblocking(False)
        with pytest.raises(OSError) as caught:
            await loop.sock_sendto(sock, b"x", ELSEWHERE)
    assert caught.type.__name__ in BLOCKED


def test_a_name_on_the_network_is_not_looked_up() -> None:
    with pytest.raises(OSError) as caught:
        socket.getaddrinfo("nox-test.invalid", 80)
    assert caught.type.__name__ in BLOCKED


@pytest.mark.parametrize("environment", CHILD_ENVIRONMENTS, ids=["inherited", "plugin-worker"])
def test_a_started_process_cannot_connect_elsewhere(
    environment: Callable[[], dict[str, str]],
) -> None:
    assert _child(CONNECT, environment()) in BLOCKED


async def test_loopback_stays_open() -> None:
    async def answer(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"ok")
        writer.close()

    server = await asyncio.start_server(answer, "127.0.0.1", 0)
    async with server:
        port = server.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("localhost", port)
        assert await reader.read() == b"ok"
        writer.close()
