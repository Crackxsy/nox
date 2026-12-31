"""The Nox loopback egress proxy: the one hole the sandbox's network may pass through.

A sandboxed process has no network at the OS level (Windows low-integrity/AppContainer socket
denial, Linux `--unshare-net`). When a run declares egress, the backend instead gives it a network
path that can reach *only* this proxy, and sets `HTTPS_PROXY`/`HTTP_PROXY` to it. So every
connection the process makes arrives here as an HTTP `CONNECT`, and this is where the policy is
applied - outside the sandbox, in the core's own trust domain.

For each `CONNECT host:port` the proxy:

1. checks the per-proxy credentials (below),
2. checks `host:port` against the run's declared allow-list (nothing declared ⇒ nothing passes),
3. resolves the host and runs every address through `NetGuard` (loopback, LAN, link-local,
   metadata and the Home Assistant host are refused, which also defeats DNS rebinding),
4. opens the upstream connection to the vetted address and tunnels bytes both ways.

**Credentials.** Loopback is reachable by every local process, so a proxy without a secret would
be an open egress path past the policy for any program on the machine - another run's sandboxed
child included. Each proxy may therefore carry its own random credentials
(`EgressProxy.new_credentials()`): every request must present them as `Proxy-Authorization:
Basic`, compared in constant time, or gets `407` and a closed connection. The sandbox puts them
into the child's proxy URL (`http://user:secret@127.0.0.1:port`), so a child can use the proxy of
*its own* run and no other; the browser hands them to Chromium through Playwright. A proxy lives
exactly as long as the run, process or browser session it was made for.

**Plain HTTP.** The sandbox's proxy speaks only `CONNECT`; a sandboxed HTTP client tunnels even
plain HTTP through it. A browser cannot be told that - it sends `GET http://host/path` to its
proxy - so the browser's proxy is built with `forward_plain_http=True`. Such a connection carries
exactly **one** exchange: the request is read completely (`Content-Length`, or `chunked` decoded;
both at once, or any other transfer coding, is refused as a smuggling attempt), authorized like a
`CONNECT`, sent upstream in origin form with `Connection: close`, and exactly one response is
relayed back with `Connection: close` - then both sides are closed. Nothing the client sends after
its first request is ever read, so a pipelined second request to another host goes nowhere.

**Ceilings.** Each proxy serves at most `MAX_CONNECTIONS` connections at once (further ones get
`503`), closes one on which nothing moved for `IDLE_TIMEOUT_S`, and passes `MAX_BYTES` in both
directions over its lifetime - the run's byte budget; after that every connection ends and new
ones get `403`. Each of these is audited like a refused host, and `stop()` cuts what is open.

Each decision is handed to an audit callback. The listener binds `127.0.0.1` on an ephemeral port,
or - for the Linux sandbox, whose child has no route to the host's loopback - a Unix domain socket
in a private directory (`start_unix`).
Name resolution runs in a worker thread, never on the event loop.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hmac
import ipaddress
import os
import secrets
import shutil
import sys
import tempfile
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from nox.core.logging import get_logger
from nox.sandbox.netguard import BlockedAddress, NetGuard, resolve_all

if TYPE_CHECKING:
    from nox.sandbox._winpipe import PipeListener

_IpAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
StreamPair = tuple[asyncio.StreamReader, asyncio.StreamWriter]

log = get_logger(__name__)

__all__ = ["MAX_CONNECTIONS", "EgressProxy", "ProxyDecision", "allow_entry_matches"]

_CRLF = b"\r\n"
#: Request headers that belong to the hop between client and proxy, never forwarded upstream.
_HOP_HEADERS = frozenset(
    {
        b"proxy-connection",
        b"proxy-authorization",
        b"connection",
        b"keep-alive",
        b"te",
        b"trailer",
        b"upgrade",
        b"content-length",
        b"transfer-encoding",
    }
)
_RESPONSE_HOP_HEADERS = frozenset({b"connection", b"keep-alive", b"proxy-connection"})
_MAX_HEADER_LINES = 200
#: Largest request body the browser proxy forwards (a form post, an upload).
MAX_BODY_BYTES = 32 * 1024 * 1024
_IDLE_S = 60.0
#: Connections one proxy serves at once.
MAX_CONNECTIONS = 64
#: A tunnel on which nothing moves in either direction for this long is closed.
IDLE_TIMEOUT_S = 300.0
#: Bytes one proxy passes on, both directions together.
MAX_BYTES = 2 * 1024 * 1024 * 1024
#: The whole request line and headers, however slowly they arrive.
_HEAD_TIMEOUT_S = 10.0
#: The longest reaching an upstream may take, all its addresses together.
DIAL_TIMEOUT_S = 10.0
#: How long a close may wait for what is still buffered before the connection is cut.
_CLOSE_S = 5.0
_BUDGET_USED = "the run's byte budget is used up"


class _OverBudgetError(Exception):
    pass


class _BadRequestError(ValueError):
    pass


def allow_entry_matches(entry: str, host: str, port: int) -> bool:
    """One declared allow-list entry (`host` or `host:port`, `*` wildcards in the host)."""
    from nox.security.egress import entry_matches

    return entry_matches(entry, host.strip().lower().rstrip("."), port)


@dataclass(frozen=True, slots=True)
class ProxyDecision:
    allowed: bool
    host: str
    port: int
    reason: str


AuditFn = Callable[[ProxyDecision], None]
Resolver = Callable[[str, int], list[_IpAddress]]


class EgressProxy:
    """A loopback proxy that enforces one run's egress declaration (see the module docstring)."""

    def __init__(
        self,
        *,
        allow: Sequence[str],
        guard: NetGuard,
        audit: AuditFn | None = None,
        resolver: Resolver = resolve_all,
        open_connection: Callable[[str, int], Awaitable[StreamPair]] | None = None,
        forward_plain_http: bool = False,
        credentials: tuple[str, str] | None = None,
        max_connections: int = MAX_CONNECTIONS,
        idle_timeout_s: float = IDLE_TIMEOUT_S,
        max_bytes: int = MAX_BYTES,
    ) -> None:
        self._allow = tuple(allow)
        self._guard = guard
        self._audit = audit
        self._resolver = resolver
        self._open = open_connection or self._open_upstream
        self._forward_plain = forward_plain_http
        self._max_connections = max_connections
        self._idle_s = idle_timeout_s
        self._max_bytes = max_bytes
        self._spent = 0
        self._over_budget = False
        #: The connections being served, so that `stop()` can cut them.
        self._clients: dict[asyncio.Task[None], asyncio.StreamWriter] = {}
        self.credentials = credentials
        self._expected_auth = (
            base64.b64encode(f"{credentials[0]}:{credentials[1]}".encode()) if credentials else None
        )
        self._server: asyncio.AbstractServer | None = None
        self._pipe: PipeListener | None = None
        self.port = 0
        #: Where a child reaches the proxy when it is not loopback TCP: a Windows named pipe path
        #: (`start_pipe`) or a Unix socket path (`start_unix`). Empty while it only listens on TCP.
        self.socket_path = ""
        #: The private folder holding the Unix socket; removed by `stop()`. Never the pipe path.
        self._unix_dir = ""

    @staticmethod
    def new_credentials() -> tuple[str, str]:
        """Fresh random credentials for one proxy's lifetime."""
        return "nox", secrets.token_urlsafe(32)

    @property
    def url(self) -> str:
        """The proxy URL a client is given, credentials included when the proxy has them."""
        userinfo = f"{self.credentials[0]}:{self.credentials[1]}@" if self.credentials else ""
        return f"http://{userinfo}127.0.0.1:{self.port}"

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = int(self._server.sockets[0].getsockname()[1])
        log.info("sandbox.proxy_started", port=self.port, allow=len(self._allow))
        return self.port

    async def start_pipe(self, container_sid: str) -> str:
        """Also listen on a fresh named pipe only `container_sid` (and the core) may open.

        For the Windows AppContainer backend, whose child may not be able to reach a loopback TCP
        port of the host. Connections arriving here get exactly the same `CONNECT` handling and
        policy as TCP ones. Returns the pipe path, also kept in `socket_path`.
        """
        from nox.sandbox._winpipe import PipeListener, pipe_sddl

        listener = PipeListener(sddl=pipe_sddl(container_sid), handler=self._handle)
        self.socket_path = await listener.start()
        self._pipe = listener
        return self.socket_path

    async def start_unix(self) -> str:
        """Listen on a Unix domain socket instead of loopback TCP; returns its path.

        The Linux sandbox binds this one file into a process whose network namespace has no route
        anywhere (see `nox.sandbox.linux`). The socket sits in a fresh `0700` directory of the
        core's user, so nothing but that user - and the one sandbox it is bound into - can reach
        it; the per-proxy credentials still apply on top. `stop()` removes it.
        """
        if sys.platform == "win32":
            raise OSError("the Unix-socket egress proxy exists only for the Linux sandbox")
        folder = tempfile.mkdtemp(prefix="nox-egress-")
        path = os.path.join(folder, "egress.sock")
        try:
            self._server = await asyncio.start_unix_server(self._handle, path)
            os.chmod(path, 0o600)
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        self.socket_path = path
        self._unix_dir = folder
        log.info("sandbox.proxy_started", transport="unix", allow=len(self._allow))
        return path

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()  # nothing new while the open ones are cut
        clients = list(self._clients.items())
        for task, writer in clients:
            writer.transport.abort()
            task.cancel()
        if clients:
            await asyncio.wait([task for task, _writer in clients], timeout=_CLOSE_S)
        if self._pipe is not None:
            await self._pipe.close()
            self._pipe = None
        if self._server is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._server.wait_closed(), _CLOSE_S)
            self._server = None
        if self._unix_dir:
            shutil.rmtree(self._unix_dir, ignore_errors=True)
            self._unix_dir = ""
        self.socket_path = ""

    # -- policy --------------------------------------------------------------------------------

    def authorize(self, host: str, port: int) -> ProxyDecision:
        """The decision for one `CONNECT host:port`, without opening anything."""
        host_l = host.strip().lower().rstrip(".")
        if self._over_budget:
            return ProxyDecision(False, host_l, port, _BUDGET_USED)
        if not any(allow_entry_matches(entry, host_l, port) for entry in self._allow):
            return ProxyDecision(False, host_l, port, "not in the run's egress declaration")
        try:
            addresses = self._resolver(host_l, port)
            self._guard.check_addresses(host_l, addresses)
        except BlockedAddress as blocked:
            return ProxyDecision(False, host_l, port, blocked.reason)
        except OSError as exc:
            return ProxyDecision(False, host_l, port, f"resolution failed: {exc}")
        return ProxyDecision(True, host_l, port, "allowed by declaration and address policy")

    def authenticated(self, headers: Sequence[bytes]) -> bool:
        """Whether the request carries this proxy's credentials (always true without any)."""
        if self._expected_auth is None:
            return True
        for line in headers:
            name, _, value = line.partition(b":")
            if name.strip().lower() != b"proxy-authorization":
                continue
            scheme, _, token = value.strip().partition(b" ")
            if scheme.lower() == b"basic" and hmac.compare_digest(
                token.strip(), self._expected_auth
            ):
                return True
        return False

    # -- ceilings ------------------------------------------------------------------------------

    def _limit_reached(self, host: str, port: int, reason: str) -> None:
        log.warning("sandbox.proxy_limit", host=host, port=port, reason=reason)
        if self._audit is not None:
            self._audit(ProxyDecision(False, host, port, reason))

    def _spend(self, count: int, host: str, port: int) -> bool:
        """Count `count` bytes against the budget; False when they no longer fit."""
        if not self._over_budget and self._spent + count <= self._max_bytes:
            self._spent += count
            return True
        if not self._over_budget:
            self._over_budget = True
            self._limit_reached(host, port, _BUDGET_USED)
        return False

    # -- connection handling -------------------------------------------------------------------

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        if len(self._clients) >= self._max_connections:
            self._limit_reached("", 0, f"more than {self._max_connections} connections at once")
            await _respond(writer, 503, "Service Unavailable")
            return
        self._clients[task] = writer
        try:
            await self._serve(reader, writer)
        finally:
            del self._clients[task]

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            async with asyncio.timeout(_HEAD_TIMEOUT_S):
                request = await reader.readuntil(_CRLF)
                headers = await _read_headers(reader)
        except (
            TimeoutError,
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
            _BadRequestError,
        ):
            await _close(writer)
            return
        parts = request.decode("latin-1").strip().split()
        if len(parts) != 3:
            await _respond(writer, 400, "Bad Request")
            return
        if not self.authenticated(headers):
            log.warning("sandbox.proxy_unauthenticated")
            await _respond(
                writer,
                407,
                "Proxy Authentication Required",
                b'Proxy-Authenticate: Basic realm="nox"\r\n',
            )
            return
        method, target, version = parts
        if method.upper() == "CONNECT":
            await self._connect(target, reader, writer)
        elif self._forward_plain:
            await self._forward(method, target, version, headers, reader, writer)
        else:
            await _respond(writer, 405, "Method Not Allowed")

    async def _decide(self, host: str, port: int) -> ProxyDecision:
        decision = await asyncio.to_thread(self.authorize, host, port)
        if self._audit is not None:
            self._audit(decision)
        if not decision.allowed:
            log.warning("sandbox.proxy_denied", host=host, port=port, reason=decision.reason)
        return decision

    async def _dial(self, host: str, port: int, writer: asyncio.StreamWriter) -> StreamPair | None:
        try:
            return await asyncio.wait_for(self._open(host, port), timeout=DIAL_TIMEOUT_S)
        except (OSError, TimeoutError) as exc:
            log.warning("sandbox.proxy_upstream_failed", host=host, port=port, error=str(exc))
            await _respond(writer, 502, "Bad Gateway")
            return None

    async def _connect(
        self, target: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        host, _, port_s = target.rpartition(":")
        host = host.strip("[]")
        try:
            port = int(port_s)
        except ValueError:
            await _respond(writer, 400, "Bad Request")
            return
        if not (await self._decide(host, port)).allowed:
            await _respond(writer, 403, "Forbidden")
            return
        upstream = await self._dial(host, port, writer)
        if upstream is None:
            return
        up_reader, up_writer = upstream
        # A failed write of the 200 must not leave the upstream connection dangling.
        try:
            await _respond_open(writer, 200, "Connection Established")
        except (OSError, ConnectionError):
            await _close(writer)
            await _close(up_writer)
            return

        def spend(count: int) -> bool:
            return self._spend(count, host, port)

        cut = await _tunnel(reader, writer, up_reader, up_writer, idle_s=self._idle_s, spend=spend)
        if cut == "idle":
            self._limit_reached(host, port, f"idle for {self._idle_s:g}s")

    async def _forward(
        self,
        method: str,
        target: str,
        version: str,
        headers: list[bytes],
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        """Exactly one plain-HTTP exchange in absolute form (`GET http://host/path`)."""
        url = urlsplit(target)
        try:
            if url.scheme.lower() != "http" or not url.hostname:
                raise _BadRequestError("not an absolute http URL")
            port = url.port or 80
            body = await _read_body(headers, reader)
        except (ValueError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            await _respond(writer, 400, "Bad Request")
            return
        host = url.hostname
        if not (await self._decide(host, port)).allowed:
            await _respond(writer, 403, "Forbidden")
            return
        upstream = await self._dial(host, port, writer)
        if upstream is None:
            return
        up_reader, up_writer = upstream
        path = (url.path or "/") + (f"?{url.query}" if url.query else "")
        kept = [h for h in headers if h.split(b":", 1)[0].strip().lower() not in _HOP_HEADERS]
        head = f"{method} {path} {version}\r\n".encode("latin-1") + b"".join(kept)
        if body or method.upper() in ("POST", "PUT", "PATCH"):
            head += f"Content-Length: {len(body)}\r\n".encode("latin-1")
        head += b"Connection: close\r\n\r\n"

        def spend(count: int) -> bool:
            return self._spend(count, host, port)

        try:
            if not spend(len(head) + len(body)):
                raise _OverBudgetError
            up_writer.write(head + body)
            await asyncio.wait_for(up_writer.drain(), _IDLE_S)
            await _relay_one_response(
                up_reader, writer, head_only=method.upper() == "HEAD", spend=spend
            )
        except _OverBudgetError:
            writer.transport.abort()  # a cut answer must not look like a complete one
        except (OSError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            with contextlib.suppress(Exception):
                await _respond(writer, 502, "Bad Gateway")
        finally:
            await _close(up_writer)
            await _close(writer)

    async def _open_upstream(self, host: str, port: int) -> StreamPair:
        # Dial a vetted address, never the name: the resolution that is judged here is the one
        # that is dialed, so a rebind between check and connect has nothing to race.
        addresses = await asyncio.to_thread(self._resolver, host, port)
        self._guard.check_addresses(host, addresses)
        # One after the other, each with its share of the time, so a silent one cannot use it all.
        share = DIAL_TIMEOUT_S / len(addresses)
        for address in addresses[:-1]:
            try:
                return await asyncio.wait_for(asyncio.open_connection(str(address), port), share)
            except (OSError, TimeoutError) as exc:
                log.debug("sandbox.proxy_address_failed", host=host, error=type(exc).__name__)
        return await asyncio.open_connection(str(addresses[-1]), port)


async def _read_headers(reader: asyncio.StreamReader) -> list[bytes]:
    headers: list[bytes] = []
    while True:
        line = await asyncio.wait_for(reader.readuntil(_CRLF), timeout=10.0)
        if line == _CRLF:
            return headers
        headers.append(line)
        if len(headers) > _MAX_HEADER_LINES:
            raise _BadRequestError("too many header lines")


def _header(headers: Sequence[bytes], name: bytes) -> list[bytes]:
    return [
        line.partition(b":")[2].strip()
        for line in headers
        if line.partition(b":")[0].strip().lower() == name
    ]


async def _read_body(headers: Sequence[bytes], reader: asyncio.StreamReader) -> bytes:
    """The complete request body - and nothing after it. Ambiguous framing is refused."""
    lengths = _header(headers, b"content-length")
    codings = _header(headers, b"transfer-encoding")
    if codings and lengths:
        raise _BadRequestError("both Content-Length and Transfer-Encoding")
    if codings:
        if len(codings) != 1 or codings[0].lower() != b"chunked":
            raise _BadRequestError("unsupported transfer coding")
        return await _read_chunked(reader)
    if not lengths:
        return b""
    if len(set(lengths)) != 1 or not lengths[0].isdigit():
        raise _BadRequestError("bad Content-Length")
    size = int(lengths[0])
    if size > MAX_BODY_BYTES:
        raise _BadRequestError("request body too large")
    return await asyncio.wait_for(reader.readexactly(size), timeout=_IDLE_S)


async def _read_chunked(reader: asyncio.StreamReader) -> bytes:
    body = bytearray()
    while True:
        line = await asyncio.wait_for(reader.readuntil(_CRLF), timeout=_IDLE_S)
        size_text = line.split(b";", 1)[0].strip()
        try:
            size = int(size_text, 16)
        except ValueError as exc:
            raise _BadRequestError("bad chunk size") from exc
        if size == 0:
            await _read_headers(reader)  # trailers, discarded
            return bytes(body)
        if len(body) + size > MAX_BODY_BYTES:
            raise _BadRequestError("request body too large")
        body += await asyncio.wait_for(reader.readexactly(size), timeout=_IDLE_S)
        if await reader.readexactly(2) != _CRLF:
            raise _BadRequestError("bad chunk terminator")


async def _relay_one_response(
    up_reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    *,
    head_only: bool,
    spend: Callable[[int], bool],
) -> None:
    """Relay one response, rewritten to `Connection: close`, then stop."""
    status = await asyncio.wait_for(up_reader.readuntil(_CRLF), timeout=_IDLE_S)
    headers = await _read_headers(up_reader)
    kept = [h for h in headers if h.partition(b":")[0].strip().lower() not in _RESPONSE_HOP_HEADERS]
    head = status + b"".join(kept) + b"Connection: close\r\n\r\n"
    if not spend(len(head)):
        raise _OverBudgetError
    writer.write(head)
    await asyncio.wait_for(writer.drain(), _IDLE_S)
    if head_only:
        return
    lengths = _header(headers, b"content-length")
    chunked = any(c.lower().endswith(b"chunked") for c in _header(headers, b"transfer-encoding"))
    remaining = int(lengths[0]) if lengths and lengths[0].isdigit() and not chunked else None
    while remaining is None or remaining > 0:
        want = 65536 if remaining is None else min(65536, remaining)
        chunk = await asyncio.wait_for(up_reader.read(want), timeout=_IDLE_S)
        if not chunk:
            return
        if not spend(len(chunk)):
            raise _OverBudgetError
        writer.write(chunk)
        await asyncio.wait_for(writer.drain(), _IDLE_S)
        if remaining is not None:
            remaining -= len(chunk)


async def _respond(writer: asyncio.StreamWriter, code: int, text: str, extra: bytes = b"") -> None:
    with contextlib.suppress(Exception):
        writer.write(
            f"HTTP/1.1 {code} {text}\r\n".encode("latin-1")
            + extra
            + b"Content-Length: 0\r\nConnection: close\r\n\r\n"
        )
        await writer.drain()
    await _close(writer)


async def _respond_open(writer: asyncio.StreamWriter, code: int, text: str) -> None:
    writer.write(f"HTTP/1.1 {code} {text}\r\n\r\n".encode("latin-1"))
    await writer.drain()


async def _close(writer: asyncio.StreamWriter) -> None:
    with contextlib.suppress(Exception):
        writer.close()
        try:
            await asyncio.wait_for(writer.wait_closed(), _CLOSE_S)
        except TimeoutError:  # the other side does not take what is left
            writer.transport.abort()


async def _tunnel(
    c_reader: asyncio.StreamReader,
    c_writer: asyncio.StreamWriter,
    u_reader: asyncio.StreamReader,
    u_writer: asyncio.StreamWriter,
    *,
    idle_s: float,
    spend: Callable[[int], bool],
) -> str:
    """Bytes both ways - only ever for a vetted `CONNECT` (an opaque, usually TLS, stream).

    Returns why the tunnel was cut ("idle", "budget"), or "" when both sides ended it.
    """
    loop = asyncio.get_running_loop()
    moved = loop.time()
    cut = ""

    async def pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
        nonlocal moved, cut
        with contextlib.suppress(Exception):
            while True:
                chunk = await src.read(65536)
                if not chunk:
                    break
                if not spend(len(chunk)):
                    cut = "budget"
                    return
                moved = loop.time()
                dst.write(chunk)
                await dst.drain()  # a side that stops reading stops the clock being reset
                moved = loop.time()
        with contextlib.suppress(Exception):
            dst.write_eof()

    pending = {
        asyncio.create_task(pipe(c_reader, u_writer)),
        asyncio.create_task(pipe(u_reader, c_writer)),
    }
    finished = False
    try:
        while pending and not cut:
            _done, pending = await asyncio.wait(
                pending,
                timeout=max(moved + idle_s - loop.time(), 0.01),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if pending and not cut and loop.time() - moved >= idle_s:
                cut = "idle"
        finished = not cut
    finally:
        for task in pending:
            task.cancel()
        if not finished:  # cut or cancelled: nothing buffered is waited for
            c_writer.transport.abort()
            u_writer.transport.abort()
    await asyncio.gather(*pending, return_exceptions=True)
    await _close(c_writer)
    await _close(u_writer)
    return cut
