"""A `plugin.register` reply of a lost connection is not applied.

The connection can drop (and come back) after the reply arrived but before the waiting worker ran
on: everything was closed then, and the state the reply carries may no longer be in force. Such a
reply is discarded and the registration asked again; the plugin stays OFFLINE with nothing captured
until then.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

import pytest

from nox.core.state import PrivacyMode
from nox.plugins.manifest import parse_manifest
from nox.worker.plugin import REREGISTER_ATTEMPTS, PluginWorker
from tests.unit.plugins.conftest import VALID_MANIFEST
from tests.unit.plugins.test_worker_privacy_state import (
    ALLOWED,
    NOTHING,
    FakeClient,
    SeesPrivacy,
    _running,
    _stop,
)

OPEN = {
    "ok": True,
    "config": {"stale": True},
    "privacy_mode": "full",
    "capture": {**ALLOWED, "seq": 1},
}
CLOSED = {
    "ok": True,
    "config": {},
    "privacy_mode": "private",
    "capture": {**NOTHING, "seq": 2},
}


class _DropsDuringRegister(FakeClient):
    """The next `drops` registrations lose their connection before their reply is processed. Those
    replies still allow everything; every later one carries the state now in force."""

    def __init__(self, *, flap: bool) -> None:
        super().__init__(OPEN)
        self.flap = flap
        self.drops = 0
        self.register_calls = 0
        self.worker: Any = None

    async def request(
        self, name: str, payload: Mapping[str, Any] | None = None, *, timeout: float | None = None
    ) -> dict[str, Any]:
        reply = await super().request(name, payload, timeout=timeout)
        if name != "plugin.register":
            return reply
        self.register_calls += 1
        if self.drops:
            self.drops -= 1
            self.worker.on_connection_change(False)
            if self.flap:
                self.worker.on_connection_change(True)
            self.register_reply = CLOSED
        return reply


def _dropping(flap: bool, backoff_s: float) -> tuple[_DropsDuringRegister, PluginWorker]:
    client = _DropsDuringRegister(flap=flap)
    worker = PluginWorker(
        client=client,
        manifest=parse_manifest(VALID_MANIFEST),
        factory=SeesPrivacy,
        heartbeat_s=60,
        reregister_backoff_s=backoff_s,
    )
    client.worker = worker
    return client, worker


async def _wait_for(predicate: Any) -> None:
    for _ in range(600):
        if predicate():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("condition not reached in time")


async def test_a_reply_of_a_dropped_connection_opens_nothing() -> None:
    client, worker = _dropping(flap=False, backoff_s=30.0)
    task = await _running(worker)
    worker.on_connection_change(False)
    worker.api.config.pop("stale", None)
    client.drops = 1
    worker.on_connection_change(True)
    await _wait_for(lambda: client.register_calls == 2)
    await asyncio.sleep(0.01)
    assert worker.privacy.mode is PrivacyMode.OFFLINE
    assert worker.privacy.capture == NOTHING
    assert "stale" not in worker.api.config
    await _stop(worker, task)


@pytest.mark.parametrize("flaps", [1, REREGISTER_ATTEMPTS + 2])
async def test_after_a_flapping_connection_only_the_new_reply_counts(flaps: int) -> None:
    client, worker = _dropping(flap=True, backoff_s=0.001)
    task = await _running(worker)
    worker.on_connection_change(False)
    client.drops = flaps
    worker.on_connection_change(True)
    await _wait_for(lambda: worker._reregister_task is not None and worker._reregister_task.done())
    assert client.register_calls == 1 + flaps + 1
    assert worker.privacy.mode is PrivacyMode.PRIVATE
    assert worker.privacy.capture == NOTHING
    await _stop(worker, task)


async def test_a_connection_that_flaps_during_the_first_registration_registers_again() -> None:
    client, worker = _dropping(flap=True, backoff_s=0.001)
    client.drops = 1
    task = await _running(worker)
    await _wait_for(lambda: worker.status == "running")
    assert client.register_calls == 2
    assert worker.plugin.seen_at_start == (PrivacyMode.PRIVATE, NOTHING)
    await _stop(worker, task)
