"""Plugin worker process (`python -m nox.worker --plugin <id>`).

Loads `plugins/<id>/manifest.yaml`, imports the manifest's `entry` (`package:callable`), builds a
`PluginApi` scoped to that manifest and calls `create(api)`. Then it registers with the core
(`plugin.register`, declaring the tools the plugin registered during `create`), heartbeats like any
other worker, answers `tool.call` from the core and stops within the kill switch's two-second ack
window on `plugin.stop`. This module owns one plugin process; it owns none of the voice path.

Privacy fails closed here: the plugin's `PrivacyView` is OFFLINE with nothing captured until the
`plugin.register` reply hands over the state in force, `privacy.capture_changed` events after that
are applied in order (`seq`), a lost connection closes everything again, and a reconnect registers
again and takes the state anew; a registration that fails is retried a few times with backoff.
"""

from __future__ import annotations

import asyncio
import importlib
import os
import sys
from pathlib import Path
from typing import Any

from nox import paths
from nox.core.events import E
from nox.core.logging import get_logger
from nox.ipc.protocol import Envelope
from nox.plugins.api import PluginApi, PluginApiError, PrivacyView
from nox.plugins.manifest import (
    MANIFEST_FILE,
    PANIC_ACTION_ENV,
    PluginManifest,
    load_manifest,
)
from nox.util.aio import maybe_await
from nox.voice.engine_status import loggable_error
from nox.worker.heartbeat import heartbeat_loop
from nox.worker.link import Link, register_first

log = get_logger(__name__)

HEARTBEAT_S = 2.0
#: How often a re-registration after a reconnect is tried before waiting for the next reconnect,
#: and the first wait; each wait doubles, capped at `REREGISTER_BACKOFF_MAX_S`.
REREGISTER_ATTEMPTS = 5
REREGISTER_BACKOFF_S = 0.5
REREGISTER_BACKOFF_MAX_S = 8.0
#: How long a plugin's `before_panic_stop` may take; the core waits longer than that for the
#: acknowledgement of `plugin.stop` before it terminates the worker.
PANIC_ACTION_TIMEOUT_S = 1.0
#: A panicked worker waits this long for `plugin.stop` after its action, then ends by itself.
PANIC_STOP_GRACE_S = 5.0
REPO_ROOT = paths.REPO_ROOT


def plugins_dir() -> Path:
    """`NOX_PLUGINS_DIR` (set by the core when it spawns us) or `<repo>/plugins`."""
    configured = os.environ.get("NOX_PLUGINS_DIR")
    return Path(configured) if configured else REPO_ROOT / "plugins"


def load_entry(manifest: PluginManifest, plugin_dir: Path) -> Any:
    """Import `manifest.entry` (`package.module:callable`) from `plugins/<id>/src`.

    The plugin's source directory is appended to `sys.path`, never prepended: a plugin that ships
    `src/asyncio.py` or its own `src/nox/` must not be able to shadow the standard library or the
    core inside its own worker process.
    """
    src = plugin_dir / "src"
    if src.is_dir() and str(src) not in sys.path:
        sys.path.append(str(src))
    module_name, _, attribute = manifest.entry.partition(":")
    try:
        module = importlib.import_module(module_name)
    except ImportError as exc:
        raise PluginApiError(
            f"cannot import plugin entry {manifest.entry!r}: {loggable_error(exc)}"
        ) from exc
    factory = getattr(module, attribute, None)
    if not callable(factory):
        raise PluginApiError(f"plugin entry {manifest.entry!r} is not callable")
    return factory


