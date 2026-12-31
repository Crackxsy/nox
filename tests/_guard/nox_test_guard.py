"""Cuts a test process off from the machine it runs on: an in-memory keyring instead of the real
one, and no socket operation beyond loopback.

`tests/conftest.py` installs it in the test process and puts this folder on `PYTHONPATH`, so the
`sitecustomize.py` next to it installs it in every Python process a test starts. Standard library
only, apart from the keyring base class where `keyring` is installed: it may run in any
interpreter. If a child cannot import it, `keyring` fails to load there instead of falling back.
"""

from __future__ import annotations

import ipaddress
import os
import socket
import sys
from contextlib import suppress
from typing import Any

__all__ = ["NameBlockedError", "OutboundBlockedError", "install", "network_allowed"]

KEYRING_ENV = "PYTHON_KEYRING_BACKEND"
KEYRING_BACKEND = f"{__name__}.MemoryKeyring"

#: Raised to True for a test that was explicitly selected to reach real services (`network`).
_allowed = [False]
_installed = [False]


class OutboundBlockedError(ConnectionRefusedError):
    """A test tried to reach something beyond loopback."""


class NameBlockedError(socket.gaierror):
    """A test tried to look up a name on the network."""


def network_allowed(value: bool) -> None:
    _allowed[0] = value


def _is_local(host: object) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if host is None:
        return True
    text = str(host).split("%", 1)[0].lower()
    if text in ("", "localhost", socket.gethostname().lower()):
        return True
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None) or address
    return mapped.is_loopback or mapped.is_unspecified


def _check(address: object) -> None:
    # A tuple is an internet address; anything else (a pipe, a Unix socket) stays on the machine.
    if _allowed[0] or not isinstance(address, tuple) or not address:
        return
    if not _is_local(address[0]):
        raise OutboundBlockedError("tests reach loopback only")


def _is_literal(host: object) -> bool:
    with suppress(ValueError):
        ipaddress.ip_address(str(host).split("%", 1)[0])
        return True
    return False


def _audit(event: str, args: tuple[Any, ...]) -> None:
    if event in ("socket.connect", "socket.sendto", "socket.sendmsg"):
        _check(args[1])
    elif event in ("socket.getaddrinfo", "socket.gethostbyname"):
        # An address written out needs no lookup: what is done with it is checked above.
        if not _allowed[0] and not _is_local(args[0]) and not _is_literal(args[0]):
            raise NameBlockedError(socket.EAI_NONAME, "tests look up no names on the network")


def _guard_proactor() -> None:
    """Windows: asyncio connects and sends through I/O completion ports, past the audit events."""
    from asyncio import windows_events  # noqa: PLC0415 - exists on Windows only

    proactor: Any = windows_events.IocpProactor
    connect, sendto = proactor.connect, proactor.sendto

    def guarded_connect(self: Any, conn: Any, address: Any) -> Any:
        _check(address)
        return connect(self, conn, address)

    def guarded_sendto(self: Any, conn: Any, buf: Any, flags: int = 0, addr: Any = None) -> Any:
        _check(addr)
        return sendto(self, conn, buf, flags, addr)

    proactor.connect, proactor.sendto = guarded_connect, guarded_sendto


class _Unavailable:
    priority = 1


def _backend_class() -> type:
    try:
        from keyring.backend import KeyringBackend  # noqa: PLC0415
        from keyring.errors import PasswordDeleteError  # noqa: PLC0415
    except ImportError:  # an interpreter without keyring has no keyring to reach
        return _Unavailable

    class MemoryKeyring(KeyringBackend):
        """What a test stores stays in its own process."""

        priority = 1  # type: ignore[assignment]

        def __init__(self) -> None:
            super().__init__()
            self._entries: dict[tuple[str, str], str] = {}

        def get_password(self, service: str, username: str) -> str | None:
            return self._entries.get((service, username))

        def set_password(self, service: str, username: str, password: str) -> None:
            self._entries[(service, username)] = password

        def delete_password(self, service: str, username: str) -> None:
            if self._entries.pop((service, username), None) is None:
                raise PasswordDeleteError(username)

    MemoryKeyring.__qualname__ = "MemoryKeyring"
    return MemoryKeyring


def __getattr__(name: str) -> Any:
    # Built on first use: importing `keyring` at interpreter start would slow every child down,
    # and `keyring` imports this module while it is still loading itself.
    if name == "MemoryKeyring":
        globals()[name] = _backend_class()
        return globals()[name]
    raise AttributeError(name)


def install() -> None:
    os.environ[KEYRING_ENV] = KEYRING_BACKEND
    if _installed[0]:
        return
    _installed[0] = True
    sys.addaudithook(_audit)
    if sys.platform == "win32":
        _guard_proactor()
