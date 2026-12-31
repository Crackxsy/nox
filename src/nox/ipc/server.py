"""`IpcHub`: the core's loopback WebSocket hub.

It implements the handshake - the first frame must be `ipc.auth` within three seconds, else the
connection is closed with a policy violation - role-scoped request dispatch through a
`RequestRegistry`, `ipc.ping` and `ipc.subscribe`, stream frames, a per-client token-bucket rate
limit, a 1 MiB frame limit, event fan-out from the injected event bus with per-role redaction, and
outbound requests to connected workers.

The hub never forwards a raw frame from one client to another: everything a client sees is either
its own answer or an event the core published.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import re
import time
import uuid
import weakref
from collections.abc import Callable, Coroutine, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cached_property
from http import HTTPStatus
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError, field_validator
from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Request, Response

import nox
from nox.core.config import IpcConfig
from nox.core.events import E, Event, EventBus
from nox.core.globbing import name_matches, name_matches_any
from nox.ipc import event_views, pet_view
from nox.ipc._log import get_logger
from nox.ipc.dispatch import RequestContext, RequestRegistry, client_context, service_patterns
from nox.ipc.errors import (
    CORE_SOURCE,
    ERR_AUTH_DENIED,
    ERR_INTERNAL,
    ERR_PERMISSION,
    ERR_RATE_LIMITED,
    ERR_TIMEOUT,
    ERR_UNAVAILABLE,
    ERR_VALIDATION,
    IpcError,
)
from nox.ipc.protocol import (
    CANCELLABLE_REQUESTS,
    NAME_AUTH,
    NAME_ERROR,
    NAME_PING,
    NAME_PONG,
    NAME_SUBSCRIBE,
    SCHEMA_VERSION,
    STREAM_PAYLOAD_MODELS,
    AuthRequest,
    AuthResponse,
    Envelope,
    ErrorPayload,
    Kind,
    Source,
)
from nox.ipc.roles import is_owner_role
from nox.ipc.tokens import PLUGIN_ID_PREFIX, TokenStore, constant_time_equals, generate_token
from nox.security.access import ClientContext
from nox.security.namespaces import plugin_may_emit

log = get_logger(__name__)

RUNTIME_INFO_FILE = "ipc.json"
WS_PATH = "/ws"
DEFAULT_SUBSCRIPTIONS: tuple[str, ...] = ("system.*",)

#: The network listener (`nox.lan.app`) bridges a paired device's WebSocket in to this loopback hub
#: and marks the connection with this header, carrying a secret that exists only inside this
#: process for this start. A marked connection may only authenticate as a paired device, and a
#: paired device may only come in marked (`TokenStore.authenticate`). The peer header carries the
#: device's own address for the logs; it is believed only next to a valid secret.
LAN_BRIDGE_HEADER = "X-Nox-Lan-Bridge"
LAN_PEER_HEADER = "X-Nox-Lan-Peer"

CLOSE_POLICY_VIOLATION = 1008
#: A paired device signed itself out: its dashboard says "signed out", not "removed".
CLOSE_SIGNED_OUT = 4001
CLOSE_GOING_AWAY = 1001
#: How often open overlay connections are noted as use of their credential.
OVERLAY_NOTE_S = 3600.0

#: Requests the in-flight cap never refuses: stopping, muting and answering a permission prompt
#: (which is what lets waiting requests finish).
_NEVER_BUSY: frozenset[str] = frozenset(
    {
        NAME_PING,
        "privacy.set",
        "security.kill",
        "security.panic",
        "security.permission.reply",
        "voice.mute",
    }
)
#: A worker's "stop" events: never dropped and never queued behind its other events.
_URGENT_EVENTS: frozenset[str] = frozenset({E.VOICE_KILL_PHRASE, E.VOICE_STOP_PHRASE})
#: The roles that publish events, and so get an event budget of their own.
_PUBLISHER_ROLES: frozenset[str] = frozenset({"worker", "plugin"})

#: Outbound event filtering: (pattern, the roles that must NOT receive it).
#:
#: `plugin` is on every one of these lists. A plugin's `state.get` is carefully filtered to a
#: public subtree, and letting the same plugin subscribe to `voice.transcript_*` would have handed
#: it the raw speech that subtree exists to keep away from it. Raw chat text is blocked for the
#: same reason: the separation between the private and the stream channel is enforced here, not
#: only inside the plugin that produces it.
REDACTED_FROM: tuple[tuple[str, frozenset[str]], ...] = (
    ("voice.transcript_*", frozenset({"pet", "overlay", "remote", "plugin"})),
    # Why the microphone failed, in the words of the audio stack: a diagnostic for the user's own
    # dashboard, not for a stream page, a phone bridge or a plugin.
    ("voice.capture_notice", frozenset({"pet", "overlay", "remote", "plugin"})),
    ("ai.response_*", frozenset({"pet", "overlay", "remote", "plugin"})),
    ("memory.*", frozenset({"pet", "overlay", "remote", "plugin"})),
    ("chat.*", frozenset({"pet", "overlay", "remote", "plugin"})),
    ("twitch.chat_message", frozenset({"pet", "overlay", "remote"})),
)
# (pattern, the only roles that may receive it)
RESTRICTED_TO: tuple[tuple[str, frozenset[str]], ...] = (
    ("security.audit", frozenset({"dashboard", "shell", "device"})),
    # ~30 a second while Nox speaks and only of use to a mouth: the pet and the overlay.
    ("tts.level", frozenset({"pet", "overlay"})),
    # The words Nox is saying, as a caption, and only when the user switched captions on
    # (`pet.subtitles`): for the user's own desktop pet alone. Not for the stream overlay, a
    # plugin, a phone or a dashboard; `nox.ipc.pet_view` is the second lock.
    ("subtitle.*", frozenset({"pet"})),
)


#: The only events the stream overlay may receive: what the pet page needs to animate, nothing
#: more. Its credential sits in an OBS scene file, so it is treated as the least trusted client.
OVERLAY_EVENTS: tuple[str, ...] = (
    "pet.*",
    "privacy.*",
    "system.*",
    "tts.*",
    "voice.*",
    "state.changed",
    "settings.changed",
)


#: Every role, and whether it may receive events at all. "filtered": yes, subject to the tables
#: above; "none": nothing, not even `system.*`, and `ipc.subscribe` is refused. A role missing here
#: receives nothing (fail closed); `tests/unit/ipc/test_role_tables.py` makes every role explicit.
EVENT_POLICY: Mapping[str, str] = {
    "core": "filtered",
    "shell": "filtered",
    "worker": "filtered",
    "plugin": "filtered",
    "pet": "filtered",
    "dashboard": "filtered",
    "supervisor": "filtered",
    "remote": "filtered",
    # The stream overlay: only `OVERLAY_EVENTS` (see `role_may_see`).
    "overlay": "filtered",
    # A paired device in the home network (`nox.lan`) is a dashboard: the filtered stream, with
    # `security.audit` named for it in RESTRICTED_TO.
    "device": "filtered",
    # The MCP bridge forwards tool calls and needs no event at all; chat, transcripts and memory
    # must never reach a process a language model drives.
    "mcp": "none",
    # `nox node` never reaches the hub, and no event - chat, transcripts, memory - may reach it.
    "node": "none",
}


def role_receives_events(role: str) -> bool:
    return EVENT_POLICY.get(role) == "filtered"


def role_may_see(role: str, name: str) -> bool:
    """Whether an event named `name` may be delivered to a client in `role`."""
    if not role_receives_events(role):
        return False
    if role == "overlay" and not name_matches_any(name, OVERLAY_EVENTS):
        return False
    for pattern, blocked in REDACTED_FROM:
        if role in blocked and name_matches(name, pattern):
            return False
    for pattern, allowed in RESTRICTED_TO:
        if role not in allowed and name_matches(name, pattern):
            return False
    return True


_VERSION_RE = re.compile(r"^\s*v?(\d+)")


def major_version(version: str) -> int | None:
    m = _VERSION_RE.match(version)
    return int(m.group(1)) if m else None


# ---- settings -----------------------------------------------------------------------------------


class HubSettings(BaseModel):
    host: str = "127.0.0.1"
    port: int = Field(default=47800, ge=0, le=65535)
    port_attempts: int = Field(default=6, ge=1, description="port and the next N-1 ports are tried")
    auth_timeout_s: float = 3.0
    max_frame_bytes: int = 1024 * 1024
    rate_per_s: float = 50.0
    rate_burst: int = 200
    send_queue_size: int = 1000
    #: Inbound events one client may have in flight. Bounded for the same reason the outbound
    #: queue is: a client inside its rate limit could otherwise grow this without limit.
    event_queue_size: int = 1000
    request_timeout_s: float = 10.0
    #: Events of a worker or plugin beyond this budget are dropped; only a flood that goes on
    #: for several bursts ends the connection.
    event_rate_per_s: float = 200.0
    event_rate_burst: int = 400
    max_inflight_requests: int = Field(default=64, ge=1)
    #: A voice worker's stop events have a budget of their own, and so many run at once; further
    #: ones are followed up when one has finished.
    urgent_rate_per_s: float = 2.0
    urgent_rate_burst: int = 20
    max_urgent_inflight: int = Field(default=4, ge=1)
    #: Connections that have not authenticated yet; the oldest gives way to a new one.
    max_pending_auth: int = Field(default=32, ge=1)
    core_version: str = nox.__version__

    @field_validator("host")
    @classmethod
    def _loopback_only(cls, value: str) -> str:
        if value == "localhost":
            return value
        try:
            addr = ipaddress.ip_address(value)
        except ValueError as exc:
            raise ValueError(f"ipc.host must be a loopback address, got {value!r}") from exc
        if not addr.is_loopback:
            raise ValueError(f"ipc.host must be a loopback address, got {value!r}")
        return value

    @classmethod
    def from_config(cls, ipc: IpcConfig, **overrides: Any) -> HubSettings:
        """Build from the typed `ipc` section of `NoxConfig`."""
        return cls(host=ipc.host, port=ipc.port, **overrides)


class SubscribeRequest(BaseModel):
    patterns: list[str] = Field(default_factory=list, max_length=64)

    @field_validator("patterns")
    @classmethod
    def _sane(cls, value: list[str]) -> list[str]:
        for p in value:
            if not p or len(p) > 96 or not re.fullmatch(r"[a-z0-9_*.]+", p):
                raise ValueError(f"invalid subscription pattern {p!r}")
        return value


class ClientInfo(BaseModel):
    client_id: str
    role: str
    session_id: str
    connected_at: datetime
    subscriptions: list[str]
    services: list[str]


# ---- helpers ------------------------------------------------------------------------------------


class TokenBucket:
    def __init__(
        self, rate: float, burst: int, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._rate = rate
        self._burst = float(burst)
        self._tokens = float(burst)
        self._clock = clock
        self._last = clock()

    def allow(self) -> bool:
        now = self._clock()
        self._tokens = min(self._burst, self._tokens + (now - self._last) * self._rate)
        self._last = now
        if self._tokens >= 1.0:
            self._tokens -= 1.0
            return True
        return False


_AUTHORITY_RE = re.compile(r"(\[[0-9a-f:]+\]|[a-z0-9.-]+)(?::([0-9]{1,5}))?")


def loopback_authority(value: str) -> tuple[str, int | None] | None:
    """`host[:port]` naming this machine's loopback -> (host, port); anything else -> None.

    A browser sends the name it was given, so requiring `localhost` or a loopback address turns
    away a foreign domain that was pointed at this machine.
    """
    match = _AUTHORITY_RE.fullmatch(value.strip().lower())
    if match is None:
        return None
    host, port = match.group(1), match.group(2)
    if host != "localhost":
        try:
            if not ipaddress.ip_address(host.strip("[]")).is_loopback:
                return None
        except ValueError:
            return None
    return host, None if port is None else int(port)


def loopback_origin(origin: str) -> bool:
    """Whether a browser's `Origin` is a page served by this machine."""
    scheme, separator, authority = origin.partition("://")
    return (
        bool(separator)
        and scheme.lower() in ("http", "https")
        and loopback_authority(authority) is not None
    )


