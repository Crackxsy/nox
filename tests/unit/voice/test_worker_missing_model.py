"""A voice worker without its speech model stays up, speaks, and says why it cannot hear."""

from __future__ import annotations

import asyncio
import sys
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest

from nox.core.boot.health import core_health_checks
from nox.core.boot.workers import WorkerSupervisor
from nox.core.config import VoiceConfig
from nox.core.events import HealthStatus
from nox.core.health_reasons import is_reason_code
from nox.ipc.dispatch import RequestContext
from nox.ipc.handlers.core import CoreHandlers, WorkerReady
from nox.voice.echo import OutputKind
from nox.voice.engine_status import (
    CANNOT_BOTH,
    CANNOT_HEAR,
    CANNOT_SPEAK,
    FALLBACK_VOICE,
    SPEECH_MODEL_CORRUPT,
    SPEECH_MODEL_MISSING,
    SPEECH_MODEL_UNSUPPORTED,
    SPEECH_MODEL_UNVERIFIED,
    engine_health,
    hearing_state_for,
    loggable_error,
)
from nox.voice.models import (
    WHISPER_HASH_MISMATCH,
    WHISPER_INCOMPLETE,
    WHISPER_UNPINNED,
    WhisperModelError,
    whisper_folder,
)
from nox.voice.stt.faster_whisper_engine import FasterWhisperStt, WhisperModelMissingError
from nox.worker import main as worker_main
from tests.unit.voice.conftest import (
    FakeAudioInput,
    FakeAudioOutput,
    FakeIpcClient,
    FakeTts,
)
from tests.unit.voice.whisper_fixtures import pin_fake_model, write_fake_model


@pytest.fixture
def no_whisper_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """faster-whisper with nothing on disk, as `local_files_only=True` reports it."""

    class Missing:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            raise FileNotFoundError("Cannot find an appropriate cached snapshot folder")

    module = types.ModuleType("faster_whisper")
    module.WhisperModel = Missing  # type: ignore[attr-defined]
    # The speech detector looks for its model next to the package.
    module.__file__ = str(tmp_path / "faster_whisper" / "__init__.py")
    monkeypatch.setitem(sys.modules, "faster_whisper", module)


async def test_the_worker_runs_and_speaks_without_the_speech_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_whisper_model: None
) -> None:
    client = FakeIpcClient()
    tts = FakeTts()
    workers: list[worker_main.VoiceWorker] = []

    class Recorded(worker_main.VoiceWorker):
        def __init__(self, **kwargs: Any) -> None:
            super().__init__(**kwargs)
            workers.append(self)

    async def eventually(done: Callable[[], bool]) -> None:
        async with asyncio.timeout(10):
            while not done():
                assert not task.done(), "the worker ended instead of running without the model"
                await asyncio.sleep(0.01)

    # No sound hardware: the input side gets a fixed output kind and no device list.
    real_chain = worker_main.build_capture_chain
    monkeypatch.setattr(
        worker_main,
        "build_capture_chain",
        lambda *a, **k: real_chain(
            *a,
            **k,
            probe=types.SimpleNamespace(kind=lambda _device: OutputKind.HEADPHONES),
            spawn=lambda work: work(),
        ),
    )
    monkeypatch.setattr(worker_main, "build_wake_gate", lambda _cfg: None)
    monkeypatch.setattr("nox.voice.audio.input_device_names", list)
    monkeypatch.setattr(worker_main, "VoiceWorker", Recorded)
    monkeypatch.setattr("nox.ipc.client.IpcClient", lambda *_a, **_k: client)
    monkeypatch.setattr(
        worker_main,
        "build_components",
        lambda _cfg, *, service: {
            "audio_in": FakeAudioInput(),
            "audio_out": FakeAudioOutput(),
            "stt": FasterWhisperStt(model_size="small", models_dir=str(tmp_path)),
            "tts": tts,
        },
    )

    config = VoiceConfig(models_dir=str(tmp_path))
    task = asyncio.create_task(
        worker_main.run_worker("voice", "ws://127.0.0.1:1/ws", "token", config)
    )
    await eventually(lambda: any(n == "worker.ready" for n, _ in client.requests))

    ready = [p for n, p in client.requests if n == "worker.ready"]
    assert ready == [
        {"service": "voice", "speech": "ok", "hearing": "missing", "stt_model": "small"}
    ]
    answer = await client.deliver_request("tts.speak", {"utterance_id": "u1", "text": "Hallo"})
    await eventually(lambda: any(n == "tts.finished" for n, _ in client.events))
    assert answer["accepted"] is True
    assert [p["ok"] for n, p in client.events if n == "tts.finished"] == [True]

    workers[0].request_stop()
    await task


