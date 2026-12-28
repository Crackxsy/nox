"""A `worker.register` reply of a lost connection is not applied.

The connection can drop (and come back) after the reply arrived but before the waiting worker ran
on: everything was closed then, and the state the reply carries may no longer be in force. Such a
reply is discarded and the registration asked again; the worker stays closed until then.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from nox.worker.main import REREGISTER_ATTEMPTS
from tests.unit.voice.conftest import FakeIpcClient, settle
from tests.unit.voice.test_worker_capture_order import (
    ALLOWED,
    FORBIDDEN,
    _registered,
    _stop,
    _wait_for,
    _worker,
)


class _DropsDuringRegister(FakeIpcClient):
    """The next `drops` registrations lose their connection before their reply is processed. Those
    replies still allow the microphone; every later one carries `after`, the state now in force."""

    def __init__(self, *, flap: bool, after: dict[str, Any]) -> None:
        super().__init__(register_response=_registered({**ALLOWED, "seq": 1}))
        self.flap = flap
        self.after = after
        self.drops = 0
        self.register_calls = 0
        self.worker: Any = None

    async def request(
        self, name: str, payload: Any = None, *, timeout: float | None = None
    ) -> dict[str, Any]:
        reply = await super().request(name, payload, timeout=timeout)
        if name != "worker.register":
            return reply
        self.register_calls += 1
        if self.drops:
            self.drops -= 1
            self.worker.on_connection_change(False)
            if self.flap:
                self.worker.on_connection_change(True)
            self.register_response = _registered(self.after)
        return reply


async def test_a_reply_of_a_dropped_connection_opens_nothing() -> None:
    client = _DropsDuringRegister(flap=False, after={**FORBIDDEN, "seq": 2})
    worker, audio_in = _worker(client, reregister_backoff_s=30.0)
    client.worker = worker
    task = asyncio.create_task(worker.run())
    await settle(10)

    worker.on_connection_change(False)
    client.drops = 1
    worker.on_connection_change(True)
    await settle(20)
    assert client.register_calls == 2
    assert not worker.capture_allowed() and not audio_in.enabled and audio_in.opens == 1
    assert not any(worker._capture.snapshot().values())
    await _stop(worker, task)


@pytest.mark.parametrize("flaps", [1, REREGISTER_ATTEMPTS + 2])
async def test_after_a_flapping_connection_only_the_new_reply_counts(flaps: int) -> None:
    client = _DropsDuringRegister(flap=True, after={**FORBIDDEN, "seq": 2})
    worker, audio_in = _worker(client, reregister_backoff_s=0.001)
    client.worker = worker
    task = asyncio.create_task(worker.run())
    await settle(10)

    worker.on_connection_change(False)
    client.register_response = _registered({**ALLOWED, "seq": 1})
    client.drops = flaps
    worker.on_connection_change(True)
    await _wait_for(lambda: worker._reregister_task is not None and worker._reregister_task.done())
    assert client.register_calls == 1 + flaps + 1
    assert not worker.capture_allowed() and not audio_in.enabled and audio_in.opens == 1
    assert worker._capture.snapshot()["screen"]  # the current reply was applied
    await _stop(worker, task)


async def test_a_connection_that_flaps_during_the_first_registration_registers_again() -> None:
    client = _DropsDuringRegister(flap=True, after={**FORBIDDEN, "seq": 2})
    worker, audio_in = _worker(client, reregister_backoff_s=0.001)
    client.worker = worker
    client.drops = 1
    task = asyncio.create_task(worker.run())
    await _wait_for(lambda: worker.status.status == "running")
    assert client.register_calls == 2
    assert not worker.capture_allowed() and audio_in.opens == 0
    await _stop(worker, task)


@pytest.mark.parametrize("ready_fails", [False, True])
@pytest.mark.parametrize("flaps", [1, REREGISTER_ATTEMPTS + 2])
async def test_a_connection_that_flaps_after_the_reply_is_registered_again(
    flaps: int, ready_fails: bool
) -> None:
    """The reply was current, but the connection flaps while the worker still acts on it: the
    running re-registration is the only one, so it has to ask again for the new connection."""
    client = _DropsDuringRegister(flap=True, after={**ALLOWED, "seq": 2})
    worker, audio_in = _worker(client, reregister_backoff_s=0.001)
    client.worker = worker
    task = asyncio.create_task(worker.run())
    await settle(10)
    worker.on_connection_change(False)
    await settle(10)

    refresh_gate, request = worker.pipeline.refresh_gate, client.request
    flaps_left, lose_ready = flaps, ready_fails

    async def flapping_refresh_gate() -> None:
        nonlocal flaps_left
        # Not the gate-closing task a disconnect starts, which calls `refresh_gate` too.
        if flaps_left and asyncio.current_task() is worker._reregister_task:
            flaps_left -= 1
            worker.on_connection_change(False)
            worker.on_connection_change(True)
        await refresh_gate()

    async def ready_lost_once(
        name: str, payload: Any = None, *, timeout: float | None = None
    ) -> dict[str, Any]:
        nonlocal lose_ready
        if name == "worker.ready" and lose_ready:
            lose_ready = False
            raise RuntimeError("connection lost")
        return await request(name, payload, timeout=timeout)

    worker.pipeline.refresh_gate = flapping_refresh_gate
    client.request = ready_lost_once
    worker.on_connection_change(True)
    await _wait_for(lambda: worker._reregister_task is not None and worker._reregister_task.done())
    await settle(10)
    assert client.register_calls == 1 + 1 + flaps
    assert worker.capture_allowed() and audio_in.enabled
    await _stop(worker, task)
