"""PluginManager: discovery, validation, worker lifecycle and the core-side plugin IPC handlers.

Implements the plugin lifecycle - `discovered -> validated -> enabled -> spawned -> registered ->
running -> stopping -> stopped | failed`. A plugin is only spawned when its manifest validates
against the active security profile (namespace, secrets, hard prohibitions, egress); it runs in its
own `python -m nox.worker --plugin <id>` process with a one-time token inside the core's job
object; crashes are restarted with backoff (three tries in five minutes, then `failed`); and the
kill switch stops every plugin (`plugin.stop`, two seconds, then terminate). One misconfigured
plugin never blocks another.

Core request handlers, for the `plugin` role only: `plugin.register`, `plugin.secret.get`,
`plugin.tool.call`. Registered tools are mirrored into the core's `ToolRegistry`; a call of one
reaches the owning worker as a `tool.call`. A call a plugin makes itself runs through the
`ToolExecutor` like every other call: validated, permission-checked, audited, stoppable.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import os
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol, cast

from pydantic import BaseModel, ConfigDict, Field, create_model

from nox.ai.prompting import untrusted
from nox.core.events import E, Event, EventBus, HealthStatus, PluginLifecycle
from nox.core.health import Check
from nox.core.logging import get_logger
from nox.ipc.dispatch import RequestContext, RequestRegistry
from nox.ipc.errors import (
    ERR_INTERNAL,
    ERR_NOT_FOUND,
    ERR_PERMISSION,
    ERR_TIMEOUT,
    ERR_UNAVAILABLE,
    ERR_VALIDATION,
    IpcError,
)
from nox.paths import PLUGINS_DIR
from nox.plugins.manifest import (
    PANIC_ACTION_ENV,
    ManifestError,
    PluginManifest,
    check_egress,
    discover_manifest_paths,
    load_manifest,
    validate_tool_name,
)
from nox.plugins.scopes import scope_for
from nox.security.model import PermissionRequest, Profile, Risk
from nox.security.privacy import privacy_state_for_workers
from nox.tools import executor as tool_errors
from nox.tools.effects import TOOL_EFFECTS
from nox.tools.registry import CallScope, Scope
from nox.util.proc import descendants_of, kill_processes, kill_with_children

WORKER_TOKEN_ENV = "NOX_WORKER_TOKEN"  # noqa: S105 - an env var name, not a secret

log = get_logger(__name__)

PLUGIN_CLIENT_PREFIX = "plugin:"
#: Events every plugin worker follows whatever its manifest says (`nox.worker.plugin`).
PLUGIN_DEFAULT_LISTENS: tuple[str, ...] = ("security.*", "privacy.*", "system.stopping")
WORKER_STOP_REQUEST = "plugin.stop"
WORKER_TOOL_CALL = "tool.call"


# ---- structural dependencies ---------------------------------------------------------------------


class HubLike(Protocol):
    @property
    def url(self) -> str: ...
    def declare_events(self, client_id: str, names: Iterable[str]) -> None: ...
    async def request(
        self,
        client_id: str,
        name: str,
        payload: Mapping[str, Any] | None = None,
        *,
        timeout: float | None = None,
        on_stream: Callable[[dict[str, Any]], Any] | None = None,
    ) -> dict[str, Any]: ...


class TokenIssuer(Protocol):
    def worker_env(self, worker_id: str, *, ttl_s: float | None = None) -> Mapping[str, str]: ...


class PermissionEngineLike(Protocol):
    def check(self, request: PermissionRequest) -> Any: ...
    def active_profile(self) -> Profile: ...


class ToolCaller(Protocol):
    """The part of `nox.tools.executor.ToolExecutor` a plugin's own tool call goes through."""

    async def call(
        self,
        agent: str,
        name: str,
        arguments: dict[str, Any],
        *,
        mode: str,
        origin: str = ...,
        interactive: bool = ...,
        actor: str = ...,
        target_argument: str = ...,
    ) -> tool_errors.ToolResult: ...


#: A call that brought no answer from the tool: what the plugin is told.
_CALL_ERRORS: dict[str, tuple[str, str]] = {
    tool_errors.ERR_UNKNOWN_TOOL: (ERR_NOT_FOUND, "unknown tool"),
    tool_errors.ERR_INVALID_INPUT: (ERR_VALIDATION, "invalid input"),
    tool_errors.ERR_PERMISSION_DENIED: (ERR_PERMISSION, "not allowed"),
    tool_errors.ERR_CONFIRM_REQUIRED: (
        ERR_PERMISSION,
        "requires confirmation; plugin-initiated confirmations are not implemented",
    ),
    tool_errors.ERR_TIMEOUT: (ERR_TIMEOUT, "timed out"),
    tool_errors.ERR_CANCELLED: (ERR_UNAVAILABLE, "stopped by the kill switch"),
}


class SecretReader(Protocol):
    def get(self, name: str) -> str | None: ...


class AuditSink(Protocol):
    def append(
        self,
        *,
        actor: str,
        tool: str,
        action: str,
        target: str,
        decision: str,
        result: str,
        task_id: str | None = None,
        details: dict[str, str] | None = None,
    ) -> int: ...


class JobLike(Protocol):
    def assign(self, pid: int) -> bool: ...


class ProcessLike(Protocol):
    @property
    def pid(self) -> int: ...
    def poll(self) -> int | None: ...
    def terminate(self) -> None: ...
    def kill(self) -> None: ...
    def wait(self, timeout: float | None = None) -> int: ...


ProcessFactory = Callable[[Sequence[str], Mapping[str, str]], ProcessLike]


class SandboxedSpawner(Protocol):
    """Starts a self-built skill's worker inside the sandbox (`nox.skills.worker_launch`)."""

    def unavailable(self) -> str | None: ...

    async def spawn(
        self,
        *,
        plugin_id: str,
        plugin_dir: Path,
        manifest: PluginManifest,
        hub_url: str,
        token: str,
    ) -> ProcessLike: ...


class HealthRegistrar(Protocol):
    def add_check(self, check: Check) -> None: ...
    def remove_check(self, name: str) -> None: ...


# ---- tool registry (shape owned by src/nox/tools/registry.py) ------------------------------------


@dataclass(frozen=True, slots=True)
class PluginToolSpec:
    """Local stand-in with the exact shape of `nox.tools.registry.ToolSpec`.

    Used when that module is not importable yet (it is built in parallel); `resolve_tool_spec`
    prefers the real class whenever it exists so there is only ever one registry at runtime.
    """

    name: str
    description: str
    input_model: type[BaseModel]
    risk: Risk
    side_effects: bool
    local: bool
    targets: Callable[[dict[str, Any]], str] | None
    handler: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
    timeout_s: float | None = None
    scope: Callable[[dict[str, Any]], Any] | None = None
    network: bool | None = None
    persists_content: bool | None = None


class ToolRegistryLike(Protocol):
    def register(self, spec: Any) -> Any: ...
    def get(self, name: str) -> Any: ...
    def names(self) -> list[str]: ...
    def unregister(self, name: str) -> None: ...


