"""The voice worker hears nothing until the core has said the microphone is allowed.

`privacy.capture_changed` is only published when something changes. A worker that connects after
the core started (always) never saw the state the core booted with: with
`privacy.capture.microphone: false`, panic, safe mode or a privacy zone already in force, a worker
that assumed "allowed" opened the microphone anyway. So the core hands the current capture state
back on `worker.register` (on the first connection and on every reconnect), and the worker starts,
and falls back to, deaf.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from nox.core.boot.workers import WorkerSupervisor
from nox.core.config import NoxConfig
from nox.core.events import E
from nox.ipc.dispatch import RequestContext
from nox.ipc.errors import ERR_UNAVAILABLE, IpcError
from nox.ipc.handlers.core import CoreHandlers, WorkerRegister
from nox.ipc.protocol import Envelope, Kind, Source
from nox.security.privacy import PrivacyService
from nox.voice.base import VoicePipeline
from nox.voice.pipeline import DefaultVoicePipeline, PipelineConfig
from nox.worker.main import VoiceWorker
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


def _registered(capture: dict[str, Any] | None) -> dict[str, Any]:
    response: dict[str, Any] = {"ok": True, "config": {}}
    if capture is not None:
        response["capture"] = capture
    return response


def _worker(client: FakeIpcClient, **kwargs: Any) -> tuple[VoiceWorker, FakeAudioInput]:
    """A worker with the real pipeline on a fake microphone, so `opens` counts real gate opens."""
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
    await task


# ---- worker side ---------------------------------------------------------------------------------


async def test_a_microphone_that_is_off_at_start_is_never_opened() -> None:
    client = FakeIpcClient(register_response=_registered(FORBIDDEN))
    worker, audio_in = _worker(client)

    task = asyncio.create_task(worker.run())
    await settle(10)
    assert worker.pipeline is not None  # the worker is up and running ...
    assert audio_in.opens == 0 and not audio_in.enabled  # ... and has not listened for a moment
    assert not worker.capture_allowed()
    await _stop(worker, task)
    assert audio_in.opens == 0


async def test_a_core_that_says_nothing_about_capture_leaves_the_worker_deaf() -> None:
    client = FakeIpcClient(register_response=_registered(None))
    worker, audio_in = _worker(client)

    task = asyncio.create_task(worker.run())
    await settle(10)
    assert audio_in.opens == 0 and not worker.capture_allowed()
    await _stop(worker, task)


@pytest.mark.parametrize("microphone", [None, "yes", 1, "true"])
async def test_only_an_explicit_true_opens_the_microphone(microphone: Any) -> None:
    client = FakeIpcClient(register_response=_registered({**ALLOWED, "microphone": microphone}))
    worker, audio_in = _worker(client)

    task = asyncio.create_task(worker.run())
    await settle(10)
    assert audio_in.opens == 0
    await _stop(worker, task)


async def test_an_allowed_microphone_listens_right_after_the_handshake() -> None:
    client = FakeIpcClient(register_response=_registered(ALLOWED))
    worker, audio_in = _worker(client)

    task = asyncio.create_task(worker.run())
    await settle(10)
    assert audio_in.enabled and audio_in.opens == 1
    await _stop(worker, task)


async def test_the_microphone_allowed_later_opens_it_then() -> None:
    """Worker early, permission late: deaf until the core announces the change."""
    client = FakeIpcClient(register_response=_registered(FORBIDDEN))
    worker, audio_in = _worker(client)

    task = asyncio.create_task(worker.run())
    await settle(10)
    assert audio_in.opens == 0
    await client.deliver_event(E.PRIVACY_CAPTURE_CHANGED, {**ALLOWED, "seq": 1})
    assert audio_in.enabled and audio_in.opens == 1
    await _stop(worker, task)


class _EventDuringRegister(FakeIpcClient):
    """An event the hub sent before the `worker.register` reply is older than the reply's state:
    the hub computes that state last and queues the reply in the same step."""

    def __init__(self, event: dict[str, Any], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.early_event = event

    async def request(
        self, name: str, payload: Any = None, *, timeout: float | None = None
    ) -> dict[str, Any]:
        if name == "worker.register":
            await self.deliver_event(E.PRIVACY_CAPTURE_CHANGED, self.early_event)
        return await super().request(name, payload, timeout=timeout)


async def test_the_state_in_the_reply_wins_over_an_older_event() -> None:
    client = _EventDuringRegister(ALLOWED, register_response=_registered(FORBIDDEN))
    worker, audio_in = _worker(client)

    task = asyncio.create_task(worker.run())
    await settle(10)
    assert audio_in.opens == 0
    await _stop(worker, task)


class _LateCore(FakeIpcClient):
    def __init__(self, failures: int, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.failures = failures

    async def connect(self) -> Any:
        if self.failures:
            self.failures -= 1
            raise IpcError(ERR_UNAVAILABLE, "core still booting", retryable=True)
        return await super().connect()


@pytest.mark.parametrize(("capture", "opens"), [(ALLOWED, 1), (FORBIDDEN, 0)])
async def test_a_core_that_comes_up_late_still_decides(capture: dict[str, Any], opens: int) -> None:
    client = _LateCore(2, register_response=_registered(capture))
    worker, audio_in = _worker(client, connect_backoff_s=0.01, connect_deadline_s=5.0)

    task = asyncio.create_task(worker.run())
    await asyncio.sleep(0.2)
    assert client.connected and audio_in.opens == opens
    await _stop(worker, task)


async def test_a_lost_connection_closes_the_microphone_until_the_core_answers_again() -> None:
    client = FakeIpcClient(register_response=_registered(ALLOWED))
    worker, audio_in = _worker(client)

    task = asyncio.create_task(worker.run())
    await settle(10)
    assert audio_in.enabled

    # The core restarted with the microphone switched off in the meantime.
    client.register_response = _registered(FORBIDDEN)
    worker.on_connection_change(False)
    await settle(10)
    assert not audio_in.enabled and not worker.capture_allowed()
    worker.on_connection_change(True)
    await settle(10)
    assert not audio_in.enabled and audio_in.opens == 1

    # And back on after the next restart.
    client.register_response = _registered(ALLOWED)
    worker.on_connection_change(False)
    worker.on_connection_change(True)
    await settle(10)
    assert audio_in.enabled and audio_in.opens == 2
    await _stop(worker, task)


async def test_a_failed_reregistration_stays_deaf() -> None:
    client = FakeIpcClient(register_response=_registered(ALLOWED))
    worker, audio_in = _worker(client)

    task = asyncio.create_task(worker.run())
    await settle(10)
    worker.on_connection_change(False)
    client.fail_requests = True
    worker.on_connection_change(True)
    await settle(10)
    assert not audio_in.enabled and not worker.capture_allowed()
    client.fail_requests = False
    await _stop(worker, task)


# ---- core side -----------------------------------------------------------------------------------


def _core(privacy: PrivacyService | None) -> Any:
    return SimpleNamespace(
        config=NoxConfig(),
        hub=SimpleNamespace(declare_services=lambda *_args: None),
        workers=WorkerSupervisor(
            job=cast("Any", None),
            command=["worker"],
            cwd=Path("."),
            hub_url=lambda: "ws://127.0.0.1:1/ws",
            data_dir=Path("."),
        ),
        health=SimpleNamespace(run_once=lambda: None),
        spawn_task=lambda _task: None,
        security=None if privacy is None else SimpleNamespace(privacy=privacy),
    )


async def _register(core: Any) -> dict[str, Any]:
    envelope = Envelope(
        kind=Kind.REQUEST,
        name="worker.register",
        src=Source(role="worker", id="worker:voice"),
        payload={},
    )
    context = RequestContext(client_id="worker:voice", role="worker", request=envelope)
    return await CoreHandlers(core).worker_register(context, WorkerRegister(service="voice", pid=1))


async def test_the_core_hands_a_registering_worker_the_capture_state() -> None:
    reply = await _register(_core(PrivacyService()))
    assert reply["capture"]["microphone"] is True


async def test_a_microphone_switched_off_in_the_configuration_reaches_the_worker() -> None:
    config = NoxConfig.model_validate({"privacy": {"capture": {"microphone": False}}})
    privacy = PrivacyService.from_config(config.privacy)
    reply = await _register(_core(privacy))
    assert reply["capture"]["microphone"] is False

    # Both halves together: that reply, handed to a starting worker, never opens the microphone.
    client = FakeIpcClient(register_response=reply)
    worker, audio_in = _worker(client)

    task = asyncio.create_task(worker.run())
    await settle(10)
    assert audio_in.opens == 0
    await _stop(worker, task)


async def test_panic_safe_mode_and_a_privacy_zone_all_reach_the_worker() -> None:
    panicking = PrivacyService()
    await panicking.set_panic(True)
    assert (await _register(_core(panicking)))["capture"]["microphone"] is False

    safe = PrivacyService(safe_mode=lambda: True)
    assert (await _register(_core(safe)))["capture"]["microphone"] is False

    zoned = PrivacyService(zones=["banking"])
    await zoned.observe_foreground("Online-Banking - Musterbank")
    assert (await _register(_core(zoned)))["capture"]["microphone"] is False


async def test_a_core_without_its_security_services_says_the_microphone_is_off() -> None:
    reply = await _register(_core(None))
    assert reply["capture"]["microphone"] is False
