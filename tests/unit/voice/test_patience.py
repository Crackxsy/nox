"""Waiting at a pause: bounds, what is learned, from whom, and that only numbers are kept."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from nox.core.config import VoiceConfig
from nox.voice.patience import Patience
from nox.voice.pipeline import DefaultVoicePipeline, PipelineConfig
from nox.voice.stt.wake_gate import WakeGateConfig
from nox.voice.vad import EnergyVad, Segmenter, SegmentKind
from tests.unit.fakes import wait_until
from tests.unit.voice.conftest import (
    FakeAudioInput,
    FakeAudioOutput,
    FakeStt,
    FakeTts,
    frames_of,
    noise,
    tone,
)


def test_nothing_learned_and_nothing_adjusted_keeps_the_configured_wait() -> None:
    assert Patience(base_ms=150).wait_ms() == 150
    assert Patience(base_ms=2800).wait_ms() == 2800


@pytest.mark.parametrize(("adjust", "wait"), [(250, 650), (-400, 350), (1200, 1000)])
def test_an_adjustment_is_added_within_the_floor(adjust: int, wait: int) -> None:
    assert Patience(base_ms=400, adjust_ms=adjust).wait_ms() == wait


def test_the_ceiling_holds() -> None:
    assert Patience(base_ms=1500, adjust_ms=1200, kill_watchdog_max_ms=9000).wait_ms() == 2000
    patience = Patience(base_ms=400, kill_watchdog_max_ms=9000)
    patience.observe([9000] * 12)
    assert patience.wait_ms() == 2000


@pytest.mark.parametrize(
    ("base", "limit", "wait"), [(400, 2500, 1000), (400, 3000, 1500), (400, 0, 400)]
)
def test_learning_never_waits_longer_than_the_kill_watchdog_leaves_room_for(
    base: int, limit: int, wait: int
) -> None:
    patience = Patience(base_ms=base, adjust_ms=1200, kill_watchdog_max_ms=limit)
    patience.observe([9000] * 12)
    assert patience.wait_ms() == wait


def test_a_configured_wait_above_that_room_is_kept_but_not_raised() -> None:
    assert Patience(base_ms=1500, adjust_ms=1200).wait_ms() == 1500


def test_a_kill_phrase_after_other_speech_and_the_longest_wait_still_fits_the_watchdog() -> None:
    patience = Patience(base_ms=400)
    patience.observe([9000] * 12)
    seg = Segmenter(vad=EnergyVad(), end_silence_ms=patience.wait_ms())
    signal = np.concatenate([noise(300), tone(1200), noise(1300)])  # "Nox Notaus", then silence
    events = [e for e in (seg.push(f) for f in frames_of(signal)) if e is not None]
    assert events[-1].kind == SegmentKind.END
    assert events[-1].duration_ms <= WakeGateConfig().kill_watchdog_max_ms


def test_nothing_is_learned_from_too_few_pauses() -> None:
    patience = Patience(base_ms=400)
    patience.observe([800] * 11)
    assert patience.wait_ms() == 400
    patience.observe([800])
    assert patience.wait_ms() == 950


def test_short_pausers_are_answered_sooner_but_never_below_the_floor() -> None:
    patience = Patience(base_ms=400)
    patience.observe([150] * 20)
    assert patience.wait_ms() == 350


def test_gaps_between_words_do_not_count() -> None:
    patience = Patience(base_ms=400)
    patience.observe([149, 60, 150])
    assert patience.samples == (150,)


def test_only_numbers_are_stored_and_they_survive_a_restart(tmp_path: Path) -> None:
    store = tmp_path / "voice_patience.json"
    Patience(base_ms=400, store=store).observe([700] * 12)
    assert json.loads(store.read_text(encoding="utf-8")) == {"pauses_ms": [700] * 12}
    assert Patience(base_ms=400, store=store).wait_ms() == 850


def test_switching_learning_off_forgets(tmp_path: Path) -> None:
    store = tmp_path / "voice_patience.json"
    patience = Patience(base_ms=400, store=store)
    patience.observe([700] * 12)
    patience.configure(learn=False, adjust_ms=0)
    assert (patience.wait_ms(), patience.samples, store.exists()) == (400, (), False)
    patience.observe([700] * 12)
    assert patience.samples == ()


@pytest.mark.parametrize("content", ["not json", "[1]", '{"other": []}', '{"pauses_ms": 3}'])
def test_an_unreadable_store_starts_empty(tmp_path: Path, content: str) -> None:
    store = tmp_path / "voice_patience.json"
    store.write_text(content, encoding="utf-8")
    assert Patience(base_ms=400, store=store).samples == ()


def test_foreign_values_in_the_store_are_ignored(tmp_path: Path) -> None:
    store = tmp_path / "voice_patience.json"
    store.write_text('{"pauses_ms": ["700", true, 5, 99999, 700]}', encoding="utf-8")
    assert Patience(base_ms=400, store=store).samples == (700,)


def test_the_worker_default_config_has_no_store_and_learns() -> None:
    patience = VoiceConfig().patience
    assert (patience.learn, patience.adjust_ms, patience.store) == (True, 0, "")


def test_the_segmenter_reports_the_pauses_inside_an_utterance() -> None:
    seg = Segmenter(vad=EnergyVad(), end_silence_ms=300, min_segment_ms=200, pre_roll_ms=60)
    signal = np.concatenate([noise(300), tone(300), noise(240), tone(300), noise(500)])
    events = [e for e in (seg.push(f) for f in frames_of(signal)) if e is not None]
    assert [e.kind for e in events] == [SegmentKind.START, SegmentKind.END]
    assert events[-1].pauses_ms == (240,)


def _pipeline(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput, stt: FakeStt, patience: Patience
) -> tuple[DefaultVoicePipeline, Segmenter]:
    async def emit(name: str, payload: dict[str, object]) -> None:
        return None

    seg = Segmenter(sample_rate=16000, end_silence_ms=300, min_segment_ms=200, pre_roll_ms=60)
    pipeline = DefaultVoicePipeline(
        audio_in=audio_in,
        audio_out=audio_out,
        stt=stt,
        tts=FakeTts(),
        emit=emit,
        capture_allowed=lambda: True,
        config=PipelineConfig(),
        segmenter=seg,
        patience=patience,
    )
    return pipeline, seg


def _with_pause() -> list[np.ndarray]:
    return frames_of(np.concatenate([noise(300), tone(300), noise(240), tone(300), noise(450)]))


async def test_what_is_said_to_nox_teaches_the_pause_and_a_cut_off_sentence_too(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    patience = Patience(base_ms=300)
    pipeline, _ = _pipeline(audio_in, audio_out, FakeStt("Nox wie spät ist es"), patience)
    await pipeline.start()
    audio_in.push_all(_with_pause())
    audio_in.push_all(_with_pause())
    await wait_until(lambda: len(patience.samples) >= 3, what="pauses were not learned")
    first, second, resumed = patience.samples[0], patience.samples[1], patience.samples[2]
    assert first == 240
    assert second == 240
    # The second sentence started right after the first: the whole real pause is counted.
    assert 300 <= resumed <= 1800
    await pipeline.stop()


async def test_a_television_in_the_room_teaches_nothing(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    patience = Patience(base_ms=300)
    pipeline, _ = _pipeline(audio_in, audio_out, FakeStt("Das war ein guter Save"), patience)
    await pipeline.start()
    audio_in.push_all(_with_pause())
    audio_in.push_all(_with_pause())
    await wait_until(lambda: pipeline.utterances == 2, what="utterances were not processed")
    await pipeline.stop()
    assert patience.samples == ()


async def test_speech_right_after_a_request_that_is_not_for_nox_teaches_no_pause(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    patience = Patience(base_ms=300)
    stt = FakeStt("Nox wie spät ist es")
    pipeline, _ = _pipeline(audio_in, audio_out, stt, patience)
    await pipeline.start()
    audio_in.push_all(_with_pause())
    await wait_until(lambda: len(patience.samples) == 1, what="the request taught nothing")
    stt.text = "Das war ein guter Save"
    audio_in.push_all(_with_pause())
    await wait_until(lambda: pipeline.utterances == 2, what="utterances were not processed")
    await pipeline.stop()
    assert patience.samples == (240,)


async def test_a_changed_setting_reaches_the_running_segmenter(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    pipeline, seg = _pipeline(audio_in, audio_out, FakeStt(), Patience(base_ms=400, adjust_ms=200))
    assert seg.end_silence_ms == 600
    assert pipeline.set_patience(learn=True, adjust_ms=500) is True
    assert seg.end_silence_ms == 900