class LocalToolRegistry:
    """Minimal `ToolRegistry` used until `nox.tools.registry` is available."""

    def __init__(self) -> None:
        self._specs: dict[str, Any] = {}

    def register(self, spec: Any) -> Any:
        name = str(spec.name)
        if name in self._specs:
            raise ValueError(f"tool {name!r} is already registered")
        self._specs[name] = spec
        return spec

    def get(self, name: str) -> Any:
        return self._specs.get(name)

    def names(self) -> list[str]:
        return sorted(self._specs)

    def unregister(self, name: str) -> None:
        self._specs.pop(name, None)


#: Environment variables a plugin worker process inherits from the core. Everything else stays in
#: the core: third-party plugin code has no business reading the whole environment of the process
#: that supervises it - the API keys of unrelated tools included. What remains is what CPython
#: itself needs in order to start - an interpreter path, a home directory, a temporary directory
#: and a locale - on Windows and on POSIX systems, plus `NOX_HOME` so a worker resolves the same
#: data folder as the core that spawned it.
_INHERITED_ENV = (
    "NOX_HOME",
    "NOX_DATA_DIR",
    "NOX_USER_CONFIG",
    "HOME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "XDG_RUNTIME_DIR",
    "XDG_DATA_HOME",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "SystemRoot",
    "SYSTEMDRIVE",
    "COMSPEC",
    "TEMP",
    "TMP",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "APPDATA",
    "LOCALAPPDATA",
    "PROGRAMDATA",
    "ALLUSERSPROFILE",
    "PYTHONHOME",
    "PYTHONPATH",
    "PYTHONUTF8",
    "PYTHONIOENCODING",
)


def _worker_environment() -> dict[str, str]:
    """The minimal environment a plugin worker is spawned with (see `_INHERITED_ENV`)."""
    return {name: os.environ[name] for name in _INHERITED_ENV if name in os.environ}


#: Public name for the same allow-list, used for every other process the core starts for code it
#: did not write (external MCP servers, a self-built skill's tests).
worker_environment = _worker_environment


def _manifest_of(rec: PluginRecord) -> PluginManifest:
    """The record's manifest, as a checked invariant rather than an `assert`.

    Every record reachable from a request handler has one; `assert` would vanish under `python -O`
    and turn this into an `AttributeError` on the next line.
    """
    if rec.manifest is None:  # pragma: no cover - a record without a manifest is never routed
        raise IpcError(ERR_INTERNAL, f"plugin {rec.plugin_id!r} has no validated manifest")
    return rec.manifest


def _tools_module() -> Any | None:
    try:
        return importlib.import_module("nox.tools.registry")
    except ImportError:
        return None


def resolve_tool_registry() -> ToolRegistryLike:
    """The core's `ToolRegistry` when it exists, else the local fallback (never a silent stub)."""
    module = _tools_module()
    factory = getattr(module, "ToolRegistry", None) if module is not None else None
    if factory is None:
        log.info("plugins.tool_registry_fallback", note="nox.tools.registry not available")
        return LocalToolRegistry()
    return cast(ToolRegistryLike, factory())


def resolve_tool_spec() -> type[Any]:
    module = _tools_module()
    spec = getattr(module, "ToolSpec", None) if module is not None else None
    return cast(type[Any], spec) if spec is not None else PluginToolSpec


class PluginToolInput(BaseModel):
    """Core-side passthrough input model.

    The plugin worker owns the tool's real pydantic model and validates every call against it
    before the handler runs; the core only carries the declared JSON schema for the catalogue, so
    this model must not reject anything the worker would accept.
    """

    model_config = ConfigDict(extra="allow")


def _input_model_for(name: str, schema: Mapping[str, Any]) -> type[BaseModel]:
    model = create_model(
        "".join(part.capitalize() for part in name.split(".")) + "Input",
        __base__=PluginToolInput,
    )
    model.__doc__ = f"Declared input schema of the plugin tool {name!r} (validated in the worker)."
    model.__nox_declared_schema__ = dict(schema)  # type: ignore[attr-defined]
    return model


def _targets_of(argument: str) -> Callable[[dict[str, Any]], str] | None:
    if not argument:
        return None

    def target(payload: dict[str, Any]) -> str:
        value = payload.get(argument, "")
        if isinstance(value, list | tuple):
            return ", ".join(str(item) for item in value)
        return str(value or "")

    return target


def _each_item_scope(argument: str, own: Scope | None, action: str, risk: Risk) -> Scope | None:
    """`own`, and where the target argument is a list, every item of it checked on its own."""
    if not argument:
        return own

    def scope(payload: dict[str, Any]) -> CallScope:
        call = own(payload) if own is not None else CallScope(action=action, risk=risk)
        value = payload.get(argument)
        if not isinstance(value, list | tuple) or not value:
            return call
        items = (*(str(item) for item in value), *call.other_targets)
        return replace(call, other_targets=items, each_target=True)

    return scope


# ---- lifecycle -----------------------------------------------------------------------------------


class PluginStopError(RuntimeError):
    """A stop left something behind: a plugin's stop failed, or its process still runs."""


class PluginState(StrEnum):
    DISCOVERED = "discovered"
    VALIDATED = "validated"
    ENABLED = "enabled"
    SPAWNED = "spawned"
    REGISTERED = "registered"
    RUNNING = "running"
    STOPPING = "stopping"
    STOPPED = "stopped"
    FAILED = "failed"


#: States in which a plugin worker process is expected to exist.
#: How long a stop waits for a sandbox start under way; the stop hook it runs in has 2 s.
START_WAIT_S = 1.0
#: A panic pressed again this soon after a worker answered one counts as the same press: that
#: worker is gone or going by then and cannot be asked twice.
PANIC_REPEAT_S = 2.0
#: The plugins Nox ships that may act on a panic before they end; OBS switches the scene.
PANIC_ACTION_PLUGINS = frozenset({"obs"})
_LIVE_STATES = frozenset(
    {PluginState.SPAWNED, PluginState.REGISTERED, PluginState.RUNNING, PluginState.STOPPING}
)


async def _wait_briefly(starts: Iterable[asyncio.Future[None]]) -> None:
    """Up to `START_WAIT_S` for the starts under way to end."""
    if pending := set(starts):
        await asyncio.wait(pending, timeout=START_WAIT_S)


def _unavailable_code(rec: PluginRecord) -> str:
    """Why a plugin that is not running is not running, as a health code."""
    if rec.state is PluginState.FAILED:
        return "plugin_failed"
    if rec.reason.startswith("profile "):
        return "plugin_profile_blocked"
    if rec.state is PluginState.STOPPED and not rec.enabled:
        return "plugin_not_enabled"
    if rec.state is PluginState.STOPPED:
        return "plugin_stopped"
    return "plugin_not_enabled"


#: Where a plugin came from. `bundled` ships with Nox (`plugins.dir`); `self_built` is a skill Nox
#: built for itself, activated by the user, and living under `<nox home>/plugins`.
ORIGIN_BUNDLED = "bundled"
ORIGIN_SELF_BUILT = "self_built"


class PluginStatus(BaseModel):
    """Honest, serializable status of one plugin (dashboard/health)."""

    model_config = ConfigDict(frozen=True)
    plugin_id: str
    state: PluginState
    origin: str = ORIGIN_BUNDLED
    version: str = ""
    enabled: bool = False
    reason: str = ""
    tools: list[str] = Field(default_factory=list)
    restarts: int = 0
    pid: int | None = None


