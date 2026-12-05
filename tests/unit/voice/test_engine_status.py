"""A voice worker without a voice or without a speech model stays up and says so."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest

from nox.core.boot.health import core_health_checks
from nox.core.boot.workers import WorkerSupervisor
from nox.core.config.speech import VoiceConfig
from nox.core.events import HealthStatus
from nox.ipc.dispatch import RequestContext
from nox.ipc.handlers.core import CoreHandlers, WorkerReady
from nox.voice.engine_status import (
    CANNOT_BOTH,
    CANNOT_HEAR,
    CANNOT_SPEAK,
    engine_health,
)
from nox.worker import main as worker_main


class Engine:
    def __init__(self, engine_id: str, error: Exception | None = None) -> None:
        self.id = engine_id
        self.error = error

    async def load(self) -> None:
        if self.error is not None:
            raise self.error


async def test_both_engines_load() -> None:
    stt, tts = Engine("faster-whisper"), Engine("piper")

    got_stt, got_tts, report = await worker_main.load_engines(stt, tts, VoiceConfig())

    assert (got_stt, got_tts) == (stt, tts)
    assert report == {"speech": "ok", "hearing": "ok"}


async def test_a_missing_speech_model_leaves_the_voice_working() -> None:
    tts = Engine("piper")
    stt = Engine("faster-whisper", FileNotFoundError("no model"))

    got_stt, got_tts, report = await worker_main.load_engines(stt, tts, VoiceConfig())

    assert got_tts is tts and got_stt.id == "none"
    assert report == {"speech": "ok", "hearing": "none"}


async def test_no_voice_at_all_leaves_the_hearing_working(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broken_piper = Engine("piper", FileNotFoundError("voice model missing"))
    monkeypatch.setattr(worker_main, "build_piper", lambda *_a, **_k: broken_piper)
    stt = Engine("faster-whisper")

    got_stt, got_tts, report = await worker_main.load_engines(
        stt, Engine("supertonic", ImportError("not installed")), VoiceConfig()
    )

    assert got_stt is stt and got_tts.id == "none"
    assert report == {"speech": "none", "hearing": "ok"}


async def test_the_fallback_voice_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker_main, "build_piper", lambda *_a, **_k: Engine("piper"))

    _, _, report = await worker_main.load_engines(
        Engine("faster-whisper"), Engine("supertonic", ImportError("x")), VoiceConfig()
    )

    assert report["speech"] == "fallback"


@pytest.mark.parametrize(
    ("speech", "hearing", "status", "start"),
    [
        ("none", "ok", HealthStatus.LIMITED, CANNOT_SPEAK + ":"),
        ("ok", "none", HealthStatus.LIMITED, CANNOT_HEAR + ":"),
        ("none", "none", HealthStatus.UNAVAILABLE, CANNOT_BOTH + ":"),
        ("fallback", "ok", HealthStatus.LIMITED, "speaking with the fallback voice"),
    ],
)
def test_the_health_line(speech: str, hearing: str, status: HealthStatus, start: str) -> None:
    result = engine_health(speech, hearing)

    assert result is not None
    assert result[0] is status
    assert result[1].startswith(start)


def test_nothing_to_say_when_both_work() -> None:
    assert engine_health("ok", "ok") is None


class _Health:
    async def run_once(self) -> None:
        return None


class _Core:
    def __init__(self, workers: WorkerSupervisor) -> None:
        self.workers = workers
        self.health = _Health()

    def spawn_task(self, coro: Any) -> None:
        coro.close()


async def test_what_the_worker_reports_when_ready_reaches_the_health_line() -> None:
    workers = WorkerSupervisor(
        job=cast("Any", None),
        command=["worker"],
        cwd=Path("."),
        hub_url=lambda: "ws://127.0.0.1:1/ws",
        data_dir=Path("."),
    )
    workers.attach("voice", "worker:voice")
    handlers = CoreHandlers(cast("Any", _Core(workers)))
    ctx = cast("RequestContext", type("Ctx", (), {"client_id": "worker:voice"})())

    await handlers.worker_ready(ctx, WorkerReady(service="voice", speech="none"))

    checks = core_health_checks(
        database=lambda: None,
        vault_dir=lambda: Path("."),
        workers=workers,
        voice_enabled=True,
        tokens=lambda: None,
        providers=lambda: [],
    )
    status, reason = await next(c for c in checks if c.name == "voice").probe()
    assert status is HealthStatus.LIMITED
    assert reason.startswith(CANNOT_SPEAK)
