"""Nox's own tones: when the worker leaves them out, that they never become speech input, and
that they never make Nox deaf for the stop or the kill phrase."""

from __future__ import annotations

import asyncio
from typing import Any

import numpy as np
import pytest

from nox.core.events import E
from nox.voice.base import Channel, TtsRequest
from nox.voice.patience import Patience
from nox.voice.pipeline import DefaultVoicePipeline, PipelineConfig
from nox.voice.stt.wake_gate import WakeGate, WakeGateConfig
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
from tests.unit.voice.test_pipeline_gate import FakeAcousticDetector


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
    stt: FakeStt | None = None,
    gate: WakeGate | None = None,
) -> DefaultVoicePipeline:
    async def emit(name: str, payload: dict[str, Any]) -> None:
        if events is not None:
            events.append(name)

    return DefaultVoicePipeline(
        audio_in=audio_in,
        audio_out=audio_out,
        stt=stt or FakeStt(),
        wake_gate=gate,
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


async def _hear(pipeline: DefaultVoicePipeline, audio_in: FakeAudioInput, *parts: Any) -> None:
    """Push the audio and wait until the capture loop has read it."""
    frames = frames_of(np.concatenate(parts))
    due = pipeline.frames_seen + len(frames)
    audio_in.push_all(frames)
    await wait_until(lambda: pipeline.frames_seen == due, what="frames not read")


def _gate(**config: Any) -> tuple[WakeGate, FakeAcousticDetector]:
    """An acoustic gate that never fires: only the kill watchdog lets a segment through."""
    detector = FakeAcousticDetector()
    return WakeGate(detector=detector, config=WakeGateConfig(**config)), detector


@pytest.mark.parametrize(("echo", "announced"), [(True, False), (False, True)])
async def test_a_tone_heard_by_the_microphone_is_not_reported(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput, echo: bool, announced: bool
) -> None:
    events: list[str] = []
    stt = FakeStt("Vielen Dank")  # what a recogniser may make of a beep
    pipeline = _pipeline(audio_in, audio_out, echo=echo, events=events, stt=stt)
    await pipeline.start()
    await pipeline.play_cue("error")
    await _hear(pipeline, audio_in, noise(300), tone(300), noise(450))
    await wait_until(lambda: len(stt.calls) == 1, what="the segment was not looked at")
    for _ in range(20):
        await asyncio.sleep(0)
    assert (E.VOICE_INPUT_STARTED in events) is announced
    assert (E.VOICE_TRANSCRIPT_READY in events) is announced
    await pipeline.stop()


async def test_a_kill_phrase_that_begins_during_a_tone_stops_nox(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    clock = MonotonicClock()
    events: list[str] = []
    gate, detector = _gate()
    stt = FakeStt("Nox Notaus")
    pipeline = _pipeline(audio_in, audio_out, clock=clock, events=events, stt=stt, gate=gate)
    await pipeline.start()
    await pipeline.play_cue("error")
    await _hear(pipeline, audio_in, noise(300), tone(300))
    assert E.VOICE_INPUT_STARTED not in events
    clock.advance(1.0)  # the tone has died away, the user goes on
    await _hear(pipeline, audio_in, tone(600), noise(450))
    await wait_until(lambda: E.VOICE_KILL_PHRASE in events, what="kill phrase was lost")
    assert E.VOICE_INPUT_STARTED in events
    assert pipeline.kill_latched
    assert stt.calls[0].size >= 0.9 * 16000  # the part said into the tone is in it, too
    assert detector.pushes > 0
    await pipeline.stop()


@pytest.mark.parametrize(
    ("said", "event"),
    [("Nox Notaus", E.VOICE_KILL_PHRASE), ("Stopp", E.VOICE_TRANSCRIPT_READY)],
)
async def test_a_short_word_said_wholly_into_a_tone_is_heard(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput, said: str, event: str
) -> None:
    events: list[str] = []
    pipeline = _pipeline(audio_in, audio_out, events=events, stt=FakeStt(said))
    await pipeline.start()
    await pipeline.play_cue("error")
    await _hear(pipeline, audio_in, noise(60), tone(300), noise(450))
    await wait_until(lambda: event in events, what=f"{said!r} was lost")
    await pipeline.stop()


async def test_the_tone_in_front_does_not_count_against_the_watchdog_limit(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    clock = MonotonicClock()
    events: list[str] = []
    gate, _ = _gate(kill_watchdog_max_ms=1000)
    pipeline = _pipeline(
        audio_in, audio_out, clock=clock, events=events, stt=FakeStt("Nox Notaus"), gate=gate
    )
    await pipeline.start()
    await pipeline.play_cue("error")
    await _hear(pipeline, audio_in, noise(60), tone(210), noise(240))  # the tone, then a gap
    clock.advance(1.0)
    await _hear(
        pipeline, audio_in, tone(600), noise(450)
    )  # 1.1 s in all, 0.6 s of it after the tone
    await wait_until(lambda: E.VOICE_KILL_PHRASE in events, what="kill phrase was lost")
    await pipeline.stop()


async def test_a_tone_segment_does_not_hold_back_the_next_tone(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    pipeline = _pipeline(audio_in, audio_out)
    await pipeline.start()
    assert await pipeline.play_cue("heard") is True
    await _hear(pipeline, audio_in, noise(60), tone(150))
    assert await pipeline.play_cue("done") is True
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
