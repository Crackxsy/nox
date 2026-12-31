"""A satellite whose speech engines do not start waits longer between tries, and keeps nothing
loaded meanwhile."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from nox.node.device.voice.engines import load_engines
from nox.node.device.voice.satellite import VoiceSatellite
from nox.node.device.voice.settings import VoiceSettings
from tests.unit.node.support_voice import FakeStt, FakeTts, make_satellite

pytestmark = pytest.mark.usefixtures("a_screen")


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def broken(tmp_path: Path) -> tuple[VoiceSatellite, dict[str, Any], Clock, list[float]]:
    """A connected satellite whose engines never load, its clock and when it tried."""
    satellite, seen = make_satellite(tmp_path)
    clock = Clock()
    tries: list[float] = []

    async def load(_settings: VoiceSettings, _home: Path) -> Any:
        tries.append(clock.now)
        raise RuntimeError("no voice model")

    satellite.clock = clock
    satellite.load = load
    satellite.connection(True)
    return satellite, seen, clock, tries


async def _run_for(satellite: VoiceSatellite, clock: Clock, seconds: float) -> None:
    for _ in range(int(seconds / 0.2)):
        await satellite.refresh()
        clock.now += 0.2


async def test_a_broken_engine_is_tried_at_most_once_a_minute(tmp_path: Path) -> None:
    satellite, _seen, clock, tries = broken(tmp_path)
    await _run_for(satellite, clock, 600)
    assert 2 <= len(tries) <= 4
    assert min(b - a for a, b in zip(tries, tries[1:], strict=False)) >= 60
    assert satellite.last_error == "engines: RuntimeError" and satellite.pipeline is None


async def test_the_wait_has_an_upper_limit(tmp_path: Path) -> None:
    satellite, _seen, clock, tries = broken(tmp_path)
    await _run_for(satellite, clock, 1800)
    assert max(b - a for a, b in zip(tries, tries[1:], strict=False)) <= 301


async def test_switching_the_group_off_and_on_tries_at_once(tmp_path: Path) -> None:
    satellite, seen, clock, tries = broken(tmp_path)
    await _run_for(satellite, clock, 1)
    seen["flags"]["allowed"] = False
    await satellite.refresh()
    seen["flags"]["allowed"] = True
    await satellite.refresh()
    assert len(tries) == 2


async def test_a_lost_connection_does_not_shorten_the_wait(tmp_path: Path) -> None:
    satellite, _seen, clock, tries = broken(tmp_path)
    for _ in range(20):
        await satellite.refresh()
        satellite.connection(False)
        await satellite.refresh()
        satellite.connection(True)
        clock.now += 1
    assert len(tries) == 1


async def test_changed_voice_settings_try_at_once(tmp_path: Path) -> None:
    satellite, _seen, clock, tries = broken(tmp_path)
    current = [VoiceSettings()]
    satellite.settings = lambda: current[0]
    await _run_for(satellite, clock, 1)
    current[0] = VoiceSettings(tts_engine="piper")
    await satellite.refresh()
    assert len(tries) == 2


async def test_a_pipeline_that_does_not_start_frees_the_models(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    satellite, seen = make_satellite(tmp_path)
    clock = Clock()
    satellite.clock = clock
    engines = seen["engines"]

    async def no_device() -> None:
        raise OSError("no microphone")

    monkeypatch.setattr(engines.audio_in, "start", no_device)
    satellite.connection(True)
    with pytest.raises(OSError):
        await satellite.refresh()
    await _run_for(satellite, clock, 30)
    assert seen["loads"] == 1 and engines.tts.unloaded
    assert satellite.engines is None and satellite.pipeline is None
    assert satellite.last_error == "engines: OSError"


@pytest.mark.parametrize("failure", [RuntimeError("no voice"), asyncio.CancelledError()])
async def test_speech_recognition_is_freed_when_the_voice_does_not_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: BaseException
) -> None:
    from nox.worker import main as worker

    unloaded: list[str] = []

    class Stt(FakeStt):
        async def unload(self) -> None:
            unloaded.append("stt")

    parts = {"stt": Stt(), "tts": FakeTts(), "audio_in": None, "audio_out": None}

    async def no_voice(_tts: Any, _cfg: Any) -> Any:
        raise failure

    monkeypatch.setattr(worker, "build_components", lambda _cfg, service: parts)
    monkeypatch.setattr(worker, "load_tts", no_voice)
    with pytest.raises(type(failure)):
        await load_engines(VoiceSettings(), tmp_path)
    assert unloaded == ["stt"]