class FrameError(Exception):
    def __init__(self, code: str, message: str, corr: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.corr = corr


def parse_frame(raw: str | bytes) -> Envelope:
    """Text JSON -> Envelope. Raises FrameError(validation.failed) for anything else."""
    if isinstance(raw, bytes):
        raise FrameError(ERR_VALIDATION, "binary frames are not accepted")
    try:
        data = json.loads(raw)
    except ValueError:
        raise FrameError(ERR_VALIDATION, "frame is not valid JSON") from None
    corr = data.get("id") if isinstance(data, dict) and isinstance(data.get("id"), str) else None
    try:
        env = Envelope.model_validate(data)
    except ValidationError as exc:
        raise FrameError(
            ERR_VALIDATION, f"invalid envelope: {exc.error_count()} error(s)", corr
        ) from None
    if env.v != SCHEMA_VERSION:
        raise FrameError(ERR_VALIDATION, f"unsupported schema version {env.v}", env.id)
    return env


def error_envelope(
    code: str,
    message: str,
    *,
    corr: str | None,
    details: dict[str, Any] | None = None,
    retryable: bool = False,
) -> Envelope:
    payload = ErrorPayload(code=code, message=message, details=details or {}, retryable=retryable)
    return Envelope(
        kind=Kind.ERROR,
        name=NAME_ERROR,
        corr=corr,
        src=CORE_SOURCE,
        payload=payload.model_dump(mode="json"),
    )


def _validate_stream_payload(name: str, payload: Mapping[str, Any]) -> None:
    """Validate one STREAM frame body against `STREAM_PAYLOAD_MODELS` when `name` is registered
    An unregistered name passes through unchanged - a worker's own progress frames, say.
    """
    model = STREAM_PAYLOAD_MODELS.get(name)
    if model is None:
        return
    try:
        model.model_validate(payload)
    except ValidationError as exc:
        raise IpcError(
            ERR_VALIDATION,
            f"invalid stream payload for {name!r}",
            details={"errors": exc.error_count()},
        ) from None


def read_runtime_info(runtime_dir: Path) -> dict[str, Any]:
    path = runtime_dir / RUNTIME_INFO_FILE
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def write_runtime_info(runtime_dir: Path, **fields: Any) -> Path:
    """Merge `fields` into `<runtime>/ipc.json` (ws_port from the hub, http_port from HTTP)."""
    runtime_dir.mkdir(parents=True, exist_ok=True)
    data = read_runtime_info(runtime_dir)
    data.update(fields)
    data["updated_at"] = datetime.now(UTC).isoformat()
    path = runtime_dir / RUNTIME_INFO_FILE
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return path


# ---- client session -----------------------------------------------------------------------------


@dataclass
class ClientSession:
    session_id: str
    source: Source
    conn: ServerConnection
    bucket: TokenBucket
    queue: asyncio.Queue[str | None]
    connected_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    subscriptions: list[str] = field(default_factory=lambda: list(DEFAULT_SUBSCRIPTIONS))
    services: set[str] = field(default_factory=set)
    #: A plugin's events: the exact names its manifest declares.
    emits: set[str] = field(default_factory=set)
    pending: dict[str, asyncio.Future[Envelope]] = field(default_factory=dict)
    #: Requests the core gave up on that the client has not answered yet: still being worked on.
    abandoned: dict[str, asyncio.Future[None]] = field(default_factory=dict)
    urgent_bucket: TokenBucket = field(default_factory=lambda: TokenBucket(2.0, 20))
    event_bucket: TokenBucket = field(default_factory=lambda: TokenBucket(200.0, 400))
    #: Charged for every dropped event; empty means the flood does not stop.
    flood_bucket: TokenBucket = field(default_factory=lambda: TokenBucket(200.0, 2000))
    stream_handlers: dict[str, Callable[[dict[str, Any]], Any]] = field(default_factory=dict)
    inflight: dict[str, str] = field(default_factory=dict)  # request id -> name (for stream frames)
    tasks: set[asyncio.Task[None]] = field(default_factory=set)
    # Inbound events are delivered in order by `_event_pump`, off the receive loop: a slow bus
    # handler must never stop this connection's requests/responses (heartbeats, tts.finished)
    # from being read (2026-09-15 worker deadlock).
    events: asyncio.Queue[Envelope] = field(default_factory=asyncio.Queue)
    event_pump: asyncio.Task[None] | None = None
    closing: bool = False
    #: Bridged in by the network listener; then `peer` is the device's own address.
    via_lan: bool = False
    peer: str = ""
    #: The paired device behind a `device` session.
    device_id: str = ""
    #: The persistent credential this connection authenticated with (overlay role only).
    credential_id: str = ""
    #: The node whose own overlay credential that was (`node:<id>`): only it gets that
    #: node's speech (`pet_view`).
    overlay_node: str = ""

    @cached_property
    def access(self) -> ClientContext:
        """Who this connection is to the access rule, built once (after `peer` is known)."""
        return client_context(self.client_id, self.role, self.peer if self.via_lan else "")

    @property
    def client_id(self) -> str:
        return self.source.id

    @property
    def role(self) -> str:
        return self.source.role

    def info(self) -> ClientInfo:
        return ClientInfo(
            client_id=self.client_id,
            role=self.role,
            session_id=self.session_id,
            connected_at=self.connected_at,
            subscriptions=list(self.subscriptions),
            services=sorted(self.services),
        )


# ---- hub ----------------------------------------------------------------------------------------


class IpcHub:
    """The core's WebSocket hub. Construct, `await start()`, `await stop()`."""

    def __init__(
        self,
        settings: HubSettings,
        tokens: TokenStore,
        registry: RequestRegistry,
        bus: EventBus,
        runtime_dir: Path,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings
        self._tokens = tokens
        self._registry = registry
        self._bus = bus
        self._runtime_dir = runtime_dir
        self._clock = clock
        self._server: Server | None = None
        self._port: int | None = None
        self._clients: dict[str, ClientSession] = {}
        #: What a `plugin` client may subscribe to beyond `system.*`: its manifest's
        #: `events.listens` plus the fixed security/privacy defaults - set by the PluginManager.
        #: Unset, a plugin gets the defaults only (fail closed).
        self.plugin_subscriptions: Callable[[str], Iterable[str]] | None = None
        self._unsubscribe: Callable[[], None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        #: Hub-owned background tasks. A task nobody holds a reference to can be garbage-collected
        #: mid-flight, and its exception is then never retrieved.
        self._tasks: set[asyncio.Task[None]] = set()
        self._overlay_noter: asyncio.Task[None] | None = None
        self._lan_secret = generate_token()
        #: Connections still to authenticate, oldest first.
        self._pending_auth: dict[ServerConnection, None] = {}
        #: Urgent events per (session, name): how many are being published, and the latest one
        #: that arrived while no more could start.
        self._urgent_running: dict[tuple[str, str], int] = {}
        self._urgent_waiting: dict[tuple[str, str], Envelope] = {}
        #: Per log event: (budget, lines left out since the last one written).
        self._log_budgets: dict[str, tuple[TokenBucket, int]] = {}
        #: Connections the network listener bridged in -> the device's address. Weak references:
        #: a connection whose handshake died never stays behind, and a recycled `id()` can never
        #: make a later local connection look bridged.
        self._lan_peers: weakref.WeakKeyDictionary[ServerConnection, str] = (
            weakref.WeakKeyDictionary()
        )
        #: The current privacy mode ("private", "offline", ...); the core sets it. The stream
        #: overlay is told nothing but the mode itself while it is private or offline.
        self.privacy_mode: Callable[[], str] = lambda: ""

    # -- lifecycle ------------------------------------------------------------------------------

    @property
    def settings(self) -> HubSettings:
        return self._settings

    @property
    def port(self) -> int:
        if self._port is None:
            raise RuntimeError("hub not started")
        return self._port

    @property
    def url(self) -> str:
        return f"ws://{self._settings.host}:{self.port}{WS_PATH}"

    @property
    def lan_bridge_secret(self) -> str:
        """For the in-process network listener only; never written anywhere."""
        return self._lan_secret

    @property
    def runtime_dir(self) -> Path:
        return self._runtime_dir

    @property
    def registry(self) -> RequestRegistry:
        return self._registry

    async def start(self) -> None:
        if self._server is not None:
            raise RuntimeError("hub already started")
        self._loop = asyncio.get_running_loop()
        s = self._settings
        candidates = [0] if s.port == 0 else list(range(s.port, s.port + s.port_attempts))
        # The library logs every rejected and every opened connection at INFO.
        library_log = logging.getLogger(f"{__name__}.websockets")
        library_log.setLevel(logging.WARNING)
        last_error: OSError | None = None
        for port in candidates:
            try:
                self._server = await serve(
                    self._serve_connection,
                    s.host,
                    port,
                    process_request=self._process_request,
                    max_size=s.max_frame_bytes,
                    compression=None,
                    open_timeout=s.auth_timeout_s,
                    ping_interval=20,
                    ping_timeout=20,
                    close_timeout=2,
                    logger=library_log,
                )
            except OSError as exc:
                last_error = exc
                log.warning("ipc_port_busy", port=port, error=str(exc))
                continue
            break
        if self._server is None:
            raise OSError(f"no free IPC port in {candidates[0]}..{candidates[-1]}") from last_error
        sock = next(iter(self._server.sockets))
        self._port = int(sock.getsockname()[1])
        write_runtime_info(
            self._runtime_dir,
            host=s.host,
            ws_port=self._port,
            ws_url=self.url,
            schema_version=SCHEMA_VERSION,
            core_version=s.core_version,
            pid=os.getpid(),
        )
        self._unsubscribe = self._bus.subscribe("**", self._on_bus_event)
        if self._tokens.overlay is not None:
            self._overlay_noter = asyncio.create_task(self._note_overlay_use())
        log.info("ipc_hub_started", url=self.url)

    async def stop(self) -> None:
        if self._server is None:
            return
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        if self._overlay_noter is not None:
            self._overlay_noter.cancel()
            await asyncio.gather(self._overlay_noter, return_exceptions=True)
            self._overlay_noter = None
        for client in list(self._clients.values()):
            await self._close_client(client, CLOSE_GOING_AWAY, "core stopping")
        server, self._server = self._server, None
        server.close()
        await server.wait_closed()
        (self._runtime_dir / RUNTIME_INFO_FILE).unlink(missing_ok=True)
        self._port = None
        log.info("ipc_hub_stopped")

    # -- public API for the core ------------------------------------------------------------

    def clients(self) -> list[ClientInfo]:
        return [c.info() for c in self._clients.values()]

    def find_client(self, client_id: str) -> ClientInfo | None:
        c = self._find(client_id)
        return c.info() if c else None

    def declare_services(self, client_id: str, services: Iterable[str]) -> None:
        """Grant a worker/plugin its service namespaces (called by the worker.register handler)."""
        c = self._find(client_id)
        if c is None:
            raise IpcError(ERR_UNAVAILABLE, f"client {client_id!r} is not connected")
        c.services.update(services)

    def declare_events(self, client_id: str, names: Iterable[str]) -> None:
        """Set the event names a plugin may publish (called on `plugin.register`)."""
        c = self._find(client_id)
        if c is None:
            raise IpcError(ERR_UNAVAILABLE, f"client {client_id!r} is not connected")
        c.emits = set(names)

    async def stream(
        self,
        client_id: str,
        corr: str,
        payload: dict[str, Any],
        done: bool = False,
        *,
        name: str | None = None,
    ) -> None:
        """Send a stream frame for request `corr` to `client_id`; the last one carries done=true."""
        c = self._find(client_id)
        if c is None:
            raise IpcError(ERR_UNAVAILABLE, f"client {client_id!r} is not connected")
        frame_name = name or c.inflight.get(corr) or "ipc.stream"
        _validate_stream_payload(frame_name, payload)
        body = dict(payload)
        body["done"] = done
        self._enqueue(
            c, Envelope(kind=Kind.STREAM, name=frame_name, corr=corr, src=CORE_SOURCE, payload=body)
        )

    async def request(
        self,
        client_id: str,
        name: str,
        payload: Mapping[str, Any] | None = None,
        *,
        timeout: float | None = None,
        on_stream: Callable[[dict[str, Any]], Any] | None = None,
    ) -> dict[str, Any]:
        """Send a request to a connected worker/plugin and return its response payload."""
        c = self._find(client_id)
        if c is None:
            raise IpcError(
                ERR_UNAVAILABLE, f"client {client_id!r} is not connected", retryable=True
            )
        env = Envelope(kind=Kind.REQUEST, name=name, src=CORE_SOURCE, payload=dict(payload or {}))
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Envelope] = loop.create_future()
        c.pending[env.id] = fut
        if on_stream is not None:
            c.stream_handlers[env.id] = on_stream
        try:
            self._enqueue(c, env)
            reply = await asyncio.wait_for(fut, timeout or self._settings.request_timeout_s)
        except TimeoutError:
            self._abandon(c, env, fut)
            raise IpcError(
                ERR_TIMEOUT, f"{name} to {client_id} timed out", retryable=True
            ) from None
        except asyncio.CancelledError:
            self._abandon(c, env, fut)
            raise
        finally:
            c.pending.pop(env.id, None)
            c.stream_handlers.pop(env.id, None)
        if reply.kind is Kind.ERROR:
            raise IpcError.from_payload(reply.payload)
        return reply.payload

    def _abandon(self, c: ClientSession, env: Envelope, fut: asyncio.Future[Envelope]) -> None:
        """Nobody waits for `env` any more: tell the client to stop working on it. Never waits
        for the client, so one that goes on regardless holds nothing up."""
        answered = env.id not in c.pending or (fut.done() and not fut.cancelled())
        if env.name not in CANCELLABLE_REQUESTS or answered or c.closing:
            return
        c.abandoned[env.id] = asyncio.get_running_loop().create_future()
        self._enqueue(c, Envelope(kind=Kind.CANCEL, name=env.name, corr=env.id, src=CORE_SOURCE))

    async def wait_abandoned(self, client_id: str) -> None:
        """Return once `client_id` works on no request the core gave up on: each was answered, or
        the connection ended. The caller bounds the wait."""
        while waiting := [
            ended
            for c in self._clients.values()
            if c.client_id == client_id
            for ended in c.abandoned.values()
        ]:
            await asyncio.wait(waiting)

    async def disconnect(self, client_id: str, reason: str = "disconnected by core") -> None:
        c = self._find(client_id)
        if c is not None:
            await self._close_client(c, CLOSE_POLICY_VIOLATION, reason)

    async def disconnect_device(
        self, device_id: str, reason: str = "device removed", *, code: int = CLOSE_POLICY_VIOLATION
    ) -> int:
        """Close every session of a paired device (all its tabs) at once; returns how many."""
        sessions = [c for c in self._clients.values() if c.device_id == device_id and not c.closing]
        for c in sessions:
            await self._close_client(c, code, reason)
        return len(sessions)

    async def disconnect_credential(
        self, credential_ids: Iterable[str], reason: str = "credential revoked"
    ) -> int:
        """Close every connection that authenticated with one of these persistent credentials -
        a revoked overlay must stop receiving events now, not at its next reconnect."""
        wanted = set(credential_ids)
        doomed = [c for c in self._clients.values() if c.credential_id in wanted and not c.closing]
        for c in doomed:
            await self._close_client(c, CLOSE_POLICY_VIOLATION, reason)
        return len(doomed)

    async def _note_overlay_use(self) -> None:
        """A connection that stays open is use: its credential must not run out meanwhile."""
        while True:
            await asyncio.sleep(OVERLAY_NOTE_S)
            self._note_in_use(self._clients.values())

    def _note_in_use(self, clients: Iterable[ClientSession]) -> None:
        store = self._tokens.overlay
        if store is not None:
            store.note_in_use([c.credential_id for c in clients if c.credential_id])

    # -- connection handling ---------------------------------------------------------------------

    def _find(self, client_id: str) -> ClientSession | None:
        found = [c for c in self._clients.values() if c.client_id == client_id and not c.closing]
        if not found:
            return None
        return max(found, key=lambda c: c.connected_at)

    def _process_request(self, conn: ServerConnection, request: Request) -> Response | None:
        hosts = request.headers.get_all("Host")
        origins = request.headers.get_all("Origin")
        if len(hosts) != 1 or loopback_authority(hosts[0]) is None:
            self._warn_limited("ipc_host_refused", peer=_peer(conn))
            return conn.respond(HTTPStatus.FORBIDDEN, "forbidden\n")
        # Programs send no Origin; a browser always does, and only this machine's pages may in.
        if origins and (len(origins) != 1 or not loopback_origin(origins[0])):
            self._warn_limited("ipc_origin_refused", peer=_peer(conn))
            return conn.respond(HTTPStatus.FORBIDDEN, "forbidden\n")
        path = request.path.split("?", 1)[0]
        if path != WS_PATH:
            return conn.respond(HTTPStatus.NOT_FOUND, "not found\n")
        marker = request.headers.get(LAN_BRIDGE_HEADER)
        if marker is not None:
            if not constant_time_equals(marker, self._lan_secret):
                self._warn_limited("ipc_lan_marker_invalid", peer=_peer(conn))
                return conn.respond(HTTPStatus.FORBIDDEN, "forbidden\n")
            self._lan_peers[conn] = request.headers.get(LAN_PEER_HEADER, "")[:64]
        return None

    def _warn_limited(self, event: str, **fields: Any) -> None:
        """A warning anyone on this machine can provoke: a few, then one every few seconds."""
        budget, skipped = self._log_budgets.get(event) or (TokenBucket(0.2, 10, self._clock), 0)
        if not budget.allow():
            self._log_budgets[event] = (budget, skipped + 1)
            return
        self._log_budgets[event] = (budget, 0)
        log.warning(event, **fields, **({"suppressed": skipped} if skipped else {}))

    def _admit_pending(self, conn: ServerConnection) -> None:
        self._pending_auth[conn] = None
        while len(self._pending_auth) > self._settings.max_pending_auth:
            oldest = next(iter(self._pending_auth))
            del self._pending_auth[oldest]
            self._warn_limited("ipc_auth_evicted")
            oldest.transport.abort()

    async def _serve_connection(self, conn: ServerConnection) -> None:
        self._admit_pending(conn)
        try:
            client = await self._handshake(conn)
        finally:
            self._pending_auth.pop(conn, None)
            lan_peer = self._lan_peers.pop(conn, None)
        if client is None:
            return
        if lan_peer is not None:
            client.peer = lan_peer
        self._clients[client.session_id] = client
        writer = asyncio.create_task(self._writer(client))
        client.event_pump = asyncio.create_task(self._event_pump(client))
        log.info(
            "ipc_client_connected",
            client=client.client_id,
            role=client.role,
            **({"via_lan": True, "peer": client.peer} if client.via_lan else {}),
        )
        await self._publish(
            E.IPC_CLIENT_CONNECTED, {"client_id": client.client_id, "role": client.role}
        )
        try:
            while True:
                try:
                    raw = await conn.recv()
                except ConnectionClosed:
                    break
                if not await self._on_frame(client, raw):
                    break
        finally:
            client.closing = True
            self._clients.pop(client.session_id, None)
            self._note_in_use([client])  # "last used" is when it went, not when it came
            for task in list(client.tasks):
                task.cancel()
            for fut in client.pending.values():
                if not fut.done():
                    fut.set_exception(
                        IpcError(ERR_UNAVAILABLE, "client disconnected", retryable=True)
                    )
            client.pending.clear()
            for ended in client.abandoned.values():
                if not ended.done():
                    ended.set_result(None)
            client.abandoned.clear()
            writer.cancel()
            pump = client.event_pump
            if pump is not None:
                pump.cancel()
            await asyncio.gather(
                writer, *([pump] if pump is not None else []), return_exceptions=True
            )
            log.info(
                "ipc_client_disconnected",
                client=client.client_id,
                role=client.role,
                code=conn.close_code,
            )
            await self._publish(
                E.IPC_CLIENT_DISCONNECTED,
                {"client_id": client.client_id, "role": client.role, "code": conn.close_code},
            )

    async def _handshake(self, conn: ServerConnection) -> ClientSession | None:
        s = self._settings
        try:
            raw = await asyncio.wait_for(conn.recv(), timeout=s.auth_timeout_s)
        except TimeoutError:
            self._warn_limited("ipc_auth_timeout", peer=_peer(conn))
            await conn.close(CLOSE_POLICY_VIOLATION, "auth timeout")
            return None
        except ConnectionClosed:
            return None
        try:
            env = parse_frame(raw)
        except FrameError as exc:
            await self._deny(conn, exc.corr, f"first frame must be {NAME_AUTH}: {exc.message}")
            return None
        if env.kind is not Kind.REQUEST or env.name != NAME_AUTH:
            await self._deny(conn, env.id, f"first frame must be request {NAME_AUTH}")
            return None
        try:
            auth = AuthRequest.model_validate(env.payload)
        except ValidationError:
            await self._deny(conn, env.id, "malformed auth payload")
            return None
        if auth.role != env.src.role or auth.id != env.src.id:
            await self._deny(conn, env.id, "auth payload and envelope source disagree")
            return None
        if auth.client_version:
            client_major = major_version(auth.client_version)
            if client_major is None or client_major != major_version(s.core_version):
                await self._deny(
                    conn, env.id, f"client version {auth.client_version} not compatible"
                )
                return None
        via_lan = conn in self._lan_peers
        decision = self._tokens.authenticate(auth.token, auth.role, auth.id, via_lan=via_lan)
        if not decision.ok:
            self._warn_limited(
                "ipc_auth_denied",
                role=auth.role,
                client=auth.id,
                reason=decision.reason,
                via_lan=via_lan,
                peer=self._lan_peers.get(conn) or _peer(conn),
            )
            await self._deny(conn, env.id, decision.reason)
            return None
        self._pending_auth.pop(conn, None)
        session_id = str(uuid.uuid4())
        client = ClientSession(
            session_id=session_id,
            source=Source(role=auth.role, id=auth.id),
            conn=conn,
            bucket=TokenBucket(s.rate_per_s, s.rate_burst, self._clock),
            event_bucket=TokenBucket(s.event_rate_per_s, s.event_rate_burst, self._clock),
            urgent_bucket=TokenBucket(s.urgent_rate_per_s, s.urgent_rate_burst, self._clock),
            flood_bucket=TokenBucket(s.event_rate_per_s, 5 * s.event_rate_burst, self._clock),
            queue=asyncio.Queue(maxsize=s.send_queue_size),
            events=asyncio.Queue(maxsize=s.event_queue_size),
            via_lan=via_lan,
            device_id=decision.device_id,
            credential_id=decision.credential_id,
            overlay_node=decision.overlay_node,
        )
        response = AuthResponse(ok=True, session_id=session_id, core_version=s.core_version)
        await conn.send(
            env.reply(NAME_AUTH, response.model_dump(mode="json"), CORE_SOURCE).model_dump_json()
        )
        return client

    async def _deny(self, conn: ServerConnection, corr: str | None, reason: str) -> None:
        try:
            await conn.send(error_envelope(ERR_AUTH_DENIED, reason, corr=corr).model_dump_json())
            await conn.close(CLOSE_POLICY_VIOLATION, "auth denied")
        except ConnectionClosed:
            pass
        return None

    async def _charge(self, client: ClientSession, bucket: TokenBucket | None = None) -> bool:
        """Take one frame from a budget of the client; ends the connection when there is none."""
        if (bucket or client.bucket).allow():
            return True
        self._warn_limited("ipc_rate_limited", client=client.client_id, role=client.role)
        await self._send_now(
            client, error_envelope(ERR_RATE_LIMITED, "rate limit exceeded", corr=None)
        )
        await self._close_client(client, CLOSE_POLICY_VIOLATION, "rate limited")
        return False

    async def _on_frame(self, client: ClientSession, raw: str | bytes) -> bool:
        """Handle one frame after auth. Returns False when the connection must end."""
        try:
            env = parse_frame(raw)
        except FrameError as exc:
            if not await self._charge(client):
                return False
            log.debug("ipc_bad_frame", client=client.client_id, reason=exc.message)
            self._enqueue(client, error_envelope(exc.code, exc.message, corr=exc.corr))
            return True
        if env.src != client.source:
            if not await self._charge(client):
                return False
            self._enqueue(
                client,
                error_envelope(
                    ERR_PERMISSION, "envelope source does not match the session", corr=env.id
                ),
            )
            return True
        if (
            env.kind is Kind.EVENT
            and env.name in _URGENT_EVENTS
            and client.role == "worker"
            and name_matches_any(env.name, service_patterns(client.services))
        ):
            if not await self._charge(client, client.urgent_bucket):
                return False
            self._start_urgent(client, env)
            return True
        if _awaited(client, env):
            pass  # what the core asked for costs the client nothing
        elif env.kind is Kind.EVENT and client.role in _PUBLISHER_ROLES:
            if not client.event_bucket.allow():
                if client.flood_bucket.allow():
                    self._warn_limited("ipc_event_dropped", client=client.client_id)
                    return True
                self._warn_limited("ipc_event_flood", client=client.client_id)
                await self._close_client(client, CLOSE_POLICY_VIOLATION, "rate limited")
                return False
        elif not await self._charge(client):
            return False
        if env.kind is Kind.REQUEST:
            if (
                len(client.tasks) >= self._settings.max_inflight_requests
                and env.name not in _NEVER_BUSY
            ):
                self._enqueue(
                    client,
                    error_envelope(
                        ERR_RATE_LIMITED,
                        "too many requests in flight",
                        corr=env.id,
                        retryable=True,
                    ),
                )
                return True
            task = asyncio.create_task(self._handle_request(client, env))
            client.tasks.add(task)
            task.add_done_callback(client.tasks.discard)
        elif env.kind in (Kind.RESPONSE, Kind.ERROR):
            corr = env.corr or ""
            ended = client.abandoned.pop(corr, None)
            if ended is not None and not ended.done():
                ended.set_result(None)
            fut = client.pending.get(corr)
            if fut is not None and not fut.done():
                fut.set_result(env)
            elif fut is not None and fut.cancelled():
                client.pending.pop(corr)  # answered before the waiter could give up on it
        elif env.kind is Kind.STREAM:
            handler = client.stream_handlers.get(env.corr or "")
            if handler is not None:
                await _maybe_await(handler(env.payload))
        elif env.kind is Kind.EVENT:
            try:
                client.events.put_nowait(env)
            except asyncio.QueueFull:
                # The same rule the outbound queue follows: a client that produces faster than the
                # core can consume is disconnected, not buffered without limit.
                log.warning("ipc_event_backlog_full", client=client.client_id, role=client.role)
                await self._close_client(client, CLOSE_POLICY_VIOLATION, "event backlog")
                return False
        return True

    def _start_urgent(self, client: ClientSession, env: Envelope) -> None:
        """Publish now, beside whatever else is running; over the cap, right after the next one."""
        key = (client.session_id, env.name)
        running = self._urgent_running.get(key, 0)
        if running >= self._settings.max_urgent_inflight:
            self._urgent_waiting[key] = env
            return
        self._urgent_running[key] = running + 1
        self._spawn(self._publish_urgent(client, env, key))

    async def _publish_urgent(
        self, client: ClientSession, env: Envelope, key: tuple[str, str]
    ) -> None:
        following: Envelope | None = env
        try:
            while following is not None:
                try:
                    await self._handle_inbound_event(client, following)
                except Exception as exc:  # noqa: BLE001 - reported like any other failed event
                    log.error(
                        "ipc_event_failed",
                        client=client.client_id,
                        name=following.name,
                        error=str(exc),
                    )
                following = self._urgent_waiting.pop(key, None)
        finally:
            self._urgent_running[key] -= 1
            if not self._urgent_running[key]:
                del self._urgent_running[key]

    async def _event_pump(self, client: ClientSession) -> None:
        while True:
            env = await client.events.get()
            try:
                await self._handle_inbound_event(client, env)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - one bad event never ends the pump
                log.error(
                    "ipc_event_failed", client=client.client_id, name=env.name, error=str(exc)
                )

    async def _handle_request(self, client: ClientSession, env: Envelope) -> None:
        """Answer exactly one request with exactly one frame, whatever happens inside it."""
        client.inflight[env.id] = env.name
        try:
            if env.name == NAME_AUTH:
                reply = error_envelope(ERR_VALIDATION, "already authenticated", corr=env.id)
            elif env.name == NAME_PING:
                reply = env.reply(
                    NAME_PONG,
                    {**env.payload, "server_ts": datetime.now(UTC).isoformat()},
                    CORE_SOURCE,
                )
            elif env.name == NAME_SUBSCRIBE:
                reply = self._subscribe(client, env)
            else:
                ctx = RequestContext(
                    client_id=client.client_id,
                    role=client.role,
                    request=env,
                    services=frozenset(client.services),
                    stream=self._stream_fn(client, env),
                    peer=client.peer if client.via_lan else "",
                    connection=client.access,
                )
                reply = await self._registry.dispatch(ctx, env)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a caller must never wait out its own timeout
            log.exception("ipc_request_crashed", client=client.client_id, name=env.name)
            reply = error_envelope(
                ERR_INTERNAL,
                f"{env.name} failed inside the hub",
                corr=env.id,
                details={"type": type(exc).__name__},
            )
        finally:
            client.inflight.pop(env.id, None)
        self._enqueue(client, reply)

    def _stream_fn(
        self, client: ClientSession, env: Envelope
    ) -> Callable[[dict[str, Any], bool], Any]:
        async def _stream(payload: dict[str, Any], done: bool = False) -> None:
            _validate_stream_payload(env.name, payload)
            body = dict(payload)
            body["done"] = done
            self._enqueue(
                client,
                Envelope(
                    kind=Kind.STREAM, name=env.name, corr=env.id, src=CORE_SOURCE, payload=body
                ),
            )

        return _stream

    def _subscribe(self, client: ClientSession, env: Envelope) -> Envelope:
        if not role_receives_events(client.role):
            return error_envelope(
                ERR_PERMISSION, f"role {client.role!r} may not subscribe to events", corr=env.id
            )
        try:
            req = SubscribeRequest.model_validate(env.payload)
        except ValidationError as exc:
            return error_envelope(
                ERR_VALIDATION,
                "invalid subscribe payload",
                corr=env.id,
                details={"errors": exc.error_count()},
            )
        patterns = list(req.patterns)
        # Bound to the identity, not only the claimed role: every `plugin:` connection.
        if client.role == "plugin" or client.client_id.startswith("plugin:"):
            patterns = self._plugin_patterns(client, patterns)
        client.subscriptions = list(dict.fromkeys([*DEFAULT_SUBSCRIPTIONS, *patterns]))
        return env.reply(NAME_SUBSCRIBE, {"patterns": list(client.subscriptions)}, CORE_SOURCE)

    def _plugin_patterns(self, client: ClientSession, patterns: list[str]) -> list[str]:
        """Keep the patterns a plugin declared (or narrower names inside them); log the rest."""
        policy = self.plugin_subscriptions
        allowed = list(policy(client.client_id)) if policy is not None else []
        kept: list[str] = []
        for pattern in patterns:
            declared = pattern in allowed or (
                "*" not in pattern and name_matches_any(pattern, allowed)
            )
            if declared:
                kept.append(pattern)
            else:
                log.warning("ipc.plugin_subscription_refused", client=client.client_id)
        return kept

    async def _handle_inbound_event(self, client: ClientSession, env: Envelope) -> None:
        if client.role == "plugin":
            plugin_id = client.client_id.removeprefix(PLUGIN_ID_PREFIX)
            allowed = env.name in client.emits and plugin_may_emit(plugin_id, env.name)
        else:
            allowed = client.role == "worker" and name_matches_any(
                env.name, service_patterns(client.services)
            )
        if not allowed:
            self._enqueue(
                client,
                error_envelope(
                    ERR_PERMISSION,
                    f"role {client.role!r} may not publish {env.name!r}",
                    corr=env.id,
                ),
            )
            return
        try:
            await self._bus.publish(
                Event(name=env.name, payload=env.payload, corr=env.corr, source=client.client_id)
            )
        except (ValidationError, ValueError) as exc:
            self._enqueue(
                client,
                error_envelope(
                    ERR_VALIDATION, f"event payload rejected: {type(exc).__name__}", corr=env.id
                ),
            )

    # -- event fan-out --------------------------------------------------------------------------

    def _on_bus_event(self, event: Event) -> None:
        if not self._clients:
            return
        serialized: str | None = None
        without_rest: str | None = None
        views: dict[tuple[str, str], str | None] = {}
        for client in list(self._clients.values()):
            if client.closing or not role_may_see(client.role, event.name):
                continue
            if not name_matches_any(event.name, client.subscriptions):
                continue
            if client.role in pet_view.ROLES:
                # The pet and the overlay get their own, allow-listed view of each event.
                shown = pet_view.view(
                    client.role,
                    event.name,
                    event.payload,
                    privacy_mode=self.privacy_mode(),
                    overlay_device=client.overlay_node,
                )
                if shown is not None:
                    self._enqueue_text(
                        client,
                        Envelope(
                            kind=Kind.EVENT,
                            name=event.name,
                            corr=event.corr,
                            src=CORE_SOURCE,
                            payload=shown,
                        ).model_dump_json(),
                    )
                continue
            if not is_owner_role(client.role):
                # Everyone but the shell and the dashboard on this computer is sent the fields
                # named for it and no others (`nox.ipc.event_views`).
                plugin_id = ""
                if client.role == "plugin":
                    plugin_id = client.client_id.removeprefix(PLUGIN_ID_PREFIX)
                key = (client.role, plugin_id)
                if key not in views:
                    shown = event_views.view(
                        client.role, event.name, event.payload, plugin_id=plugin_id
                    )
                    views[key] = None
                    if shown is not None:
                        views[key] = Envelope(
                            kind=Kind.EVENT,
                            name=event.name,
                            corr=event.corr,
                            src=CORE_SOURCE,
                            payload=shown,
                        ).model_dump_json()
                text = views[key]
                if text is not None:
                    self._enqueue_text(client, text)
                continue
            if event.name == E.PET_STATE_CHANGED:
                # Why the figure rests is for the desktop pet alone (handled above): the dashboard,
                # a phone, a plugin or a paired device is sent the event without it.
                if without_rest is None:
                    without_rest = Envelope(
                        kind=Kind.EVENT,
                        name=event.name,
                        corr=event.corr,
                        src=CORE_SOURCE,
                        payload=pet_view.without_pet_only(event.name, event.payload),
                    ).model_dump_json()
                self._enqueue_text(client, without_rest)
                continue
            if serialized is None:
                serialized = Envelope(
                    kind=Kind.EVENT,
                    name=event.name,
                    corr=event.corr,
                    src=CORE_SOURCE,
                    payload=event.payload,
                ).model_dump_json()
            self._enqueue_text(client, serialized)

    async def _publish(self, name: str, payload: dict[str, Any]) -> None:
        try:
            await self._bus.publish(Event(name=name, payload=payload, source="ipc"))
        except Exception:  # noqa: BLE001 - a connection notice must not break the connection
            log.exception("ipc_event_publish_failed", name=name)

    # -- sending ------------------------------------------------------------

    def _enqueue(self, client: ClientSession, env: Envelope) -> None:
        self._enqueue_text(client, env.model_dump_json())

    def _enqueue_text(self, client: ClientSession, text: str) -> None:
        if client.closing:
            return
        try:
            client.queue.put_nowait(text)
        except asyncio.QueueFull:
            log.warning("ipc_slow_consumer", client=client.client_id, role=client.role)
            client.closing = True
            if self._loop is not None:
                self._spawn(self._close_client(client, CLOSE_POLICY_VIOLATION, "slow consumer"))

    def _spawn(self, coro: Coroutine[Any, Any, None]) -> None:
        """Run `coro` in the background, holding a reference until it finishes."""
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _send_now(self, client: ClientSession, env: Envelope) -> None:
        try:
            await client.conn.send(env.model_dump_json())
        except ConnectionClosed:
            pass

    async def _writer(self, client: ClientSession) -> None:
        while True:
            item = await client.queue.get()
            if item is None:
                return
            try:
                await client.conn.send(item)
            except ConnectionClosed:
                return

    async def _close_client(self, client: ClientSession, code: int, reason: str) -> None:
        client.closing = True
        try:
            await client.conn.close(code, reason)
        except ConnectionClosed:
            pass


def _awaited(client: ClientSession, env: Envelope) -> bool:
    """Whether this frame answers, or streams for, a request the core sent to this client."""
    if env.kind in (Kind.RESPONSE, Kind.ERROR):
        if (env.corr or "") in client.abandoned:
            return True
        fut = client.pending.get(env.corr or "")
        return fut is not None and not fut.done()
    return env.kind is Kind.STREAM and (env.corr or "") in client.stream_handlers


async def _maybe_await(value: Any) -> None:
    if asyncio.iscoroutine(value) or isinstance(value, asyncio.Future):
        await value


def _peer(conn: ServerConnection) -> str:
    try:
        return str(conn.remote_address)
    except OSError as exc:  # a closed socket has no peer; this string only reaches a log line
        return f"?({type(exc).__name__})"