async def test_no_voice_at_all_leaves_the_hearing_working(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Engine:
        def __init__(self, engine_id: str, error: Exception | None = None) -> None:
            self.id, self.error = engine_id, error

        async def load(self) -> None:
            if self.error is not None:
                raise self.error

    broken_piper = Engine("piper", FileNotFoundError("voice model missing"))
    monkeypatch.setattr(worker_main, "build_piper", lambda *_a, **_k: broken_piper)
    stt = Engine("faster-whisper")

    got_stt, got_tts, report = await worker_main.load_engines(
        stt, Engine("supertonic", ImportError("not installed")), VoiceConfig()
    )

    assert got_stt is stt and got_tts.id == "none"
    assert report == {"speech": "none", "hearing": "ok"}


@pytest.mark.parametrize(
    ("speech", "hearing", "status", "code"),
    [
        ("none", "ok", HealthStatus.LIMITED, CANNOT_SPEAK),
        ("ok", "none", HealthStatus.LIMITED, CANNOT_HEAR),
        ("none", "missing", HealthStatus.UNAVAILABLE, CANNOT_BOTH),
        ("fallback", "ok", HealthStatus.LIMITED, FALLBACK_VOICE),
    ],
)
def test_the_health_line(speech: str, hearing: str, status: HealthStatus, code: str) -> None:
    result = engine_health(speech, hearing, "small")

    assert result == (status, code)
    assert is_reason_code(code)


def test_a_model_nox_cannot_download_is_said_so() -> None:
    pinned = engine_health("ok", "missing", "small")
    unpinned = engine_health("ok", "missing", "medium")

    assert pinned == (HealthStatus.LIMITED, SPEECH_MODEL_MISSING)
    assert unpinned == (HealthStatus.LIMITED, SPEECH_MODEL_UNSUPPORTED)


def test_a_model_without_a_hash_or_with_wrong_files_is_said_so_in_fixed_words() -> None:
    assert engine_health("ok", "unverified", "medium") == (
        HealthStatus.LIMITED,
        SPEECH_MODEL_UNVERIFIED,
    )
    assert engine_health("ok", "corrupt", "small") == (HealthStatus.LIMITED, SPEECH_MODEL_CORRUPT)


@pytest.mark.parametrize(
    ("error", "word"),
    [
        (WhisperModelMissingError("not installed"), "missing"),
        (WhisperModelError(WHISPER_UNPINNED), "unverified"),
        (WhisperModelError(WHISPER_HASH_MISMATCH), "corrupt"),
        (WhisperModelError(WHISPER_INCOMPLETE), "corrupt"),
        (RuntimeError("anything else"), "none"),
    ],
)
def test_what_the_worker_reports_for_each_way_the_speech_model_fails(
    error: Exception, word: str
) -> None:
    assert hearing_state_for(error) == word


async def test_a_swapped_speech_model_is_never_loaded_and_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin_fake_model(monkeypatch, "small")
    write_fake_model(whisper_folder(tmp_path, "small"))
    (whisper_folder(tmp_path, "small") / "model.bin").write_bytes(b"swapped")
    loaded: list[str] = []

    class Spy:
        def __init__(self, source: str, **_kwargs: Any) -> None:
            loaded.append(source)

    module = types.ModuleType("faster_whisper")
    module.WhisperModel = Spy  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "faster_whisper", module)

    class Silent:
        id = "silent"

        async def load(self) -> None:
            return None

    stt = FasterWhisperStt(model_size="small", models_dir=str(tmp_path))
    _, _, report = await worker_main.load_engines(stt, Silent(), VoiceConfig())

    assert loaded == []
    assert report == {"speech": "ok", "hearing": "corrupt", "stt_model": "small"}


def test_nothing_to_say_when_both_work() -> None:
    assert engine_health("ok", "ok") is None


async def test_what_the_worker_reports_when_ready_reaches_the_health_line() -> None:
    workers = WorkerSupervisor(
        job=cast("Any", None),
        command=["worker"],
        cwd=Path("."),
        hub_url=lambda: "ws://127.0.0.1:1/ws",
        data_dir=Path("."),
    )
    workers.attach("voice", "worker:voice")

    class Health:
        async def run_once(self) -> None:
            return None

    class Core:
        health = Health()

        def __init__(self) -> None:
            self.workers = workers

        def spawn_task(self, coro: Any) -> None:
            coro.close()

    handlers = CoreHandlers(cast("Any", Core()))
    ctx = cast("RequestContext", types.SimpleNamespace(client_id="worker:voice"))

    await handlers.worker_ready(
        ctx, WorkerReady(service="voice", hearing="missing", stt_model="small")
    )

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
    assert reason == SPEECH_MODEL_MISSING


@pytest.mark.parametrize(
    "error",
    [
        # what Windows really writes: the path twice over, backslashes doubled
        PermissionError(
            13,
            "Access is denied",
            "C:\\Users\\Someone Beispiel\\Nox\\models\\whisper-small\\model.bin",
        ),
        OSError(2, "No such file", "C:\\Users\\Someone Beispiel\\Nox\\models\\model.bin"),
        OSError(2, "No such file", "\\\\fileserver\\share\\Someone Beispiel\\model.bin"),
        OSError(2, "No such file", "/home/someone beispiel/nox/models/model.bin"),
        OSError(
            "[WinError 5] Access is denied: 'C:\\Users\\Someone Beispiel\\Nox\\models\\model.bin'"
        ),
        WhisperModelMissingError(
            "the speech model 'small' is not installed in C:\\Users\\Someone Beispiel\\Nox"
        ),
        RuntimeError("Unable to open file 'model.bin' in model 'C:/Users/Someone Beispiel/models'"),
    ],
)
def test_the_worker_log_never_carries_a_folder_whatever_the_path_looks_like(
    error: Exception,
) -> None:
    logged = loggable_error(error)
    for part in (
        "Someone",
        "Beispiel",
        "Users",
        "fileserver",
        "share",
        "someone",
        "\\",
        "/",
        "C:",
    ):
        assert part not in logged, logged
    assert logged.startswith(type(error).__name__)


def test_the_worker_log_keeps_the_class_the_reason_and_the_file_name() -> None:
    denied = PermissionError(13, "Access is denied", "C:\\Users\\Someone Beispiel\\model.bin")
    assert loggable_error(denied) == "PermissionError: Access is denied: model.bin"
    assert loggable_error(WhisperModelError(WHISPER_HASH_MISMATCH)) == (
        "WhisperModelError: hash_mismatch"
    )
    assert loggable_error(ImportError("No module named 'faster_whisper'")) == (
        "ImportError: No module named 'faster_whisper'"
    )
