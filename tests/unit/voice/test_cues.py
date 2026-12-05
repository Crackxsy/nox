"""Nox's own tones: when the worker leaves them out, and that they never become speech input."""

from __future__ import annotations

import asyncio
from typing import Any

import numpy as np
import pytest

from nox.core.events import E
from nox.voice.base import Channel, TtsRequest
from nox.voice.patience import Patience
from nox.voice.pipeline import DefaultVoicePipeline, PipelineConfig
from nox.voice.tones import CUES, SAMPLE_RATE
from nox.voice.tones import tone as cue_tone
from nox.voice.vad import Segmenter
from nox.worker.main import VoiceWorker
from tests.unit.fakes import MonotonicClock, wait_until
from tests.unit.voice.conftest import (
    FakeAudioInput,
    FakeAudioOutput,
    FakeIpcClient,
    FakeStt,
    FakeTts,
    frames_of,
    noise,
    tone,
)


@pytest.mark.parametrize("cue", ["heard", "done", "question", "error", "waiting"])
def test_each_tone_is_short_quiet_and_starts_and_ends_silent(cue: str) -> None:
    samples = np.frombuffer(cue_tone(cue), dtype="<i2")
    assert samples.size / SAMPLE_RATE <= 0.25
    assert 0 < np.abs(samples).max() <= int(0.1 * 32767)
    assert (samples[0], abs(int(samples[-1])) <= 1) == (0, True)


def test_the_five_tones_differ() -> None:
    assert CUES == ("heard", "done", "question", "error", "waiting")
    assert len({cue_tone(c) for c in CUES}) == 5


def _pipeline(
    audio_in: FakeAudioInput,
    audio_out: FakeAudioOutput,
    *,
    echo: bool = True,
    clock: Any = None,
    events: list[str] | None = None,
) -> DefaultVoicePipeline:
    async def emit(name: str, payload: dict[str, Any]) -> None:
        if events is not None:
            events.append(name)

    return DefaultVoicePipeline(
        audio_in=audio_in,
        audio_out=audio_out,
        stt=FakeStt(),
        tts=FakeTts(),
        emit=emit,
        capture_allowed=lambda: True,
        config=PipelineConfig(),
        segmenter=Segmenter(
            sample_rate=16000, end_silence_ms=300, min_segment_ms=200, pre_roll_ms=60
        ),
        echo_possible=lambda: echo,
        clock=clock or MonotonicClock(),
    )


async def test_a_tone_plays_on_the_private_device(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    pipeline = _pipeline(audio_in, audio_out)
    await pipeline.start()
    assert await pipeline.play_cue("done") is True
    assert audio_out.played == [("cue:done", Channel.PRIVATE, [cue_tone("done")])]
    await pipeline.stop()


async def test_no_tone_while_muted_or_stopped(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    pipeline = _pipeline(audio_in, audio_out)
    await pipeline.start()
    await pipeline.set_muted(True)
    assert await pipeline.play_cue("heard") is False
    await pipeline.set_muted(False)
    await pipeline.stop()
    assert await pipeline.play_cue("heard") is False
    assert audio_out.played == []


async def test_no_tone_while_the_user_is_speaking(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    events: list[str] = []
    pipeline = _pipeline(audio_in, audio_out, events=events)
    await pipeline.start()
    audio_in.push_all(frames_of(np.concatenate([noise(300), tone(300)])))
    await wait_until(lambda: E.VOICE_INPUT_STARTED in events, what="no segment opened")
    assert await pipeline.play_cue("heard") is False
    await pipeline.stop()


async def test_no_tone_over_nox_speaking(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    audio_out.chunk_delay = 0.05
    pipeline = _pipeline(audio_in, audio_out)
    await pipeline.start()
    say = asyncio.create_task(
        pipeline.say(TtsRequest(utterance_id="a", text="Hallo", language="de"))
    )
    await wait_until(lambda: pipeline.speaking, what="Nox did not start to speak")
    assert await pipeline.play_cue("heard") is False
    await say
    await pipeline.stop()


@pytest.mark.parametrize(("echo", "opens"), [(True, False), (False, True)])
async def test_a_tone_heard_by_the_microphone_opens_no_segment(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput, echo: bool, opens: bool
) -> None:
    clock = MonotonicClock()
    events: list[str] = []
    pipeline = _pipeline(audio_in, audio_out, echo=echo, clock=clock, events=events)
    await pipeline.start()
    await pipeline.play_cue("error")
    frames = frames_of(np.concatenate([noise(300), tone(300)]))
    audio_in.push_all(frames)
    await wait_until(lambda: pipeline.frames_seen == len(frames), what="frames not read")
    assert (E.VOICE_INPUT_STARTED in events) is opens
    await pipeline.stop()


async def test_after_the_echo_tail_speech_is_heard_again(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    clock = MonotonicClock()
    events: list[str] = []
    pipeline = _pipeline(audio_in, audio_out, clock=clock, events=events)
    await pipeline.start()
    await pipeline.play_cue("error")
    clock.advance(1.0)
    audio_in.push_all(frames_of(np.concatenate([noise(300), tone(300)])))
    await wait_until(lambda: E.VOICE_INPUT_STARTED in events, what="speech was swallowed")
    await pipeline.stop()


class _Pipeline:
    def __init__(self) -> None:
        self.cues: list[str] = []
        self.patience = Patience(base_ms=400)
        self.applied: list[tuple[bool, int]] = []

    async def play_cue(self, cue: str) -> bool:
        self.cues.append(cue)
        return True

    def set_patience(self, *, learn: bool, adjust_ms: int) -> bool:
        self.applied.append((learn, adjust_ms))
        return True


def _worker() -> tuple[VoiceWorker, _Pipeline]:
    worker = VoiceWorker(client=FakeIpcClient(), service="voice", pipeline_factory=lambda *_: None)
    pipeline = _Pipeline()
    worker.pipeline = pipeline  # type: ignore[assignment]
    return worker, pipeline


async def test_the_worker_plays_a_known_tone_and_none_after_the_kill_switch() -> None:
    worker, pipeline = _worker()
    assert await worker._on_cue({"cue": "done"}) == {"ok": True}
    assert await worker._on_cue({"cue": "siren"}) == {"ok": False}
    worker.status.killed = True
    assert await worker._on_cue({"cue": "done"}) == {"ok": False}
    assert pipeline.cues == ["done"]


@pytest.mark.parametrize(
    "payload", [{}, {"learn": "yes", "adjust_ms": 1}, {"learn": True, "adjust_ms": True}]
)
async def test_the_worker_refuses_a_malformed_patience(payload: dict[str, Any]) -> None:
    worker, pipeline = _worker()
    assert await worker._on_patience_set(payload) == {"ok": False}
    assert pipeline.applied == []


async def test_the_worker_applies_a_patience_change() -> None:
    worker, pipeline = _worker()
    assert await worker._on_patience_set({"learn": False, "adjust_ms": -150}) == {"ok": True}
    assert pipeline.applied == [(False, -150)]
