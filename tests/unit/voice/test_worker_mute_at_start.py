"""A voice worker that starts (again) while Nox is muted is muted before it listens."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from nox.worker.main import VoiceWorker
from tests.unit.voice.conftest import FakeAudioInput, FakeAudioOutput, FakeIpcClient
from tests.unit.voice.test_pipeline import make_pipeline
from tests.unit.voice.test_worker import run_worker, spy_factory

CAPTURE = {"microphone": True, "camera": False, "screen": False, "cloud": False}


class Core(FakeIpcClient):
    def __init__(self, *, at_register: bool, at_ready: bool) -> None:
        super().__init__(
            register_response={"ok": True, "config": {}, "capture": CAPTURE, "muted": at_register}
        )
        self.at_ready = at_ready

    async def request(
        self, name: str, payload: Mapping[str, Any] | None = None, *, timeout: float | None = None
    ) -> dict[str, Any]:
        answer = await super().request(name, payload, timeout=timeout)
        return {**answer, "muted": self.at_ready} if name == "worker.ready" else answer


async def _calls(client: Core) -> list[tuple[str, Any]]:
    worker = VoiceWorker(
        client=client, service="voice", pipeline_factory=spy_factory, heartbeat_s=10
    )
    task: asyncio.Task[None] = await run_worker(worker)
    pipeline: Any = worker.pipeline
    calls = list(pipeline.calls)
    worker.request_stop()
    await task
    return calls


async def test_muted_is_applied_before_the_microphone_starts() -> None:
    calls = await _calls(Core(at_register=True, at_ready=True))
    assert calls.index(("mute", True)) < calls.index(("start", None))


async def test_a_mute_set_while_the_engines_loaded_is_applied() -> None:
    calls = await _calls(Core(at_register=False, at_ready=True))
    assert calls[-1] == ("mute", True)


async def test_an_unmute_while_the_engines_loaded_is_applied() -> None:
    calls = await _calls(Core(at_register=True, at_ready=False))
    assert calls[-1] == ("mute", False)


async def test_a_pipeline_muted_before_its_start_never_opens_the_microphone() -> None:
    audio_in = FakeAudioInput()
    pipeline, _, _ = make_pipeline(audio_in, FakeAudioOutput())
    await pipeline.set_muted(True)
    await pipeline.start()
    await pipeline.stop()
    assert audio_in.opens == 0