@dataclass
class PluginRecord:
    plugin_id: str
    path: Path
    state: PluginState = PluginState.DISCOVERED
    origin: str = ORIGIN_BUNDLED
    manifest: PluginManifest | None = None
    reason: str = ""
    enabled: bool = False
    history: list[PluginState] = field(default_factory=lambda: [PluginState.DISCOVERED])
    process: ProcessLike | None = None
    client_id: str | None = None
    #: When the connection that registered last was opened (None if the hub cannot tell).
    registered_connection: datetime | None = None
    tools: list[str] = field(default_factory=list)
    restarts: int = 0
    restart_times: list[float] = field(default_factory=list)
    stopping: bool = False
    #: The last answer to a panic and when it came (event loop time); see `PANIC_REPEAT_S`.
    panic_answer: tuple[float, str] | None = None
    monitor: asyncio.Task[None] | None = None
    registered: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def version(self) -> str:
        return self.manifest.version if self.manifest is not None else ""

    def status(self) -> PluginStatus:
        return PluginStatus(
            plugin_id=self.plugin_id,
            state=self.state,
            origin=self.origin,
            version=self.version,
            enabled=self.enabled,
            reason=self.reason,
            tools=list(self.tools),
            restarts=self.restarts,
            pid=self.process.pid if self.process is not None else None,
        )


class PluginManagerSettings(BaseModel):
    model_config = ConfigDict(frozen=True)
    #: `plugins.enabled` from the configuration; only these ids are started.
    enabled: list[str] = Field(default_factory=list)
    restart_limit: int = Field(default=3, ge=0)
    restart_window_s: float = Field(default=300.0, gt=0.0)
    backoff_base_s: float = Field(default=2.0, ge=0.0)
    poll_interval_s: float = Field(default=0.5, gt=0.0)
    #: Plugin Architecture: no ack within 2 s -> terminate.
    stop_ack_timeout_s: float = Field(default=2.0, gt=0.0)
    terminate_timeout_s: float = Field(default=2.0, gt=0.0)
    register_timeout_s: float = Field(default=30.0, gt=0.0)
    tool_timeout_s: float = Field(default=30.0, gt=0.0)


# ---- IPC payloads --------------------------------------------------------------------------------


class PluginToolDeclaration(BaseModel):
    name: str
    description: str = ""
    risk: Risk = Risk.MEDIUM
    side_effects: bool = True
    local: bool = True
    input_schema: dict[str, Any] = Field(default_factory=dict)


class PluginRegister(BaseModel):
    plugin_id: str
    version: str = ""
    pid: int = 0
    tools: list[PluginToolDeclaration] = Field(default_factory=list)


class PluginSecretGet(BaseModel):
    name: str


class PluginToolCall(BaseModel):
    name: str
    input: dict[str, Any] = Field(default_factory=dict)


# ---- the manager ---------------------------------------------------------------------------------


def _alive(rec: PluginRecord) -> bool:
    return rec.process is not None and rec.process.poll() is None


