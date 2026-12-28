"""The voice worker keeps the core's capture state in order, retries a failed re-registration, and
says honestly that it does not listen while the microphone is not allowed.

Three gaps left after the start-deaf handshake:

- `privacy.capture_changed` had no order. An older event ("allowed") arriving after a newer state
  ("not allowed") could leave the microphone open. Every state now carries a rising `seq`; the
  worker ignores anything not newer than what it holds, and an event without one may close the
  microphone but never open it.
- A failed `worker.register` after a reconnect left the worker deaf with no further try until the
  next reconnect. It now retries a few times with backoff, deaf in between.
- The heartbeat reported the microphone as working while the worker was not allowed to listen,
  so the voice tile said all was well. It now says `mic_not_allowed`.
"""

from __future__ import annotations

import asyncio
from typing import Any

from nox.core.events import E, HealthStatus
from nox.core.health_reasons import REASON_CODES
from nox.voice.base import VoicePipeline
from nox.voice.pipeline import DefaultVoicePipeline, PipelineConfig
from nox.worker.main import REREGISTER_ATTEMPTS, VoiceWorker
from tests.unit.voice.conftest import (
    FakeAudioInput,
    FakeAudioOutput,
    FakeIpcClient,
    FakeStt,
    FakeTts,
    settle,
)

ALLOWED = {"microphone": True, "camera": False, "screen": True, "cloud": True}
FORBIDDEN = {"microphone": False, "camera": False, "screen": True, "cloud": True}


def _registered(capture: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "config": {}, "capture": capture}


def _worker(client: FakeIpcClient, **kwargs: Any) -> tuple[VoiceWorker, FakeAudioInput]:
    audio_in = FakeAudioInput()

    def factory(emit: Any, capture_allowed: Any, _config: Any = None) -> VoicePipeline:
        return DefaultVoicePipeline(
            audio_in=audio_in,
            audio_out=FakeAudioOutput(),
            stt=FakeStt(),
            tts=FakeTts(),
            emit=emit,
            capture_allowed=capture_allowed,
            config=PipelineConfig(),
        )

    worker = VoiceWorker(
        client=client, service="voice", pipeline_factory=factory, heartbeat_s=10, **kwargs
    )
    return worker, audio_in


async def _stop(worker: VoiceWorker, task: Any) -> None:
    worker.request_stop()
    await asyncio.wait_for(task, timeout=5)


# ---- order ---------------------------------------------------------------------------------------


async def test_an_event_older_than_the_registration_reply_cannot_open_the_microphone() -> None:
    client = FakeIpcClient(register_response=_registered({**FORBIDDEN, "seq": 10}))
    worker, audio_in = _worker(client)
    task = asyncio.create_task(worker.run())
    await settle(10)

    await client.deliver_event(E.PRIVACY_CAPTURE_CHANGED, {**ALLOWED, "seq": 9})
    assert audio_in.opens == 0 and not worker.capture_allowed()
    await client.deliver_event(E.PRIVACY_CAPTURE_CHANGED, {**ALLOWED, "seq": 11})
    assert audio_in.enabled and audio_in.opens == 1
    await _stop(worker, task)


async def test_an_overtaken_event_cannot_reopen_a_closed_microphone() -> None:
    """true after false, delivered out of order: the newer "not allowed" stays in force."""
    client = FakeIpcClient(register_response=_registered({**ALLOWED, "seq": 1}))
    worker, audio_in = _worker(client)
    task = asyncio.create_task(worker.run())
    await settle(10)
    assert audio_in.enabled

    await client.deliver_event(E.PRIVACY_CAPTURE_CHANGED, {**FORBIDDEN, "seq": 3})
    await client.deliver_event(E.PRIVACY_CAPTURE_CHANGED, {**ALLOWED, "seq": 2})
    assert not audio_in.enabled and not worker.capture_allowed()
    await _stop(worker, task)


async def test_an_event_without_a_sequence_number_closes_but_never_opens() -> None:
    client = FakeIpcClient(register_response=_registered({**FORBIDDEN, "seq": 1}))
    worker, audio_in = _worker(client)
    task = asyncio.create_task(worker.run())
    await settle(10)

    await client.deliver_event(E.PRIVACY_CAPTURE_CHANGED, ALLOWED)
    assert audio_in.opens == 0

    await client.deliver_event(E.PRIVACY_CAPTURE_CHANGED, {**ALLOWED, "seq": 2})
    assert audio_in.enabled
    await client.deliver_event(E.PRIVACY_CAPTURE_CHANGED, FORBIDDEN)
    assert not audio_in.enabled
    await _stop(worker, task)