class PluginWorker:
    """Hosts exactly one plugin; all boundaries are enforced by its `PluginApi`/the core."""

    def __init__(
        self,
        *,
        client: Any,
        manifest: PluginManifest,
        factory: Any,
        heartbeat_s: float = HEARTBEAT_S,
        api: PluginApi | None = None,
        reregister_backoff_s: float = REREGISTER_BACKOFF_S,
        panic_action: bool = False,
    ) -> None:
        self.client = client
        self.manifest = manifest
        self.factory = factory
        self.heartbeat_s = heartbeat_s
        self.api = api or PluginApi(manifest=manifest, client=client, privacy=PrivacyView())
        #: The same view the plugin's egress guard and capture gates read.
        self.privacy: PrivacyView = self.api.privacy
        self.plugin: Any = None
        self.status = "starting"
        self._stop = asyncio.Event()
        #: Whether the core lets this plugin act on a panic (`PANIC_ACTION_ENV`).
        self._may_act_on_panic = panic_action
        #: What the plugin does about a panic before it is stopped; its outcome.
        self._panic_action: asyncio.Task[str] | None = None
        self._heartbeat_task: asyncio.Task[None] | None = None
        self._registered_once = False
        self._reregister_task: asyncio.Task[None] | None = None
        self._link = Link()
        self.reregister_backoff_s = reregister_backoff_s

    # -- inbound -----------------------------------------------------------------------------

    def _register_handlers(self) -> None:
        self.client.handle("tool.call", self._on_tool_call)
        self.client.handle("plugin.stop", self._on_plugin_stop)
        self.client.on(E.PRIVACY_MODE_CHANGED, self._on_privacy_mode)
        self.client.on(E.PRIVACY_CAPTURE_CHANGED, self._on_capture_changed)
        self.client.on(E.SECURITY_KILL_SWITCH, self._on_kill_switch)
        self.client.on(E.SYSTEM_STOPPING, self._on_system_stopping)

    async def _on_tool_call(self, payload: dict[str, Any], _req: Any = None) -> dict[str, Any]:
        name = str(payload.get("name", ""))
        data = payload.get("input") or {}
        if not isinstance(data, dict):
            raise ValueError("tool.call input must be an object")
        return await self.api.tools.call(name, data)

    async def _on_plugin_stop(self, payload: dict[str, Any], _req: Any = None) -> dict[str, Any]:
        reason = str(payload.get("reason", "stop"))
        log.warning("plugin.stop_requested", plugin=self.manifest.id, reason=reason)
        self.status = "stopping"
        if reason == "panic" and self._may_act_on_panic:
            self._start_panic_action()
        outcome = ""
        if self._panic_action is not None:  # acknowledged only once it is over
            outcome = await asyncio.shield(self._panic_action)
        self._stop.set()
        return {"ok": True, "plugin_id": self.manifest.id, "panic": outcome}

    def _start_panic_action(self) -> None:
        if self._panic_action is None:
            self._panic_action = asyncio.create_task(self._run_panic_action())

    async def _run_panic_action(self) -> str:
        """The plugin's last word on a panic: "ok", "failed" (which it has reported itself),
        "timeout", "error", or "" when it has none."""
        action = getattr(self.plugin, "before_panic_stop", None)
        if action is None:
            return ""
        try:
            async with asyncio.timeout(PANIC_ACTION_TIMEOUT_S):
                done = await maybe_await(action())
        except TimeoutError:
            log.warning("plugin.panic_action_timeout", plugin=self.manifest.id)
            return "timeout"
        except Exception as exc:  # noqa: BLE001 - the stop goes on whatever the plugin does
            log.warning(
                "plugin.panic_action_failed", plugin=self.manifest.id, error=loggable_error(exc)
            )
            return "error"
        return "ok" if done else "failed"

    async def _on_privacy_mode(self, env: Envelope) -> None:
        if not self.privacy.apply_mode_event(env.payload):
            log.info("plugin.mode_event_overtaken", plugin=self.manifest.id)

    async def _on_capture_changed(self, env: Envelope) -> None:
        if not self.privacy.apply_capture_event(env.payload):
            log.info("plugin.capture_event_overtaken", plugin=self.manifest.id)

    async def _on_kill_switch(self, env: Envelope) -> None:
        self.status = "safe_mode"
        if env.payload.get("panic") is not True or not self._may_act_on_panic:
            self._stop.set()
            return
        # `plugin.stop` ends the worker; the timer only if the core never sends it.
        self._start_panic_action()
        assert self._panic_action is not None
        loop = asyncio.get_running_loop()
        self._panic_action.add_done_callback(
            lambda _: loop.call_later(PANIC_STOP_GRACE_S, self._stop.set)
        )

    async def _on_system_stopping(self, _env: Envelope) -> None:
        self._stop.set()

    # -- lifecycle ---------------------------------------------------------------------------

    async def _heartbeat_loop(self) -> None:
        await heartbeat_loop(
            self.client,
            self._stop,
            status=lambda: self.status,
            interval_s=self.heartbeat_s,
            log_event="plugin.heartbeat_failed",
            plugin=self.manifest.id,
        )

    async def run(self) -> None:
        self._register_handlers()
        await self.client.connect()
        patterns = sorted(
            {"security.*", "privacy.*", "system.stopping", *self.manifest.events.listens}
        )
        await self.client.subscribe(patterns)
        # `create(api)` registers tools/handlers; events may only be emitted after `plugin.register`
        # has declared the plugin's namespaces to the hub, i.e. from `start()` onwards.
        self.plugin = plugin = await maybe_await(self.factory(self.api))
        await register_first(
            self._link,
            self._register,
            attempts=REREGISTER_ATTEMPTS,
            backoff_s=self.reregister_backoff_s,
            backoff_max_s=REREGISTER_BACKOFF_MAX_S,
        )
        self._registered_once = True
        self._heartbeat_task = asyncio.create_task(
            self._heartbeat_loop(), name=f"plugin-heartbeat-{self.manifest.id}"
        )
        self.status = "running"
        await self._call_plugin(plugin, "start")
        log.info("plugin.worker_running", plugin=self.manifest.id, tools=self.api.tools.names())
        try:
            await self._stop.wait()
        finally:
            await self.shutdown()

    async def _register(self) -> dict[str, Any]:
        asked_on = self._link.generation
        response: dict[str, Any] = await self.client.request(
            "plugin.register",
            {
                "plugin_id": self.manifest.id,
                "version": self.manifest.version,
                "pid": os.getpid(),
                "tools": self.api.tools.declarations(),
            },
        )
        self._link.ensure_current(asked_on)  # a reply of a lost connection opens nothing
        # Not necessarily applied before every event: the reply resumes this waiting request while
        # each event runs as its own task, so an event sent right after the reply may already have
        # been applied. The view keeps both in order by their stamp; this reply cannot undo it.
        self.privacy.apply_registration(response)
        config = response.get("config")
        if isinstance(config, dict):
            self.api.config.update(config)
        return response

    def on_connection_change(self, connected: bool) -> None:
        """IpcClient connection hook (sync). Without a core nobody can say what is allowed, so a
        lost connection closes everything; a new connection after the first registration registers
        again, which hands over the state in force anew."""
        self._link.changed(connected)
        if not connected:
            self.privacy.close()
            # The core has failed its calls and can no longer cancel them.
            cancel = getattr(self.client, "cancel_inbound", None)
            if callable(cancel):
                cancel()
            return
        if not self._registered_once:
            return  # the first connect: `run()` registers itself
        pending = self._reregister_task
        if pending is not None and not pending.done():
            return
        self._reregister_task = asyncio.get_running_loop().create_task(
            self._reregister(), name=f"plugin-reregister-{self.manifest.id}"
        )

    async def _reregister(self) -> None:
        """Register again after a reconnect, a few times with backoff if the core does not answer.

        The plugin stays OFFLINE with nothing captured until a registration succeeds (the core's
        health line says `plugin_not_registered`). After the last attempt it stays closed until the
        next reconnect instead of retrying forever against a core that keeps refusing."""
        patterns = sorted(
            {"security.*", "privacy.*", "system.stopping", *self.manifest.events.listens}
        )
        delay = self.reregister_backoff_s
        attempt, seen = 0, self._link.generation
        while True:
            attempt += 1
            try:
                await self.client.subscribe(patterns)
                await self._register()
            except Exception as exc:  # noqa: BLE001 - retried below, closed meanwhile
                if seen != self._link.generation:
                    # This task also covers the newer connection, which gets its own tries.
                    seen, attempt = self._link.generation, 0
                last = attempt == REREGISTER_ATTEMPTS
                log.warning(
                    "plugin.reregister_failed",
                    plugin=self.manifest.id,
                    error=loggable_error(exc),
                    attempt=attempt,
                    retry_in_s=None if last else delay,
                )
                if last:
                    return
                await asyncio.sleep(delay)
                delay = min(delay * 2, REREGISTER_BACKOFF_MAX_S)
                continue
            log.info("plugin.reregistered", plugin=self.manifest.id, attempt=attempt)
            return

    @staticmethod
    async def _call_plugin(plugin: Any, hook: str) -> None:
        """Call an optional `start`/`stop` hook, whether the plugin defined it `def` or `async`."""
        fn = getattr(plugin, hook, None)
        if fn is None:
            return
        await maybe_await(fn())

    def request_stop(self) -> None:
        self._stop.set()

    async def shutdown(self) -> None:
        self.status = "stopping"
        self._stop.set()
        if self._panic_action is not None:
            await asyncio.wait({self._panic_action})
        if self.plugin is not None:
            try:
                await self._call_plugin(self.plugin, "stop")
            except Exception as exc:  # noqa: BLE001 - a failing plugin must not block shutdown
                log.warning(
                    "plugin.stop_failed", plugin=self.manifest.id, error=loggable_error(exc)
                )
        for task in (self._heartbeat_task, self._reregister_task):
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self._heartbeat_task = None
        self._reregister_task = None
        await self.client.close()


