"""A plugin worker knows nothing about privacy until the core has told it, and assumes the worst.

`privacy.capture_changed` and `privacy.mode_changed` are only published when something changes. A
plugin worker connects after the core started, so it never saw the state the core booted with.
The `plugin.register` reply now carries that state (mode and every capture kind), the worker's
`PrivacyView` starts at the strictest setting (OFFLINE, nothing captured) until it arrives, an
event older than the state the worker already has is ignored, and a lost connection closes
everything again until the next registration answers.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

import pytest

from nox.core.events import E
from nox.core.state import PrivacyMode
from nox.ipc.protocol import Envelope, Kind, Source
from nox.plugins.api import PrivacyView
from nox.plugins.manifest import parse_manifest
from nox.worker.plugin import PluginWorker
from tests.unit.plugins.conftest import VALID_MANIFEST

ALLOWED = {"microphone": True, "camera": True, "screen": True, "cloud": True}
NOTHING = {"microphone": False, "camera": False, "screen": False, "cloud": False}


# ---- the view on its own -------------------------------------------------------------------------


def test_a_fresh_view_is_offline_and_captures_nothing() -> None:
    view = PrivacyView()
    assert view.mode is PrivacyMode.OFFLINE
    assert view.capture == NOTHING
    assert not any(view.allows_capture(kind) for kind in NOTHING)


def test_the_registration_sets_mode_and_every_capture_kind() -> None:
    view = PrivacyView()
    view.apply_registration(
        {
            "privacy_mode": "private",
            "capture": {"microphone": True, "camera": False, "screen": True, "cloud": False},
        }
    )
    assert view.mode is PrivacyMode.PRIVATE
    assert view.allows_capture("microphone") and view.allows_capture("screen")
    assert not view.allows_capture("camera") and not view.allows_capture("cloud")


@pytest.mark.parametrize(
    "reply",
    [
        {},
        {"privacy_mode": "warp-speed", "capture": "everything"},
        {"privacy_mode": None, "capture": {"screen": "yes", "microphone": 1}},
    ],
)
def test_a_missing_or_unclear_registration_answer_stays_closed(reply: dict[str, Any]) -> None:
    view = PrivacyView()
    view.apply_registration(reply)
    assert view.mode is PrivacyMode.OFFLINE
    assert view.capture == NOTHING


def test_an_event_older_than_the_state_held_is_ignored() -> None:
    view = PrivacyView()
    view.apply_registration({"privacy_mode": "balanced", "capture": {**NOTHING, "seq": 10}})
    assert view.apply_capture_event({**ALLOWED, "seq": 9}) is False
    assert view.apply_capture_event({**ALLOWED, "seq": 10}) is False
    assert view.capture == NOTHING
    assert view.apply_capture_event({**ALLOWED, "seq": 11}) is True
    assert view.capture == ALLOWED


def test_an_event_without_a_sequence_number_can_close_but_never_open() -> None:
    view = PrivacyView()
    view.apply_registration({"privacy_mode": "balanced", "capture": {**NOTHING, "seq": 1}})
    view.apply_capture_event(ALLOWED)
    assert view.capture == NOTHING

    view.apply_capture_event({**ALLOWED, "seq": 2})
    view.apply_capture_event({**ALLOWED, "screen": False})
    assert view.allows_capture("microphone") and not view.allows_capture("screen")


def test_a_restarted_core_is_a_new_baseline_even_with_a_lower_sequence_number() -> None:
    """A restarted core counts from one again under a new epoch; its reply is the state in force,
    with or without the lost connection in between."""
    view = PrivacyView()
    view.apply_registration(
        {"privacy_mode": "balanced", "capture": {**NOTHING, "seq": 500, "epoch": "core-a"}}
    )
    view.apply_registration(
        {"privacy_mode": "balanced", "capture": {**ALLOWED, "seq": 3, "epoch": "core-b"}}
    )
    assert view.capture == ALLOWED
    view.apply_capture_event({**NOTHING, "seq": 4, "epoch": "core-b"})
    assert view.capture == NOTHING

    view.close()
    view.apply_registration(
        {"privacy_mode": "balanced", "capture": {**ALLOWED, "seq": 1, "epoch": "core-c"}}
    )
    assert view.capture == ALLOWED
    view.apply_capture_event({**NOTHING, "seq": 2, "epoch": "core-c"})
    assert view.capture == NOTHING


# ---- the reply can be overtaken too ------------------------------------------------------------
#
# The reply resolves a future; events run as their own tasks. An event the core sent right after
# the reply (seq N+1) can therefore be applied before the reply (seq N). The older reply must not
# undo it.


def test_an_event_newer_than_the_reply_that_ran_first_stays_in_force() -> None:
    view = PrivacyView()
    view.apply_capture_event({**NOTHING, "seq": 11, "epoch": "core"})
    view.apply_registration(
        {"privacy_mode": "balanced", "capture": {**ALLOWED, "seq": 10, "epoch": "core"}}
    )
    assert view.capture == NOTHING
    view.apply_capture_event({**ALLOWED, "seq": 11, "epoch": "core"})
    assert view.capture == NOTHING  # not newer than what is in force
    view.apply_capture_event({**ALLOWED, "seq": 12, "epoch": "core"})
    assert view.capture == ALLOWED


def test_a_newer_event_that_ran_first_may_also_open_once_the_reply_confirms_it() -> None:
    """Before the reply nothing opens; the newer event's state applies once the reply (same core,
    older number) has arrived."""
    view = PrivacyView()
    view.apply_capture_event({**ALLOWED, "seq": 11, "epoch": "core"})
    assert view.capture == NOTHING
    view.apply_registration(
        {"privacy_mode": "balanced", "capture": {**NOTHING, "seq": 10, "epoch": "core"}}
    )
    assert view.capture == ALLOWED


def test_events_before_the_first_reply_can_only_close() -> None:
    view = PrivacyView()
    view.apply_capture_event({**ALLOWED, "seq": 1, "epoch": "core"})
    assert view.capture == NOTHING
    view.apply_mode_event({"previous": "offline", "current": "full", "seq": 2, "epoch": "core"})
    assert view.mode is PrivacyMode.OFFLINE


def test_an_older_reply_on_a_live_session_changes_nothing() -> None:
    view = PrivacyView()
    view.apply_registration(
        {"privacy_mode": "balanced", "capture": {**ALLOWED, "seq": 5, "epoch": "core"}}
    )
    view.apply_capture_event({**NOTHING, "seq": 7, "epoch": "core"})
    view.apply_mode_event({"previous": "balanced", "current": "private", "seq": 8, "epoch": "core"})
    # A reply read at seq 6 (re-registration on the same session) is older than both.
    view.apply_registration(
        {"privacy_mode": "full", "capture": {**ALLOWED, "seq": 6, "epoch": "core"}}
    )
    assert view.capture == NOTHING
    assert view.mode is PrivacyMode.PRIVATE


def test_an_event_from_another_core_instance_can_only_close() -> None:
    view = PrivacyView()
    view.apply_registration(
        {"privacy_mode": "balanced", "capture": {**NOTHING, "seq": 5, "epoch": "core-a"}}
    )
    view.apply_capture_event({**ALLOWED, "seq": 99, "epoch": "core-b"})
    assert view.capture == NOTHING


def test_a_mode_event_newer_than_the_reply_that_ran_first_stays_in_force() -> None:
    view = PrivacyView()
    view.apply_mode_event({"previous": "balanced", "current": "offline", "seq": 11, "epoch": "e"})
    view.apply_registration(
        {"privacy_mode": "balanced", "capture": {**ALLOWED, "seq": 10, "epoch": "e"}}
    )
    assert view.mode is PrivacyMode.OFFLINE


def test_an_older_mode_event_never_relaxes_the_mode() -> None:
    view = PrivacyView()
    view.apply_registration(
        {"privacy_mode": "private", "capture": {**ALLOWED, "seq": 10, "epoch": "e"}}
    )
    assert view.apply_mode_event({"current": "full", "seq": 9, "epoch": "e"}) is False
    assert view.mode is PrivacyMode.PRIVATE
    assert view.apply_mode_event({"current": "balanced", "seq": 12, "epoch": "e"}) is True
    assert view.mode is PrivacyMode.BALANCED


def test_a_mode_event_without_a_number_can_only_tighten() -> None:
    view = PrivacyView()
    view.apply_registration(
        {"privacy_mode": "balanced", "capture": {**ALLOWED, "seq": 1, "epoch": "e"}}
    )
    view.apply_mode_event({"current": "full"})
    assert view.mode is PrivacyMode.BALANCED
    view.apply_mode_event({"current": "private"})
    assert view.mode is PrivacyMode.PRIVATE
    view.apply_mode_event({"current": "balanced"})
    assert view.mode is PrivacyMode.PRIVATE


def test_listeners_hear_every_change_and_close() -> None:
    view = PrivacyView()
    heard: list[dict[str, bool]] = []
    unsubscribe = view.on_capture(lambda capture: heard.append(dict(capture)))
    view.apply_registration({"privacy_mode": "full", "capture": {**ALLOWED, "seq": 1}})
    view.close()
    assert heard == [ALLOWED, NOTHING]
    assert view.mode is PrivacyMode.OFFLINE
    unsubscribe()
    view.apply_registration({"privacy_mode": "full", "capture": ALLOWED})
    assert len(heard) == 2


# ---- inside the worker ---------------------------------------------------------------------------


class FakeClient:
    """`IpcClient` shape: records requests and lets a test deliver events."""

    def __init__(self, register_reply: dict[str, Any]) -> None:
        self.register_reply = register_reply
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.event_handlers: list[tuple[str, Any]] = []
        self.request_handlers: dict[str, Any] = {}
        self.on_register: Any = None
        self.closed = False

    async def connect(self) -> None:
        return None

    async def close(self) -> None:
        self.closed = True

    async def subscribe(self, patterns: Any, handler: Any = None) -> list[str]:
        return list(patterns)

    def handle(self, name: str, handler: Any) -> None:
        self.request_handlers[name] = handler

    def on(self, name_glob: str, handler: Any) -> Any:
        entry = (name_glob, handler)
        self.event_handlers.append(entry)
        return lambda: self.event_handlers.remove(entry)

    async def request(
        self, name: str, payload: Mapping[str, Any] | None = None, *, timeout: float | None = None
    ) -> dict[str, Any]:
        self.requests.append((name, dict(payload or {})))
        if name == "plugin.register":
            if self.on_register is not None:
                await self.on_register()
            return dict(self.register_reply)
        return {"ok": True}

    async def send_event(
        self, name: str, payload: Mapping[str, Any] | None = None, *, corr: str | None = None
    ) -> None:
        return None

    async def deliver(self, name: str, payload: dict[str, Any]) -> None:
        env = Envelope(
            kind=Kind.EVENT, name=name, src=Source(role="core", id="core"), payload=payload
        )
        for pattern, handler in list(self.event_handlers):
            if pattern == name or (pattern.endswith("*") and name.startswith(pattern[:-1])):
                result = handler(env)
                if result is not None:
                    await result


class SeesPrivacy:
    """A plugin that records what it saw when its `start` ran."""

    def __init__(self, api: Any) -> None:
        self.api = api
        self.seen_at_start: tuple[PrivacyMode, dict[str, bool]] | None = None

    async def start(self) -> None:
        self.seen_at_start = (self.api.privacy.mode, self.api.privacy.capture)


def _worker(client: FakeClient) -> PluginWorker:
    manifest = parse_manifest(VALID_MANIFEST)
    return PluginWorker(client=client, manifest=manifest, factory=SeesPrivacy, heartbeat_s=60)


async def _running(worker: PluginWorker) -> asyncio.Task[None]:
    task = asyncio.create_task(worker.run())
    for _ in range(200):
        if worker.status == "running" and getattr(worker.plugin, "seen_at_start", None):
            break
        await asyncio.sleep(0.005)
    return task


async def _stop(worker: PluginWorker, task: asyncio.Task[None]) -> None:
    worker.request_stop()
    await asyncio.wait_for(task, timeout=5)


async def test_the_plugin_starts_with_the_state_the_core_handed_over() -> None:
    client = FakeClient(
        {"ok": True, "config": {}, "privacy_mode": "private", "capture": {**ALLOWED, "seq": 7}}
    )
    worker = _worker(client)
    assert worker.privacy.mode is PrivacyMode.OFFLINE  # before the core has answered
    task = await _running(worker)
    assert worker.plugin.seen_at_start == (PrivacyMode.PRIVATE, ALLOWED)
    assert worker.privacy is worker.api.privacy  # one view: the egress guard reads the same one
    await _stop(worker, task)


async def test_a_core_that_says_nothing_leaves_the_plugin_offline_and_blind() -> None:
    client = FakeClient({"ok": True, "config": {}})
    worker = _worker(client)
    task = await _running(worker)
    assert worker.plugin.seen_at_start == (PrivacyMode.OFFLINE, NOTHING)
    await _stop(worker, task)


async def test_capture_events_reach_the_view_in_order() -> None:
    client = FakeClient(
        {"ok": True, "config": {}, "privacy_mode": "balanced", "capture": {**NOTHING, "seq": 5}}
    )
    worker = _worker(client)
    task = await _running(worker)
    await client.deliver(E.PRIVACY_CAPTURE_CHANGED, {**ALLOWED, "seq": 4})
    assert worker.privacy.capture == NOTHING
    await client.deliver(E.PRIVACY_CAPTURE_CHANGED, {**ALLOWED, "seq": 6})
    assert worker.privacy.capture == ALLOWED
    await _stop(worker, task)


async def test_an_event_that_arrived_before_the_reply_does_not_override_it() -> None:
    client = FakeClient(
        {"ok": True, "config": {}, "privacy_mode": "balanced", "capture": {**NOTHING, "seq": 9}}
    )

    async def early_event() -> None:
        await client.deliver(E.PRIVACY_CAPTURE_CHANGED, {**ALLOWED, "seq": 8})

    client.on_register = early_event
    worker = _worker(client)
    task = await _running(worker)
    assert worker.plugin.seen_at_start == (PrivacyMode.BALANCED, NOTHING)
    await _stop(worker, task)


async def test_a_lost_connection_closes_everything_and_a_reconnect_asks_again() -> None:
    client = FakeClient(
        {"ok": True, "config": {}, "privacy_mode": "balanced", "capture": {**ALLOWED, "seq": 1}}
    )
    worker = _worker(client)
    task = await _running(worker)
    assert worker.privacy.capture == ALLOWED

    worker.on_connection_change(False)
    assert worker.privacy.capture == NOTHING
    assert worker.privacy.mode is PrivacyMode.OFFLINE

    # The core came back with the screen switched off in the meantime.
    client.register_reply = {
        "ok": True,
        "config": {},
        "privacy_mode": "balanced",
        "capture": {**ALLOWED, "screen": False, "seq": 1},
    }
    worker.on_connection_change(True)
    for _ in range(200):
        if worker.privacy.allows_capture("microphone"):
            break
        await asyncio.sleep(0.005)
    registrations = [name for name, _ in client.requests if name == "plugin.register"]
    assert len(registrations) == 2
    assert worker.privacy.mode is PrivacyMode.BALANCED
    assert worker.privacy.allows_capture("microphone")
    assert not worker.privacy.allows_capture("screen")
    await _stop(worker, task)


async def test_the_first_connect_does_not_register_twice() -> None:
    client = FakeClient({"ok": True, "config": {}, "privacy_mode": "balanced", "capture": ALLOWED})
    worker = _worker(client)
    worker.on_connection_change(True)  # the client's own connect, before run() registered
    task = await _running(worker)
    await asyncio.sleep(0.02)
    assert [name for name, _ in client.requests].count("plugin.register") == 1
    await _stop(worker, task)


async def test_mode_events_reach_the_view_in_order() -> None:
    client = FakeClient(
        {
            "ok": True,
            "config": {},
            "privacy_mode": "private",
            "capture": {**NOTHING, "seq": 5, "epoch": "e"},
        }
    )
    worker = _worker(client)
    task = await _running(worker)
    await client.deliver(
        E.PRIVACY_MODE_CHANGED, {"previous": "x", "current": "full", "seq": 4, "epoch": "e"}
    )
    assert worker.privacy.mode is PrivacyMode.PRIVATE
    await client.deliver(
        E.PRIVACY_MODE_CHANGED, {"previous": "x", "current": "full", "seq": 6, "epoch": "e"}
    )
    assert worker.privacy.mode is PrivacyMode.FULL
    await _stop(worker, task)


async def test_the_plugin_worker_reconnects_on_its_own(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:  # noqa: ANN001
    """After a dropped connection the plugin must not stay offline for good: the client reconnects
    with backoff, and the reconnect registers again (see the test above)."""
    import nox.ipc.client as ipc_client
    from nox.worker import plugin as plugin_module

    seen: dict[str, Any] = {}

    class _StopError(Exception):
        pass

    class _Client:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            seen.update(kwargs)
            raise _StopError

    manifest = parse_manifest(VALID_MANIFEST)
    monkeypatch.setattr(ipc_client, "IpcClient", _Client)
    monkeypatch.setattr(plugin_module, "load_manifest", lambda *_a, **_k: manifest)
    monkeypatch.setattr(plugin_module, "load_entry", lambda *_a, **_k: SeesPrivacy)
    with pytest.raises(_StopError):
        await plugin_module.run_plugin_worker("demo", "ws://127.0.0.1:1/ws", "token")
    assert seen["reconnect"] is True
    assert callable(seen["on_connection_change"])


# ---- events from a core that is gone -------------------------------------------------------------


def test_a_stale_event_of_the_old_core_does_not_hide_the_new_cores_newer_event() -> None:
    """After a reconnect an event of the old connection can still run as a task. Then the restarted
    core says "closed" (seq 2) before its reply (seq 1, "open") is applied: closed must win."""
    view = PrivacyView()
    view.apply_registration(
        {"privacy_mode": "balanced", "capture": {**ALLOWED, "seq": 90, "epoch": "old"}}
    )
    view.close()
    view.apply_capture_event({**ALLOWED, "seq": 99, "epoch": "old"})
    view.apply_capture_event({**NOTHING, "seq": 2, "epoch": "new"})
    view.apply_registration(
        {"privacy_mode": "balanced", "capture": {**ALLOWED, "seq": 1, "epoch": "new"}}
    )
    assert view.capture == NOTHING


def test_a_remembered_event_of_another_core_never_replaces_the_reply() -> None:
    view = PrivacyView()
    view.apply_capture_event({**ALLOWED, "seq": 99, "epoch": "old"})
    view.apply_registration(
        {"privacy_mode": "balanced", "capture": {**NOTHING, "seq": 1, "epoch": "new"}}
    )
    assert view.capture == NOTHING


def test_an_unnumbered_close_before_the_reply_still_closes_after_it() -> None:
    """Nothing says how old it is, so in doubt it only closes, also over the reply."""
    view = PrivacyView()
    view.apply_capture_event({**ALLOWED, "screen": False})
    view.apply_registration(
        {"privacy_mode": "balanced", "capture": {**ALLOWED, "seq": 1, "epoch": "core"}}
    )
    assert view.allows_capture("microphone") and not view.allows_capture("screen")


def test_after_the_reply_an_event_of_the_old_core_can_only_close() -> None:
    view = PrivacyView()
    view.apply_registration(
        {"privacy_mode": "balanced", "capture": {**ALLOWED, "seq": 1, "epoch": "new"}}
    )
    view.apply_capture_event({**ALLOWED, "screen": False, "seq": 99, "epoch": "old"})
    assert view.allows_capture("microphone") and not view.allows_capture("screen")
    view.apply_mode_event({"current": "offline", "seq": 99, "epoch": "old"})
    assert view.mode is PrivacyMode.OFFLINE


# ---- a failed re-registration --------------------------------------------------------------------


class _FlakyRegister(FakeClient):
    def __init__(self, failures: int, register_reply: dict[str, Any]) -> None:
        super().__init__(register_reply)
        self.failures = failures
        self.register_calls = 0

    async def request(
        self, name: str, payload: Mapping[str, Any] | None = None, *, timeout: float | None = None
    ) -> dict[str, Any]:
        if name == "plugin.register":
            self.register_calls += 1
            if self.register_calls > 1 and self.failures:
                self.failures -= 1
                raise RuntimeError("core busy")
        return await super().request(name, payload, timeout=timeout)


async def test_a_failed_reregistration_is_tried_again_with_backoff() -> None:
    reply = {"ok": True, "config": {}, "privacy_mode": "balanced", "capture": {**ALLOWED, "seq": 1}}
    client = _FlakyRegister(2, reply)
    worker = PluginWorker(
        client=client,
        manifest=parse_manifest(VALID_MANIFEST),
        factory=SeesPrivacy,
        heartbeat_s=60,
        reregister_backoff_s=0.01,
    )
    task = await _running(worker)
    worker.on_connection_change(False)
    worker.on_connection_change(True)
    for _ in range(300):
        if worker.privacy.allows_capture("microphone"):
            break
        await asyncio.sleep(0.01)
    assert client.register_calls == 4  # the first registration, two failures, one success
    assert worker.privacy.capture == ALLOWED
    await _stop(worker, task)


async def test_reregistration_gives_up_after_a_bounded_number_of_tries() -> None:
    from nox.worker.plugin import REREGISTER_ATTEMPTS

    reply = {"ok": True, "config": {}, "privacy_mode": "balanced", "capture": ALLOWED}
    client = _FlakyRegister(1000, reply)
    worker = PluginWorker(
        client=client,
        manifest=parse_manifest(VALID_MANIFEST),
        factory=SeesPrivacy,
        heartbeat_s=60,
        reregister_backoff_s=0.001,
    )
    task = await _running(worker)
    worker.on_connection_change(False)
    worker.on_connection_change(True)
    for _ in range(300):
        if worker._reregister_task is not None and worker._reregister_task.done():
            break
        await asyncio.sleep(0.01)
    assert client.register_calls == 1 + REREGISTER_ATTEMPTS
    assert worker.privacy.capture == NOTHING and worker.privacy.mode is PrivacyMode.OFFLINE
    await _stop(worker, task)