async def test_a_restarted_core_counting_from_one_again_is_believed() -> None:
    client = FakeIpcClient(register_response=_registered({**ALLOWED, "seq": 900}))
    worker, audio_in = _worker(client)
    task = asyncio.create_task(worker.run())
    await settle(10)

    client.register_response = _registered({**FORBIDDEN, "seq": 1})
    worker.on_connection_change(False)
    worker.on_connection_change(True)
    await settle(10)
    await client.deliver_event(E.PRIVACY_CAPTURE_CHANGED, {**ALLOWED, "seq": 2})
    assert audio_in.enabled
    await _stop(worker, task)


# ---- re-registration retries ---------------------------------------------------------------------


class _FlakyRegister(FakeIpcClient):
    """`worker.register` fails `failures` times after the first registration, then works."""

    def __init__(self, failures: int, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.failures = failures
        self.register_calls = 0

    async def request(
        self, name: str, payload: Any = None, *, timeout: float | None = None
    ) -> dict[str, Any]:
        if name == "worker.register":
            self.register_calls += 1
            if self.register_calls > 1 and self.failures:
                self.failures -= 1
                raise RuntimeError("core busy")
        return await super().request(name, payload, timeout=timeout)


async def _wait_for(predicate: Any, timeout: float = 3.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.01)


async def test_a_failed_reregistration_is_tried_again_and_then_listens() -> None:
    client = _FlakyRegister(2, register_response=_registered(ALLOWED))
    worker, audio_in = _worker(client, reregister_backoff_s=0.01)
    task = asyncio.create_task(worker.run())
    await settle(10)

    worker.on_connection_change(False)
    await settle(10)
    assert not audio_in.enabled
    worker.on_connection_change(True)
    await _wait_for(lambda: audio_in.enabled)
    assert client.register_calls == 4  # the first registration, two failures, one success
    assert audio_in.opens == 2
    await _stop(worker, task)


async def test_reregistration_gives_up_after_a_bounded_number_of_tries_and_stays_deaf() -> None:
    client = _FlakyRegister(1000, register_response=_registered(ALLOWED))
    worker, audio_in = _worker(client, reregister_backoff_s=0.001)
    task = asyncio.create_task(worker.run())
    await settle(10)

    worker.on_connection_change(False)
    worker.on_connection_change(True)
    await _wait_for(lambda: worker._reregister_task is not None and worker._reregister_task.done())
    assert client.register_calls == 1 + REREGISTER_ATTEMPTS
    assert not audio_in.enabled and not worker.capture_allowed()
    await _stop(worker, task)


async def test_stopping_cancels_a_pending_reregistration() -> None:
    client = _FlakyRegister(1000, register_response=_registered(ALLOWED))
    worker, _audio_in = _worker(client, reregister_backoff_s=30.0)
    task = asyncio.create_task(worker.run())
    await settle(10)

    worker.on_connection_change(False)
    worker.on_connection_change(True)
    await settle(10)
    pending = worker._reregister_task
    assert pending is not None and not pending.done()
    await _stop(worker, task)
    assert pending.done()


# ---- an honest heartbeat -------------------------------------------------------------------------


async def test_the_heartbeat_says_nox_does_not_listen_while_the_mic_is_not_allowed() -> None:
    client = FakeIpcClient(register_response=_registered({**FORBIDDEN, "seq": 1}))
    worker, _audio_in = _worker(client)
    task = asyncio.create_task(worker.run())
    await settle(10)

    report = worker._capture_report()
    assert report["capture"] != str(HealthStatus.AVAILABLE)
    assert report["capture_reason"] == "mic_not_allowed"
    assert "mic_not_allowed" in REASON_CODES

    await client.deliver_event(E.PRIVACY_CAPTURE_CHANGED, {**ALLOWED, "seq": 2})
    report = worker._capture_report()
    assert report["capture"] == str(HealthStatus.AVAILABLE) and report["capture_reason"] == "ok"
    await _stop(worker, task)


async def test_the_heartbeat_turns_honest_after_a_failed_reregistration() -> None:
    client = _FlakyRegister(1000, register_response=_registered(ALLOWED))
    worker, _audio_in = _worker(client, reregister_backoff_s=0.001)
    task = asyncio.create_task(worker.run())
    await settle(10)
    assert worker._capture_report()["capture_reason"] == "ok"

    worker.on_connection_change(False)
    worker.on_connection_change(True)
    await _wait_for(lambda: worker._reregister_task is not None and worker._reregister_task.done())
    assert worker._capture_report()["capture_reason"] == "mic_not_allowed"
    await _stop(worker, task)


# ---- the reply can be overtaken ------------------------------------------------------------------


class _EventBeforeReply(FakeIpcClient):
    """The core sent an event right after the reply, and its task ran before the reply's waiter
    resumed: the worker sees the newer event first, the older reply second."""

    def __init__(self, event: dict[str, Any], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.event = event
        self.allowed_before_reply: bool | None = None
        self.worker: VoiceWorker | None = None

    async def request(
        self, name: str, payload: Any = None, *, timeout: float | None = None
    ) -> dict[str, Any]:
        if name == "worker.register":
            await self.deliver_event(E.PRIVACY_CAPTURE_CHANGED, self.event)
            assert self.worker is not None
            self.allowed_before_reply = self.worker.capture_allowed()
        return await super().request(name, payload, timeout=timeout)


async def test_an_older_reply_does_not_undo_a_newer_event_that_ran_first() -> None:
    client = _EventBeforeReply(
        {**FORBIDDEN, "seq": 11, "epoch": "core"},
        register_response=_registered({**ALLOWED, "seq": 10, "epoch": "core"}),
    )
    worker, audio_in = _worker(client)
    client.worker = worker
    task = asyncio.create_task(worker.run())
    await settle(10)
    assert audio_in.opens == 0 and not worker.capture_allowed()
    await _stop(worker, task)


async def test_an_event_before_the_first_reply_never_opens_the_microphone() -> None:
    client = _EventBeforeReply(
        {**ALLOWED, "seq": 3, "epoch": "core"},
        register_response=_registered({**FORBIDDEN, "seq": 2, "epoch": "core"}),
    )
    worker, _audio_in = _worker(client)
    client.worker = worker
    task = asyncio.create_task(worker.run())
    await settle(10)
    assert client.allowed_before_reply is False
    # Once the reply (same core, older number) is in, the newer event's state applies.
    assert worker.capture_allowed()
    await _stop(worker, task)


async def test_after_a_reconnect_an_event_cannot_open_before_the_new_reply() -> None:
    client = FakeIpcClient(register_response=_registered({**ALLOWED, "seq": 50, "epoch": "a"}))
    worker, audio_in = _worker(client)
    task = asyncio.create_task(worker.run())
    await settle(10)

    worker.on_connection_change(False)
    await settle(10)
    # A number above the old baseline, but no reply from the new session yet: it may only close.
    await client.deliver_event(E.PRIVACY_CAPTURE_CHANGED, {**ALLOWED, "seq": 60, "epoch": "a"})
    assert not worker.capture_allowed() and not audio_in.enabled
    await _stop(worker, task)


async def test_a_stale_event_of_the_old_core_cannot_reopen_after_a_restart() -> None:
    """After a reconnect the old connection's event may still run; the restarted core's "closed"
    (seq 2) arrives before its reply (seq 1, "allowed"): the microphone stays closed."""
    client = _EventBeforeReply(
        {**FORBIDDEN, "seq": 2, "epoch": "new"},
        register_response=_registered({**ALLOWED, "seq": 90, "epoch": "old"}),
    )
    worker, audio_in = _worker(client)
    client.worker = worker
    task = asyncio.create_task(worker.run())
    await settle(10)
    client.event = {**FORBIDDEN, "seq": 2, "epoch": "new"}

    worker.on_connection_change(False)
    await settle(10)
    await client.deliver_event(E.PRIVACY_CAPTURE_CHANGED, {**ALLOWED, "seq": 99, "epoch": "old"})
    client.register_response = _registered({**ALLOWED, "seq": 1, "epoch": "new"})
    worker.on_connection_change(True)
    await settle(20)
    assert not worker.capture_allowed() and not audio_in.enabled
    await _stop(worker, task)