async def run_plugin_worker(plugin_id: str, hub_url: str, token: str) -> int:
    """Process entry point for `python -m nox.worker --plugin <id>`.

    Returns 0 for a clean stop and 1 when the worker ended abnormally, so the supervisor can tell
    a requested shutdown from a crash.
    """
    from nox.ipc.client import IpcClient

    directory = plugins_dir() / plugin_id
    panic_action = os.environ.get(PANIC_ACTION_ENV) == "1"  # read before the plugin's code runs
    manifest = load_manifest(directory / MANIFEST_FILE, expected_id=plugin_id)
    factory = load_entry(manifest, directory)
    client = IpcClient(
        hub_url,
        token,
        "plugin",
        f"plugin:{plugin_id}",
        client_version="0.1.0",
        request_timeout_s=30.0,
        # A dropped connection is retried with backoff; every new connection registers again and
        # takes the privacy state anew (OFFLINE and nothing captured in between).
        reconnect=True,
        on_connection_change=lambda connected: worker.on_connection_change(connected),
    )
    worker = PluginWorker(
        client=client, manifest=manifest, factory=factory, panic_action=panic_action
    )
    try:
        await worker.run()
    except (KeyboardInterrupt, asyncio.CancelledError):
        await worker.shutdown()
        return 1
    return 0