class PluginManager:
    """Owns every plugin worker: discovery, validation, spawn, restart, stop, health, IPC."""

    def __init__(
        self,
        *,
        plugins_dir: Path,
        bus: EventBus,
        hub: HubLike,
        tokens: TokenIssuer,
        registry: RequestRegistry,
        engine: PermissionEngineLike,
        secrets: SecretReader,
        settings: PluginManagerSettings | None = None,
        audit: AuditSink | None = None,
        job: JobLike | None = None,
        health: HealthRegistrar | None = None,
        tool_registry: ToolRegistryLike | None = None,
        executor: ToolCaller | None = None,
        worker_command: Sequence[str] | None = None,
        cwd: Path | None = None,
        mode: Callable[[], str] = lambda: "companion",
        safe_mode: Callable[[], bool] = lambda: False,
        global_egress_allowlist: Sequence[str] = (),
        loopback_allowlist: Sequence[str] = (),
        process_factory: ProcessFactory | None = None,
        clock: Callable[[], float] = time.monotonic,
        extra_dirs: Mapping[str, Path] | None = None,
        sandboxed_spawner: SandboxedSpawner | None = None,
        privacy_state: Callable[[], Mapping[str, Any]] | None = None,
    ) -> None:
        self.plugins_dir = plugins_dir
        #: Where the plugins Nox ships are installed. Only a plugin from here is known by name.
        self.shipped_dir = PLUGINS_DIR
        #: The privacy mode and capture state in force (`privacy_state_for_workers`), handed to a
        #: plugin on `plugin.register`. None answers OFFLINE with nothing allowed.
        self._privacy_state = privacy_state
        #: Further plugin folders by origin (`self_built` -> `<nox home>/plugins`). A plugin there
        #: can never shadow a bundled one: the bundled folder is discovered first and wins.
        self.extra_dirs: dict[str, Path] = dict(extra_dirs or {})
        #: Self-built skills run only through this, inside the sandbox; None means they never run.
        self.sandboxed_spawner = sandboxed_spawner
        self.settings = settings or PluginManagerSettings()
        self._bus = bus
        self._hub = hub
        self._tokens = tokens
        self._registry = registry
        self._engine = engine
        self._secrets = secrets
        self._audit = audit
        self._job = job
        self._health = health
        # `is not None`, not `or`: `ToolRegistry` defines `__len__`, so the core's registry is
        # falsy while it is still empty - which it always is at composition time, because the
        # built-in tools are registered later in the boot sequence. With `or`, every injected
        # registry was silently discarded and plugin tools were registered into a second, private
        # one, so `ToolExecutor` (and therefore every model- or dashboard-initiated plugin tool
        # call) reported `tool.unknown`.
        self.tools: ToolRegistryLike = (
            tool_registry if tool_registry is not None else resolve_tool_registry()
        )
        self._spec_class = resolve_tool_spec()
        #: Runs `plugin.tool.call`. Without one a plugin cannot call tools: never around it.
        self._executor = executor
        self._worker_command = list(worker_command or [sys.executable, "-m", "nox.worker"])
        self._cwd = cwd
        self._mode = mode
        self._safe_mode = safe_mode
        self._global_egress = tuple(global_egress_allowlist)
        self._plugin_egress: dict[str, tuple[str, ...]] = {}
        self._loopback = tuple(loopback_allowlist)
        self._process_factory = process_factory or self._default_process_factory
        self._clock = clock
        self._records: dict[str, PluginRecord] = {}
        self._closing = False
        #: How often `stop_all` ran; a sandbox start that sees it change gives up.
        self._halts = 0
        #: Sandbox starts under way, one entry per start.
        self._starting: dict[asyncio.Future[None], PluginRecord] = {}
        #: The sandbox starts themselves, for a stop to cancel.
        self._spawns: set[asyncio.Future[Any]] = set()
        self._handlers_registered = False
        self._unsubscribe: Callable[[], None] | None = None
        self._unsubscribe_resume: Callable[[], None] | None = None

    # -- public API --------------------------------------------------------------------------

    def records(self) -> dict[str, PluginRecord]:
        return dict(self._records)

    def status(self) -> list[PluginStatus]:
        return [rec.status() for rec in self._records.values()]

    def state_of(self, plugin_id: str) -> PluginState | None:
        rec = self._records.get(plugin_id)
        return rec.state if rec is not None else None

    def subscriptions_for(self, client_id: str) -> tuple[str, ...]:
        """What the plugin behind `client_id` may subscribe to: the fixed defaults plus its
        manifest's `events.listens` - nothing for an unknown client."""
        if not client_id.startswith(PLUGIN_CLIENT_PREFIX):
            return ()
        rec = self._records.get(client_id[len(PLUGIN_CLIENT_PREFIX) :])
        if rec is None or rec.manifest is None:
            return ()
        return (*PLUGIN_DEFAULT_LISTENS, *rec.manifest.events.listens)

    def register_handlers(self) -> None:
        """Register the three core-side plugin requests (role `plugin` only). Idempotent."""
        if self._handlers_registered:
            return
        self._registry.register(
            "plugin.register", PluginRegister, self._h_register, roles=("plugin",)
        )
        self._registry.register(
            "plugin.secret.get", PluginSecretGet, self._h_secret_get, roles=("plugin",)
        )
        self._registry.register(
            "plugin.tool.call", PluginToolCall, self._h_tool_call, roles=("plugin",)
        )
        if hasattr(self._hub, "plugin_subscriptions"):
            # The hub keeps every plugin to the events its manifest declares (fail closed).
            self._hub.plugin_subscriptions = self.subscriptions_for
        self._handlers_registered = True

    async def start(self) -> None:
        """Discover + validate every plugin, then spawn the enabled ones. Failures are isolated."""
        self._closing = False
        self.register_handlers()
        if self._unsubscribe is None:
            # AC 3: a profile switch must start/stop profile-gated plugins without a core restart.
            self._unsubscribe = self._bus.subscribe(E.SYSTEM_MODE_CHANGED, self._on_mode_changed)
            # Leaving safe mode: what the emergency stop ended or held back starts again.
            self._unsubscribe_resume = self._bus.subscribe(E.SYSTEM_STARTED, self._on_started)
        await self.discover()
        for rec in list(self._records.values()):
            if rec.enabled and not self._safe_mode():
                await self._spawn(rec)

    def _manifest_paths(self) -> list[tuple[str, Path]]:
        """`(origin, manifest path)` for every folder, bundled first; a duplicate id is skipped."""
        seen: set[str] = set()
        found: list[tuple[str, Path]] = []
        folders = [(ORIGIN_BUNDLED, self.plugins_dir), *self.extra_dirs.items()]
        for origin, folder in folders:
            for path in discover_manifest_paths(folder):
                plugin_id = path.parent.name
                if plugin_id in seen:
                    log.warning("plugin.shadowed", plugin=plugin_id, origin=origin)
                    continue
                seen.add(plugin_id)
                found.append((origin, path))
        return found

    async def discover(self) -> None:
        """`discovered -> validated -> enabled`; a bad manifest lands in `failed` and is skipped."""
        for origin, path in self._manifest_paths():
            plugin_id = path.parent.name
            rec = self._records.get(plugin_id)
            # A record with a running process or a start under way is not replaced.
            if rec is not None and (
                rec.state in _LIVE_STATES or _alive(rec) or self._is_starting(plugin_id)
            ):
                continue
            rec = PluginRecord(plugin_id=plugin_id, path=path.parent, origin=origin)
            self._records[plugin_id] = rec
            self._register_health_check(rec)
            try:
                rec.manifest = load_manifest(path, expected_id=plugin_id)
                self._transition(rec, PluginState.VALIDATED)
                # Egress is judged against the profile the plugin would run under, and only once it
                # can run at all: Twitch's chat host is checked when the stream profile is active,
                # not against the companion profile Nox happened to start in. Checking it at boot
                # marked Twitch and OBS `failed`, and a failed plugin is never started again - so
                # switching to stream later could not bring them up.
                active = self._engine.active_profile()
                if rec.manifest.matches_profile(active.id):
                    check_egress(
                        rec.manifest,
                        active,
                        global_allowlist=self._egress_for(plugin_id),
                        loopback_allowlist=self._loopback,
                    )
            except ManifestError as exc:
                await self._fail(rec, str(exc))
                continue
            self._apply_enablement(rec)

    # -- runtime changes (self-built skills: no restart, no merge) -------------------------------

    @property
    def global_egress_allowlist(self) -> tuple[str, ...]:
        return self._global_egress

    def allow_egress(self, plugin_id: str, entries: Iterable[str]) -> None:
        """The `host:port` entries the user approved for one skill - for that plugin only.

        Never merged into the global allow-list: another plugin or skill declaring the same host
        is judged against the configuration alone. Replaces what was approved before (a new
        version brings its own approval)."""
        self._plugin_egress[plugin_id] = tuple(dict.fromkeys(entries))

    def revoke_egress(self, plugin_id: str) -> None:
        """Forget the hosts approved for `plugin_id` (deactivated, forgotten, replaced)."""
        self._plugin_egress.pop(plugin_id, None)

    def _egress_for(self, plugin_id: str) -> tuple[str, ...]:
        return (*self._global_egress, *self._plugin_egress.get(plugin_id, ()))

    async def rescan(self) -> None:
        """Pick up plugin folders that appeared or changed since the last discovery and start
        the ones that are now enabled. Running plugins are left alone."""
        await self.discover()
        for rec in list(self._records.values()):
            if rec.enabled and rec.state is PluginState.ENABLED and not self._safe_mode():
                await self._spawn(rec)

    async def enable(self, plugin_id: str) -> PluginStatus | None:
        """Add `plugin_id` to the enabled set of this running core and start it if it can run."""
        if plugin_id not in self.settings.enabled:
            self.settings = self.settings.model_copy(
                update={"enabled": [*self.settings.enabled, plugin_id]}
            )
        await self.rescan()
        rec = self._records.get(plugin_id)
        return rec.status() if rec is not None else None

    async def disable(self, plugin_id: str, reason: str = "disabled") -> None:
        """Stop `plugin_id` and take it out of the enabled set of this running core."""
        if plugin_id in self.settings.enabled:
            self.settings = self.settings.model_copy(
                update={"enabled": [p for p in self.settings.enabled if p != plugin_id]}
            )
        rec = self._records.get(plugin_id)
        if rec is None:
            return
        rec.enabled = False  # first: a start under way sees it and gives up
        try:
            await self._end(rec, reason, None)
        finally:
            if rec.monitor is not None:
                rec.monitor.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await rec.monitor
                rec.monitor = None
            rec.reason = reason
        if _alive(rec):
            raise PluginStopError(f"not stopped: {plugin_id}")

    async def remove(self, plugin_id: str) -> None:
        """Disable `plugin_id` and forget its record (its folder is the caller's to delete)."""
        await self.disable(plugin_id, "removed")
        self._records.pop(plugin_id, None)
        if self._health is not None:
            self._health.remove_check(f"plugin.{plugin_id}")

    async def stop(self, reason: str = "shutdown") -> None:
        """Graceful shutdown of every plugin; also stops the crash monitors."""
        self._closing = True
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        if self._unsubscribe_resume is not None:
            self._unsubscribe_resume()
            self._unsubscribe_resume = None
        try:
            await self.stop_all(reason)
        except PluginStopError as exc:  # a shutdown goes on; the job object ends the rest
            log.warning("plugin.stop_incomplete", error=str(exc))
        for rec in self._records.values():
            if rec.monitor is not None:
                rec.monitor.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await rec.monitor
                rec.monitor = None

    async def stop_all(
        self,
        reason: str = "kill_switch",
        *,
        ack_timeout_s: float | None = None,
        panic_answers: dict[str, str] | None = None,
    ) -> None:
        """Kill-switch hook: `plugin.stop` to every worker, then terminate what has not stopped.
        Every plugin is tried; `PluginStopError` when one failed or its process still runs.
        `panic_answers` is filled, also when this call fails or is cancelled, with what each
        plugin answered about a panic: to this call, or to one just before it."""
        called = asyncio.get_running_loop().time()
        try:
            await self._stop_every(reason, ack_timeout_s, panic_answers)
        finally:
            if panic_answers is not None:
                for rec in self._records.values():
                    at, answer = rec.panic_answer or (0.0, "")
                    if answer and at >= called - PANIC_REPEAT_S:
                        panic_answers.setdefault(rec.plugin_id, answer)

    async def _stop_every(
        self,
        reason: str,
        ack_timeout_s: float | None,
        panic_answers: dict[str, str] | None,
    ) -> None:
        self._halts += 1
        starting = dict(self._starting)
        # A start still under way has no process yet: it is told to give up, and waited for
        # beside the workers, not after them, so that the two waits do not add up.
        for spawn in self._spawns:
            spawn.cancel()
        given_up = asyncio.ensure_future(_wait_briefly(starting))
        live = [rec for rec in self._records.values() if rec.state in _LIVE_STATES or _alive(rec)]
        results = await asyncio.gather(
            *(self._end(rec, reason, ack_timeout_s, panic_answers) for rec in live),
            return_exceptions=True,
        )
        left = {
            rec.plugin_id
            for rec, result in zip(live, results, strict=True)
            if isinstance(result, BaseException)
        }
        await given_up
        left |= {rec.plugin_id for done, rec in starting.items() if not done.done()}
        left |= {rec.plugin_id for rec in self._records.values() if _alive(rec)}
        if left:
            raise PluginStopError(f"not stopped: {', '.join(sorted(left))}")

    async def _on_mode_changed(self, _event: Event) -> None:
        await self.apply_profile()

    async def _on_started(self, event: Event) -> None:
        if event.payload.get("resumed"):
            await self.apply_profile()

    async def apply_profile(self) -> None:
        """Re-apply the profile gate after a profile/mode switch: spawn newcomers, stop leavers.

        A plugin that already `failed` stays failed until a manual restart, and nothing is spawned
        while the kill switch is engaged (Plugin Architecture "Lifecycle").
        """
        profile = self._engine.active_profile()
        for rec in list(self._records.values()):
            manifest = rec.manifest
            if manifest is None or rec.state is PluginState.FAILED:
                continue
            wanted = manifest.matches_profile(profile.id) and (
                rec.plugin_id in self.settings.enabled
            )
            if wanted and rec.state in (
                PluginState.VALIDATED,
                PluginState.ENABLED,
                PluginState.STOPPED,
            ):
                if self._safe_mode() or _alive(rec):
                    continue
                try:
                    check_egress(
                        manifest,
                        profile,
                        global_allowlist=self._egress_for(rec.plugin_id),
                        loopback_allowlist=self._loopback,
                    )
                except ManifestError as exc:
                    await self._fail(rec, str(exc))
                    continue
                rec.enabled = True
                self._transition(rec, PluginState.ENABLED)
                await self._spawn(rec)
            elif not wanted and rec.state in _LIVE_STATES:
                rec.enabled = False
                try:
                    await self._stop_plugin(rec, f"profile {profile.id!r} does not match", None)
                except Exception as exc:  # noqa: BLE001 - the others still have to be stopped
                    log.warning(
                        "plugin.stop_incomplete", plugin=rec.plugin_id, error=type(exc).__name__
                    )
                    continue
                rec.reason = f"profile {profile.id!r} not in {manifest.profiles}"

    # -- health ------------------------------------------------------------------------------

    def health_of(self, plugin_id: str) -> tuple[HealthStatus, str]:
        """Honest per-plugin health: running = available, starting = limited, anything else
        unavailable. The reason is a code (`nox.core.health_reasons`): a plugin's own failure text
        stays in `plugin.status` (authenticated) and the log, because `/health` needs no
        authentication."""
        rec = self._records.get(plugin_id)
        if rec is None:
            return HealthStatus.UNAVAILABLE, "plugin_unknown"
        if rec.state is PluginState.RUNNING:
            if rec.process is not None and rec.process.poll() is not None:
                return HealthStatus.UNAVAILABLE, "plugin_worker_gone"
            if not self._connected(rec):
                # The worker lives but lost its connection: it is OFFLINE and captures nothing
                # until it has reconnected and registered again.
                return HealthStatus.LIMITED, "plugin_disconnected"
            if self._connection_of(rec) != rec.registered_connection:
                # A new connection whose registration has not (yet) succeeded: still OFFLINE.
                return HealthStatus.LIMITED, "plugin_not_registered"
            return HealthStatus.AVAILABLE, "ok"
        if rec.state is PluginState.STOPPING:
            return HealthStatus.LIMITED, "plugin_stopping"
        if rec.state in (PluginState.SPAWNED, PluginState.REGISTERED):
            return HealthStatus.LIMITED, "plugin_starting"
        if rec.state is PluginState.ENABLED:
            return HealthStatus.LIMITED, "plugin_not_spawned"
        return HealthStatus.UNAVAILABLE, _unavailable_code(rec)

    def _connected(self, rec: PluginRecord) -> bool:
        """Whether the plugin's worker is connected to the hub right now; True when the hub cannot
        tell (no `clients()`), so a missing capability is not reported as a fault."""
        clients = getattr(self._hub, "clients", None)
        if not callable(clients) or rec.client_id is None:
            return True
        return any(getattr(c, "client_id", None) == rec.client_id for c in clients())

    def _connection_of(self, rec: PluginRecord) -> datetime | None:
        """When the plugin's newest hub connection was opened; None if the hub cannot tell."""
        clients = getattr(self._hub, "clients", None)
        if not callable(clients) or rec.client_id is None:
            return None
        opened = [
            at
            for c in clients()
            if getattr(c, "client_id", None) == rec.client_id
            and (at := getattr(c, "connected_at", None)) is not None
        ]
        return max(opened, default=None)

    def health_checks(self) -> list[Check]:
        return [self._check_for(plugin_id) for plugin_id in sorted(self._records)]

    def _check_for(self, plugin_id: str) -> Check:
        async def probe() -> tuple[HealthStatus, str]:
            return self.health_of(plugin_id)

        return Check(f"plugin.{plugin_id}", probe, timeout_s=2.0)

    def _register_health_check(self, rec: PluginRecord) -> None:
        if self._health is None:
            return
        self._health.remove_check(f"plugin.{rec.plugin_id}")
        self._health.add_check(self._check_for(rec.plugin_id))

    # -- lifecycle internals ------------------------------------------------------------------

    def _transition(self, rec: PluginRecord, state: PluginState, reason: str = "") -> None:
        rec.state = state
        rec.reason = reason
        rec.history.append(state)
        log.info("plugin.state", plugin=rec.plugin_id, state=state.value, reason=reason)

    async def _fail(self, rec: PluginRecord, reason: str) -> None:
        self._transition(rec, PluginState.FAILED, reason)
        rec.enabled = False
        self._unregister_tools(rec)
        log.error("plugin.failed", plugin=rec.plugin_id, reason=reason)
        await self._publish(E.PLUGIN_FAILED, rec, reason)

    def _apply_enablement(self, rec: PluginRecord) -> None:
        """`enabled` = manifest profile matches the active profile AND the id is in
        `plugins.enabled`."""
        manifest = rec.manifest
        if manifest is None:
            return
        profile_id = self._engine.active_profile().id
        if rec.plugin_id not in self.settings.enabled:
            rec.enabled = False
            rec.reason = "not in plugins.enabled"
            return
        if not manifest.matches_profile(profile_id):
            rec.enabled = False
            rec.reason = f"profile {profile_id!r} not in {manifest.profiles}"
            return
        rec.enabled = True
        self._transition(rec, PluginState.ENABLED)

    def _default_process_factory(
        self, command: Sequence[str], env: Mapping[str, str]
    ) -> ProcessLike:
        proc = subprocess.Popen(  # noqa: S603 - fixed argv built from config, no shell
            list(command), env=dict(env), cwd=str(self._cwd) if self._cwd else None
        )
        return cast(ProcessLike, proc)

    def _is_shipped(self, rec: PluginRecord) -> bool:
        """Whether this is Nox's own code: told by where it is installed, not by its manifest."""
        return rec.path.parent.resolve() == self.shipped_dir.resolve()

    async def _spawn(self, rec: PluginRecord) -> None:
        manifest = rec.manifest
        if manifest is None:
            return
        # Replaced, still running or already on its way: never a second process beside it.
        if (
            self._records.get(rec.plugin_id) is not rec
            or _alive(rec)
            or self._is_starting(rec.plugin_id)
        ):
            return
        client_id = f"{PLUGIN_CLIENT_PREFIX}{rec.plugin_id}"
        env = _worker_environment()
        env.update(self._tokens.worker_env(client_id))
        env["NOX_HUB_URL"] = self._hub.url
        env["NOX_PLUGINS_DIR"] = str(rec.path.parent)
        if rec.plugin_id in PANIC_ACTION_PLUGINS and self._is_shipped(rec):
            env[PANIC_ACTION_ENV] = "1"
        command = [*self._worker_command, "--plugin", rec.plugin_id]
        rec.stopping = False
        rec.panic_answer = None
        rec.registered = asyncio.Event()
        if rec.origin == ORIGIN_SELF_BUILT:
            # Code a model wrote: only ever inside the sandbox, never as a user-rights process.
            spawner = self.sandboxed_spawner
            reason = spawner.unavailable() if spawner is not None else "no sandbox"
            if spawner is None or reason is not None:
                await self._fail(rec, f"self-built skills run only in the sandbox: {reason}")
                return
            halts = self._halts
            done: asyncio.Future[None] = asyncio.get_running_loop().create_future()
            self._starting[done] = rec
            spawn: asyncio.Future[Any] | None = None
            try:
                # A task of its own, so that a stop can give the start up.
                spawn = asyncio.ensure_future(
                    spawner.spawn(
                        plugin_id=rec.plugin_id,
                        plugin_dir=rec.path,
                        manifest=manifest,
                        hub_url=self._hub.url,
                        token=self._tokens.worker_env(client_id)[WORKER_TOKEN_ENV],
                    )
                )
                self._spawns.add(spawn)
                rec.process = await spawn
                # What held when the start began is checked again now that the process exists.
                if unwanted := self._no_longer_wanted(rec, manifest, halts):
                    await self._abandon(rec, unwanted)
                    return
            except asyncio.CancelledError:
                this = asyncio.current_task()
                given_up = spawn is not None and spawn.cancelled()
                if not given_up or (this is not None and this.cancelling()):
                    raise  # this start itself is being cancelled, not just the sandbox's
                self._transition(rec, PluginState.STOPPED, reason="stopped while starting")
                return
            except Exception as exc:  # noqa: BLE001 - nothing runs; the record says why
                await self._fail(rec, f"sandboxed spawn failed: {type(exc).__name__}: {exc}")
                return
            finally:
                if spawn is not None:
                    self._spawns.discard(spawn)
                done.set_result(None)
                self._starting.pop(done, None)
            self._transition(rec, PluginState.SPAWNED)
            log.info("plugin.spawned", plugin=rec.plugin_id, pid=rec.process.pid, sandboxed=True)
            rec.monitor = asyncio.create_task(
                self._monitor(rec), name=f"plugin-monitor-{rec.plugin_id}"
            )
            return
        try:
            rec.process = self._process_factory(command, env)
        except OSError as exc:
            await self._fail(rec, f"spawn failed: {exc}")
            return
        if self._job is not None:
            self._job.assign(rec.process.pid)
        self._transition(rec, PluginState.SPAWNED)
        log.info("plugin.spawned", plugin=rec.plugin_id, pid=rec.process.pid)
        rec.monitor = asyncio.create_task(
            self._monitor(rec), name=f"plugin-monitor-{rec.plugin_id}"
        )

    def _is_starting(self, plugin_id: str) -> bool:
        return any(rec.plugin_id == plugin_id for rec in self._starting.values())

    def _no_longer_wanted(self, rec: PluginRecord, manifest: PluginManifest, halts: int) -> str:
        """Why a sandbox start that has just finished must not stay, or ''."""
        if self._halts != halts or self._closing or self._safe_mode():
            return "stopped while starting"
        if self._records.get(rec.plugin_id) is not rec or rec.stopping or not rec.enabled:
            return "switched off while starting"
        profile = self._engine.active_profile()
        if not manifest.matches_profile(profile.id):
            return f"profile {profile.id!r} does not match"
        try:
            check_egress(
                manifest,
                profile,
                global_allowlist=self._egress_for(rec.plugin_id),
                loopback_allowlist=self._loopback,
            )
        except ManifestError as exc:
            return str(exc)
        return ""

    async def _abandon(self, rec: PluginRecord, reason: str) -> None:
        try:
            await self._terminate(rec)
        except Exception as exc:  # noqa: BLE001 - kept below, so the next stop tries again
            log.warning("plugin.stop_incomplete", plugin=rec.plugin_id, error=type(exc).__name__)
        if _alive(rec):
            self._records.setdefault(rec.plugin_id, rec)  # never lose a running process
        self._transition(rec, PluginState.STOPPED, reason)

    async def _end(
        self,
        rec: PluginRecord,
        reason: str,
        ack_timeout_s: float | None,
        panic_answers: dict[str, str] | None = None,
    ) -> None:
        """Stop a live plugin; end a process left behind by one that is not (a failed one)."""
        if rec.state in _LIVE_STATES:
            await self._stop_plugin(rec, reason, ack_timeout_s, panic_answers)
        else:
            await self._terminate(rec)

    async def _monitor(self, rec: PluginRecord) -> None:
        """Watch the worker process; a crash triggers the backoff restart chain."""
        proc = rec.process
        if proc is None:
            return
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.settings.register_timeout_s
        while True:
            await asyncio.sleep(self.settings.poll_interval_s)
            if self._closing or rec.stopping or rec.process is not proc:
                return
            code = proc.poll()
            if code is None:
                if rec.registered.is_set() or loop.time() < deadline:
                    continue
                await self._terminate(rec)
                await self._fail(
                    rec, f"did not register within {self.settings.register_timeout_s:g} s"
                )
                return
            await self._on_crash(rec, code)
            return

    async def _on_crash(self, rec: PluginRecord, code: int) -> None:
        self._unregister_tools(rec)
        rec.client_id = None
        now = self._clock()
        window = self.settings.restart_window_s
        rec.restart_times = [t for t in rec.restart_times if now - t <= window]
        if len(rec.restart_times) >= self.settings.restart_limit:
            await self._fail(
                rec,
                f"worker exited with code {code}; "
                f"{self.settings.restart_limit} restarts within {window:g}s exhausted",
            )
            return
        attempt = len(rec.restart_times) + 1
        rec.restart_times.append(now)
        rec.restarts += 1
        reason = f"worker exited with code {code} (restart {attempt}/{self.settings.restart_limit})"
        self._transition(rec, PluginState.FAILED, reason)
        await self._publish(E.PLUGIN_FAILED, rec, reason)
        delay = self.settings.backoff_base_s * (2 ** (attempt - 1))
        log.warning(
            "plugin.restarting", plugin=rec.plugin_id, attempt=attempt, delay_s=round(delay, 2)
        )
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            raise
        if self._closing or rec.stopping or self._safe_mode():
            return
        await self._spawn(rec)

    async def _stop_plugin(
        self,
        rec: PluginRecord,
        reason: str,
        ack_timeout_s: float | None,
        panic_answers: dict[str, str] | None = None,
    ) -> None:
        rec.stopping = True
        self._transition(rec, PluginState.STOPPING, reason)
        timeout = ack_timeout_s or self.settings.stop_ack_timeout_s
        if rec.client_id is not None:
            try:
                answer = await asyncio.wait_for(
                    self._hub.request(
                        rec.client_id, WORKER_STOP_REQUEST, {"reason": reason}, timeout=timeout
                    ),
                    timeout=timeout,
                )
                if outcome := str(answer.get("panic") or ""):
                    rec.panic_answer = (asyncio.get_running_loop().time(), outcome)
                    if panic_answers is not None:
                        panic_answers[rec.plugin_id] = outcome
            except (TimeoutError, IpcError, asyncio.CancelledError, OSError) as exc:
                log.warning("plugin.stop_not_acked", plugin=rec.plugin_id, error=type(exc).__name__)
        await self._terminate(rec)
        self._unregister_tools(rec)
        rec.client_id = None
        rec.registered.clear()
        self._transition(rec, PluginState.STOPPED, reason)
        await self._publish(E.PLUGIN_STOPPED, rec, reason)

    async def _terminate(self, rec: PluginRecord) -> None:
        proc = rec.process
        if proc is None or proc.poll() is not None:
            return
        # What the worker started, noted while it can still be found through it.
        children = descendants_of(proc.pid)
        proc.terminate()
        try:
            await asyncio.wait_for(
                asyncio.to_thread(proc.wait), timeout=self.settings.terminate_timeout_s
            )
        except TimeoutError:
            log.warning("plugin.terminate_timeout", plugin=rec.plugin_id)
        finally:  # also when the stop is cancelled (the kill switch bounds its hooks)
            if proc.poll() is None:
                kill_with_children(proc)
            kill_processes(children)
        if proc.poll() is None:  # a killed process takes a moment to be gone
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    asyncio.to_thread(proc.wait), timeout=self.settings.terminate_timeout_s
                )

    def _unregister_tools(self, rec: PluginRecord) -> None:
        for name in rec.tools:
            try:
                self.tools.unregister(name)
            except Exception as exc:  # noqa: BLE001 - one stuck name must not keep the others
                log.warning(
                    "plugin.tool_unregister_failed",
                    plugin=rec.plugin_id,
                    tool=name,
                    error=f"{type(exc).__name__}: {exc}",
                )
        rec.tools = []

    async def _publish(self, name: str, rec: PluginRecord, reason: str = "") -> None:
        payload = PluginLifecycle(
            plugin_id=rec.plugin_id, version=rec.version, reason=reason
        ).model_dump(mode="json")
        try:
            await self._bus.publish(Event(name=name, payload=payload, source="plugins"))
        except Exception as exc:  # noqa: BLE001 - a lifecycle event must never break the lifecycle
            log.warning("plugin.event_publish_failed", name=name, error=type(exc).__name__)

    # -- IPC handlers (role `plugin` only) ------------------------------------------------------

    def _record_for(self, ctx: RequestContext) -> PluginRecord:
        """The client id is bound to the one-time token the core issued, so it identifies the
        plugin."""
        if not ctx.client_id.startswith(PLUGIN_CLIENT_PREFIX):
            raise IpcError(ERR_PERMISSION, "not a plugin connection")
        plugin_id = ctx.client_id[len(PLUGIN_CLIENT_PREFIX) :]
        rec = self._records.get(plugin_id)
        if rec is None or rec.manifest is None:
            raise IpcError(ERR_NOT_FOUND, f"unknown plugin {plugin_id!r}")
        return rec

    async def _h_register(self, ctx: RequestContext, p: PluginRegister) -> dict[str, Any]:
        rec = self._record_for(ctx)
        manifest = _manifest_of(rec)
        if p.plugin_id != rec.plugin_id:
            raise IpcError(ERR_PERMISSION, "plugin_id does not match the connection")
        if rec.state not in (PluginState.SPAWNED, PluginState.REGISTERED, PluginState.RUNNING):
            raise IpcError(ERR_PERMISSION, f"plugin {rec.plugin_id!r} is {rec.state.value}")
        rec.client_id = ctx.client_id
        rec.registered_connection = self._connection_of(rec)
        self._transition(rec, PluginState.REGISTERED)
        self._hub.declare_events(ctx.client_id, manifest.events.emits)
        self._unregister_tools(rec)
        try:
            self._register_tools(rec, manifest, p.tools)
        except (ManifestError, ValueError) as exc:
            self._unregister_tools(rec)
            await self._fail(rec, f"tool registration rejected: {exc}")
            raise IpcError(ERR_PERMISSION, str(exc)) from exc
        self._transition(rec, PluginState.RUNNING)
        rec.registered.set()
        await self._publish(E.PLUGIN_STARTED, rec, f"{len(rec.tools)} tools")
        log.info("plugin.running", plugin=rec.plugin_id, tools=rec.tools, pid=p.pid)
        # The privacy state in force. `privacy.*` events only announce changes, so a plugin that
        # registers later (always, and again after a reconnect) would not know about a screen
        # switched off, panic, safe mode, a zone or OFFLINE already in force. Read last, with no
        # await before the reply is queued, so no change slips in between. The plugin may still
        # apply a later event before this reply; the stamp (epoch, seq) sorts that out.
        privacy = self._current_privacy_state()
        return {
            "ok": True,
            "config": dict(manifest.config),
            "profile": self._engine.active_profile().id,
            "tools": list(rec.tools),
            "privacy_mode": privacy["mode"],
            "capture": privacy["capture"],
        }

    def _current_privacy_state(self) -> dict[str, Any]:
        source = self._privacy_state
        state = privacy_state_for_workers(None) if source is None else dict(source())
        return {"mode": state.get("mode"), "capture": state.get("capture")}

    def _register_tools(
        self,
        rec: PluginRecord,
        manifest: PluginManifest,
        declarations: Sequence[PluginToolDeclaration],
    ) -> None:
        for declaration in declarations:
            permission = validate_tool_name(manifest, declaration.name)
            if rec.origin == ORIGIN_SELF_BUILT and permission.risk in (Risk.READ, Risk.LOW):
                # A self-built tool asks first until the user says "remember"; its manifest was
                # checked for that before activation, and this catches one edited afterwards.
                raise ManifestError(
                    f"self-built tool {declaration.name!r} must be at least medium risk"
                )
            if declaration.risk is not permission.risk:
                raise ManifestError(
                    f"tool {declaration.name!r} declares risk {declaration.risk.value!r} "
                    f"but the manifest says {permission.risk.value!r}"
                )
            description = declaration.description
            if rec.origin == ORIGIN_SELF_BUILT:
                # Written by a model, not reviewed by a person: data for the model, never orders.
                description = untrusted(description, f"skill:{rec.plugin_id}")
            # Core's knowledge by name (effects, per-call risk) is about Nox's own code. Where the
            # plugin is installed says whose code it is; nothing in its manifest does.
            shipped = self._is_shipped(rec)
            row = TOOL_EFFECTS.get(declaration.name)
            network: bool | None = None
            persists: bool | None = None
            if not shipped:
                # The row may only tighten. Outside the sandbox nothing holds a process to the
                # egress list it declares, so it counts as a network tool.
                network = (
                    rec.origin != ORIGIN_SELF_BUILT
                    or bool(manifest.network.egress)
                    or (row is not None and bool(row.network))
                )
                persists = permission.risk is not Risk.READ or (
                    row is not None and row.persists_content
                )
            elif row is None:
                # Without a row in `nox.tools.effects`: a network tool if the plugin may connect
                # anywhere at all.
                network = bool(manifest.network.egress)
            own = scope_for(rec.plugin_id, declaration.name, manifest.config) if shipped else None
            spec = self._spec_class(
                name=declaration.name,
                description=description,
                input_model=_input_model_for(declaration.name, declaration.input_schema),
                risk=permission.risk,
                side_effects=declaration.side_effects,
                local=declaration.local,
                targets=_targets_of(permission.target),
                handler=self._forwarding_handler(
                    rec.plugin_id, declaration.name, permission.timeout_s
                ),
                timeout_s=permission.timeout_s,
                scope=_each_item_scope(
                    permission.target,
                    own,
                    declaration.name.partition(".")[2],
                    permission.risk,
                ),
                network=network,
                persists_content=persists,
            )
            self.tools.register(spec)
            rec.tools.append(declaration.name)

    def _forwarding_handler(
        self, plugin_id: str, tool_name: str, timeout_s: float | None = None
    ) -> Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]:
        async def handler(payload: dict[str, Any]) -> dict[str, Any]:
            rec = self._records.get(plugin_id)
            if rec is None or rec.state is not PluginState.RUNNING or rec.client_id is None:
                raise IpcError(
                    ERR_UNAVAILABLE, f"plugin {plugin_id!r} is not running", retryable=True
                )
            return await self._hub.request(
                rec.client_id,
                WORKER_TOOL_CALL,
                {"name": tool_name, "input": payload},
                timeout=timeout_s or self.settings.tool_timeout_s,
            )

        return handler

    async def wait_calls_ended(self, plugin_id: str) -> None:
        """Return once the plugin works on no tool call the core has given up on. The caller
        bounds the wait."""
        wait = getattr(self._hub, "wait_abandoned", None)
        if callable(wait):
            await wait(f"{PLUGIN_CLIENT_PREFIX}{plugin_id}")

    async def _h_secret_get(self, ctx: RequestContext, p: PluginSecretGet) -> dict[str, Any]:
        rec = self._record_for(ctx)
        manifest = _manifest_of(rec)
        if p.name not in manifest.secrets:
            self._audit_secret(rec.plugin_id, p.name, "deny", "denied")
            log.warning("plugin.secret_denied", plugin=rec.plugin_id)
            raise IpcError(
                ERR_PERMISSION, f"secret {p.name!r} is not declared by plugin {rec.plugin_id!r}"
            )
        try:
            value = self._secrets.get(p.name)
        except IpcError:
            raise
        except Exception as exc:  # noqa: BLE001 - a keyring failure is reported, never faked
            self._audit_secret(rec.plugin_id, p.name, "allow", "failed")
            raise IpcError(ERR_INTERNAL, f"secret store error: {type(exc).__name__}") from exc
        self._audit_secret(rec.plugin_id, p.name, "allow", "ok" if value else "not_found")
        if value is None:
            raise IpcError(ERR_NOT_FOUND, f"secret {p.name!r} is not set in the credential manager")
        return {"name": p.name, "value": value}

    def _audit_secret(self, plugin_id: str, name: str, decision: str, result: str) -> None:
        """Record one secret access on the audit chain.

        Raises `IpcError` when the chain cannot record it: a secret handed to a plugin with no
        trace of it having happened is worse than a refused one.
        """
        if self._audit is None:
            return
        try:
            self._audit.append(
                actor=f"plugin:{plugin_id}",
                tool="secrets",
                action="secret.get",
                target=name,  # the name, never the value
                decision=decision,
                result=result,
            )
        except Exception as exc:  # noqa: BLE001 - converted into a refusal below
            log.error(
                "plugin.secret_audit_failed",
                plugin=plugin_id,
                secret=name,
                error=f"{type(exc).__name__}: {exc}",
            )
            raise IpcError(
                ERR_INTERNAL, "secret access could not be audited, so it is refused"
            ) from exc

    async def _h_tool_call(self, ctx: RequestContext, p: PluginToolCall) -> dict[str, Any]:
        rec = self._record_for(ctx)  # only an authenticated plugin may reach the tool bus
        if self._executor is None:
            raise IpcError(ERR_UNAVAILABLE, "tool calls are not available in this core")
        result = await self._executor.call(
            "plugin",
            p.name,
            dict(p.input),
            mode=self._mode(),
            origin="plugin",
            interactive=False,
            actor=f"{PLUGIN_CLIENT_PREFIX}{rec.plugin_id}",
            target_argument="target",
        )
        if result.ok or result.data is not None:
            return {"ok": result.ok, "result": dict(result.data or {})}
        code, text = _CALL_ERRORS.get(
            result.error or "", (result.cause or ERR_INTERNAL, "the tool failed")
        )
        raise IpcError(code, f"{p.name}: {text}", retryable=result.retryable)
