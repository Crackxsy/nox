"""No folder of the user (so often their name) reaches a log line, a `detail` or a health text of
the voice package. Every path and name in here is made up.

The same exception is raised with each of the shapes a path takes on a real machine: spaces in a
folder name, doubled backslashes (a `repr`), a UNC share, another drive, a umlaut in the user name
and a POSIX home. A test fails as soon as one of the shapes leaks a part of it."""

from __future__ import annotations

import asyncio
import getpass
import sys
import types
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, ValidationError

from nox.core.config import VoiceConfig
from nox.core.events import E, HealthStatus
from nox.voice import engine_status, models, vad_silero
from nox.voice.capture_health import CaptureMonitor, CaptureNotice, CaptureSupervisor
from nox.voice.engine_status import loggable_error, safe_detail
from nox.voice.models import ModelFile, download_files
from nox.voice.service import VoiceModelService
from nox.voice.stt import wake_gate
from nox.voice.stt.wake_gate import build_detector
from nox.voice.vad import EnergyVad
from nox.voice.vad_silero import build_vad, open_session
from nox.worker import heartbeat
from nox.worker import main as worker_main
from nox.worker.heartbeat import heartbeat_loop
from tests.unit.voice.conftest import FakeIpcClient
from tests.unit.voice.test_capture_supervision import Rig

# Where the pieces of a made-up person's folder would show: (a path as it is written, the parts
# that must not come out of it).
LOCATIONS: list[tuple[str, tuple[str, ...]]] = [
    (r"C:\Users\Example Person\AppData\Nox\models", ("Example", "Person", "Users", "AppData")),
    (r"C:\\Users\\Example Person\\Nox\\models", ("Example", "Person", "Users")),
    (r"\\fileserver\share\Example Person\models", ("fileserver", "share", "Example", "Person")),
    (r"D:\Users\Example Jörg Müller\Nox\models", ("Example", "Jörg", "Müller", "Users")),
    ("C:/Users/Example Person/Nox/models", ("Example", "Person", "Users")),
    ("/home/example person/.local/nox/models", ("example", "person", "home")),
]
LOCATION_IDS = ["spaces", "doubled", "unc", "umlaut", "slashes", "posix"]
PATH_SHAPES = pytest.mark.parametrize(("folder", "secrets"), LOCATIONS, ids=LOCATION_IDS)


def _leaks(text: str, secrets: tuple[str, ...]) -> list[str]:
    return [part for part in (*secrets, "\\", "C:", "D:") if part in text]


def _assert_clean(text: str, secrets: tuple[str, ...]) -> None:
    assert not _leaks(text, secrets), text


class Recorder:
    """Stands in for a module's `log`; every call is kept as one string."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def __getattr__(self, level: str) -> Callable[..., None]:
        def record(event: str, **fields: Any) -> None:
            self.lines.append(f"{level} {event} " + " ".join(f"{k}={v}" for k, v in fields.items()))

        return record

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


@pytest.fixture
def as_user(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Callable[[str], None]]:
    """Make this computer belong to a made-up user. The names are cached, so the cache is
    cleared around the test."""

    def become(name: str) -> None:
        for key in ("USERNAME", "USER", "LOGNAME"):
            monkeypatch.setenv(key, name)
        home = tmp_path / name
        monkeypatch.setenv("USERPROFILE", str(home))
        monkeypatch.setenv("HOME", str(home))
        engine_status._personal_patterns.cache_clear()

    yield become
    engine_status._personal_patterns.cache_clear()


@pytest.fixture
def named_user(as_user: Callable[[str], None]) -> str:
    """This computer belongs to a user called `Jessamine` (nobody)."""
    as_user("Jessamine")
    return "Jessamine"


# ---- loggable_error ---------------------------------------------------------------------------


@PATH_SHAPES
def test_an_error_text_names_no_folder_whatever_shape_the_path_has(
    folder: str, secrets: tuple[str, ...]
) -> None:
    errors: list[BaseException] = [
        OSError(13, "Access is denied", f"{folder}\\model.bin"),
        OSError(f"[WinError 5] Access is denied: {folder!r}"),
        RuntimeError(f"Load model from {folder}/silero.onnx failed"),
        FileNotFoundError(f"model files missing in {folder}"),
        ValueError(repr(folder)),
    ]
    for error in errors:
        _assert_clean(loggable_error(error), secrets)


def test_the_folder_a_mkdir_names_is_not_taken_for_a_file() -> None:
    made = FileExistsError(17, "Cannot create a file when that file already exists", "Nox Models")
    assert loggable_error(made) == (
        "FileExistsError: Cannot create a file when that file already exists"
    )
    nested = PermissionError(13, "Access is denied", r"C:\Users\Example Person\Nox Models")
    assert "Example" not in loggable_error(nested)
    assert "Nox Models" not in loggable_error(nested)


def test_a_file_name_stays_for_the_one_who_reads_the_log() -> None:
    denied = PermissionError(13, "Access is denied", r"C:\Users\Example Person\kokoro-v1.0.onnx")
    assert loggable_error(denied) == "PermissionError: Access is denied: kokoro-v1.0.onnx"


def test_a_message_that_only_holds_the_user_name_is_not_kept(named_user: str) -> None:
    assert loggable_error(PermissionError(f"{named_user} may not open the microphone")) == (
        "PermissionError"
    )
    assert loggable_error(RuntimeError("no access for JESSAMINE")) == "RuntimeError"
    assert loggable_error(OSError(13, f"Access is denied for {named_user}")) == "PermissionError"
    # ... nor a file that carries it
    named = OSError(2, "No such file", f"C:\\Temp\\{named_user}.onnx")
    assert named_user not in loggable_error(named)
    assert loggable_error(RuntimeError("nothing personal here")) == (
        "RuntimeError: nothing personal here"
    )


def test_a_detail_from_another_process_loses_its_path_and_keeps_its_class(
    named_user: str,
) -> None:
    assert safe_detail("ConnectError: no route") == "ConnectError: no route"
    assert safe_detail("onnx/vocoder.onnx: ConnectError: no route").startswith("onnx/vocoder.onnx")
    assert safe_detail(r"PermissionError: [WinError 5] 'C:\Users\Example Person\x.onnx'") == (
        "PermissionError"
    )
    assert safe_detail("OSError: '/home/example person/models/x.onnx'") == "OSError"
    assert safe_detail(f"PermissionError: {named_user} has no access") == "PermissionError"
    assert safe_detail(r"\\fileserver\share\x.onnx") == "failed"
    assert safe_detail("") == "failed"


# ---- whole words, not parts of them -----------------------------------------------------------


@pytest.mark.parametrize(
    ("user", "harmless", "personal"),
    [
        ("pi", "the api pipeline of the pipe failed", "access denied for pi"),
        ("pi", "spinning up", "PI may not open the microphone"),
        ("max", "max retries exceeded", "access denied for max"),
        ("max", "maximum size exceeded", "max's folder is read only"),
        ("max", "max_tokens must be positive", "user max is not allowed"),
        ("ann", "cannot open the channel", "ann may not open the microphone"),
    ],
)
def test_a_user_name_counts_as_a_word_of_its_own_only(
    user: str, harmless: str, personal: str, as_user: Callable[[str], None]
) -> None:
    as_user(user)
    assert loggable_error(RuntimeError(harmless)) == f"RuntimeError: {harmless}"
    assert safe_detail(harmless) == harmless
    assert loggable_error(RuntimeError(personal)) == "RuntimeError"
    assert safe_detail(personal) == "failed"


@pytest.mark.parametrize("user", ["pi", "max"])
def test_a_short_or_common_user_name_in_a_path_is_still_dropped(
    user: str, as_user: Callable[[str], None]
) -> None:
    as_user(user)
    assert safe_detail(f"OSError: cannot read Users/{user}/models") == "OSError"
    named = OSError(2, "No such file", f"C:\\Temp\\{user}.onnx")
    assert loggable_error(named) == "FileNotFoundError: No such file"


@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_a_user_name_with_an_umlaut_is_found_in_either_unicode_form(
    form: str, as_user: Callable[[str], None]
) -> None:
    as_user(unicodedata.normalize("NFC", "Jörg"))
    text = unicodedata.normalize(form, "access denied for Jörg")
    assert loggable_error(RuntimeError(text)) == "RuntimeError"
    as_user(unicodedata.normalize("NFD", "Jörg"))
    assert loggable_error(RuntimeError(text)) == "RuntimeError"


def test_the_user_name_is_looked_up_once(named_user: str, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[int] = []

    def getuser() -> str:
        asked.append(1)
        return named_user

    monkeypatch.setattr(getpass, "getuser", getuser)
    for _ in range(3):
        loggable_error(RuntimeError("nothing personal here"))
    assert len(asked) == 1


# ---- what an error says without its values ----------------------------------------------------


def _status_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "https://example.invalid/Example/model.onnx")
    response = httpx.Response(status, request=request)
    return httpx.HTTPStatusError(
        f"Client error '{status}' for url '{request.url}'", request=request, response=response
    )


@pytest.mark.parametrize(
    ("status", "text"),
    [(404, "HTTP 404 Not Found"), (503, "HTTP 503 Service Unavailable")],
)
def test_a_refused_download_keeps_the_status_and_not_the_address(
    status: int, text: str, tmp_path: Path
) -> None:
    out: list[str] = []
    files = {"onnx/a.onnx": ModelFile("https://huggingface.co/a", 5, "")}
    with _failing_stream(_status_error(status)):
        assert download_files(tmp_path, files, echo=out.append) == models.EXIT_FAILED
    failed = next(line for line in out if line.startswith("failed"))
    assert failed == f"failed   onnx/a.onnx: HTTPStatusError: {text}"
    detail = safe_detail(failed.removeprefix("failed"))
    assert detail == f"onnx/a.onnx: HTTPStatusError: {text}"


def test_a_config_the_worker_refuses_is_logged_with_field_and_kind_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded = Recorder()
    monkeypatch.setattr(worker_main, "log", recorded)
    worker = object.__new__(worker_main.VoiceWorker)
    worker.default_config = VoiceConfig()
    raw = {"tts": {"engine": r"C:\Users\Example Person\voice"}}
    assert worker._resolve_config(raw) is worker.default_config
    assert "tts.engine (literal_error)" in recorded.text
    assert "Example" not in recorded.text and "\\" not in recorded.text


def test_a_key_from_the_input_that_is_no_field_name_is_not_repeated(named_user: str) -> None:
    class Strict(BaseModel):
        sizes: dict[str, int]

    with pytest.raises(ValidationError) as raised:
        Strict.model_validate({"sizes": {named_user: "x", r"C:\Temp\a": "y", "small": "z"}})
    assert loggable_error(raised.value) == (
        "ValidationError: sizes.? (int_parsing), sizes.? (int_parsing), sizes.small (int_parsing)"
    )


# ---- the capture notice (pipeline.py) ---------------------------------------------------------


@pytest.mark.parametrize(
    ("failures", "notice", "code"),
    [
        (3, CaptureNotice.DEAF, "mic_no_input"),
        (1, CaptureNotice.UNSTABLE, "mic_retrying"),
        (0, CaptureNotice.RECOVERED, "ok"),
    ],
)
async def test_the_capture_notice_carries_a_code_and_no_device_name(
    failures: int, notice: CaptureNotice, code: str
) -> None:
    rig = Rig()
    monitor = rig.pipeline._capture
    for _ in range(failures):
        monitor.failure("cannot open the microphone: Headset (Example Person)")
    rig.pipeline._announce_capture(notice)
    await asyncio.gather(*rig.pipeline._notice_tasks)
    assert rig.events == [(E.VOICE_CAPTURE_NOTICE, {"notice": str(notice), "reason": code})]


# ---- the download tile (service.py) -----------------------------------------------------------


class _Process:
    def __init__(self, lines: list[bytes], code: int) -> None:
        self.pid = 1
        self.returncode: int | None = None
        self.code = code
        self.stdout = _Out(lines)

    async def wait(self) -> int:
        self.returncode = self.code
        return self.code

    def terminate(self) -> None:
        self.returncode = 1


class _Out:
    def __init__(self, lines: list[bytes]) -> None:
        self.lines = list(lines)

    async def readline(self) -> bytes:
        return self.lines.pop(0) if self.lines else b""


async def _download(
    tmp_path: Path, spawn: Callable[[Any], Any], monkeypatch: pytest.MonkeyPatch
) -> tuple[VoiceModelService, Recorder]:
    from nox.voice import service as service_module

    recorded = Recorder()
    monkeypatch.setattr(service_module, "log", recorded)
    service = VoiceModelService(
        engine=lambda: "supertonic",
        models_root=lambda: tmp_path,
        privacy_mode=lambda: "balanced",
        spawn=spawn,
    )
    service.download()
    for _ in range(200):
        if not service.running:
            break
        await asyncio.sleep(0.01)
    return service, recorded


@PATH_SHAPES
async def test_a_process_that_cannot_start_puts_no_folder_in_the_tile_or_the_log(
    folder: str, secrets: tuple[str, ...], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(_argv: Any) -> Any:
        raise FileNotFoundError(2, "The system cannot find the file", f"{folder}\\python.exe")

    service, recorded = await _download(tmp_path, broken, monkeypatch)
    assert service.outcome == "failed"
    assert service.detail == "FileNotFoundError"
    _assert_clean(service.detail, secrets)
    _assert_clean(recorded.text, secrets)
    assert "voice.model_download_failed" in recorded.text


@PATH_SHAPES
async def test_a_failure_line_from_the_download_puts_no_folder_in_the_tile(
    folder: str, secrets: tuple[str, ...], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    text = f"failed   onnx/vocoder.onnx: PermissionError: [WinError 5] Access is denied: {folder!r}"
    lines = [
        (json.dumps({"type": "log", "text": text}) + "\n").encode(),
        (json.dumps({"type": "result", "code": 1}) + "\n").encode(),
    ]

    async def spawn(_argv: Any) -> Any:
        return _Process(lines, 1)

    service, recorded = await _download(tmp_path, spawn, monkeypatch)
    assert service.outcome == "failed"
    _assert_clean(service.detail, secrets)
    assert service.detail.startswith("PermissionError")
    _assert_clean(recorded.text, secrets)


@PATH_SHAPES
def test_a_part_file_that_cannot_be_removed_logs_no_folder(
    folder: str, secrets: tuple[str, ...], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nox.voice import service as service_module

    recorded = Recorder()
    monkeypatch.setattr(service_module, "log", recorded)
    (tmp_path / "x.onnx.part").write_bytes(b"half")

    def refuse(self: Path, *_args: Any, **_kwargs: Any) -> None:
        raise PermissionError(13, "Access is denied", f"{folder}\\{self.name}")

    monkeypatch.setattr(Path, "unlink", refuse)
    service = VoiceModelService(
        engine=lambda: "supertonic",
        models_root=lambda: tmp_path,
        privacy_mode=lambda: "balanced",
        spawn=lambda _argv: None,  # type: ignore[arg-type,return-value]
    )
    service._directory = tmp_path
    service._abort_reason = "offline"
    service._finish_privacy_abort("supertonic")
    assert "voice.model_part_not_removed" in recorded.text
    _assert_clean(recorded.text, secrets)
    assert "Access is denied" in recorded.text


# ---- the downloader's own line (models.py) ----------------------------------------------------


@contextmanager
def _failing_stream(error: BaseException) -> Iterator[None]:
    patch = pytest.MonkeyPatch()

    @contextmanager
    def stream(*_args: Any, **_kwargs: Any) -> Iterator[Any]:
        raise error
        yield  # pragma: no cover

    patch.setattr(httpx.Client, "stream", lambda _, *a, **kw: stream(*a, **kw))
    try:
        yield
    finally:
        patch.undo()


@PATH_SHAPES
def test_the_downloader_says_why_it_failed_without_a_folder(
    folder: str, secrets: tuple[str, ...], tmp_path: Path
) -> None:
    out: list[str] = []
    files = {"onnx/a.onnx": ModelFile("https://huggingface.co/a", 5, "")}
    error = OSError(13, "Access is denied", f"{folder}\\a.onnx.part")
    with _failing_stream(error):
        assert download_files(tmp_path, files, echo=out.append) == models.EXIT_FAILED
    failed = [line for line in out if line.startswith("failed")]
    assert failed
    for line in failed:
        _assert_clean(line, secrets)
    assert "PermissionError" in failed[0] and "a.onnx.part" in failed[0]


# ---- the voice activity model (vad_silero.py) -------------------------------------------------


@PATH_SHAPES
def test_a_model_that_onnx_refuses_names_no_folder(
    folder: str, secrets: tuple[str, ...], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded = Recorder()
    monkeypatch.setattr(vad_silero, "log", recorded)
    (tmp_path / vad_silero.MODEL_FILE).write_bytes(b"x")
    monkeypatch.setattr(vad_silero, "verify_model", lambda _path: None)

    class Session:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError(
                f"[ONNXRuntimeError] : 7 : INVALID_PROTOBUF : Load model from {folder}\\silero.onnx"
            )

    fake = types.SimpleNamespace(
        SessionOptions=lambda: types.SimpleNamespace(), InferenceSession=Session
    )
    monkeypatch.setitem(sys.modules, "onnxruntime", fake)

    with pytest.raises(vad_silero.SileroModelError) as raised:
        open_session(tmp_path / vad_silero.MODEL_FILE)
    _assert_clean(str(raised.value), secrets)

    vad = build_vad(models_dir=tmp_path, open_model=open_session)
    assert vad.health()[1] == "speech detection: energy fallback (load_failed)"
    _assert_clean(recorded.text, secrets)
    assert "voice.vad_unavailable" in recorded.text


@PATH_SHAPES
def test_a_block_that_fails_while_running_logs_no_folder(
    folder: str, secrets: tuple[str, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    import numpy as np

    recorded = Recorder()
    monkeypatch.setattr(vad_silero, "log", recorded)

    class Broken:
        over_budget = False

        def is_speech(self, _frame: Any) -> bool:
            raise RuntimeError(f"cannot read {folder}\\state.bin")

        def reset(self) -> None:
            return None

    resilient = vad_silero.ResilientVad(Broken(), EnergyVad())  # type: ignore[arg-type]
    resilient.is_speech(np.zeros(512, dtype=np.float32))
    assert "voice.vad_degraded" in recorded.text
    _assert_clean(recorded.text, secrets)
    _assert_clean(resilient.health()[1], secrets)


# ---- the wake word (wake_gate.py) -------------------------------------------------------------


@PATH_SHAPES
def test_a_wake_word_model_that_does_not_load_names_no_folder(
    folder: str, secrets: tuple[str, ...], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded = Recorder()
    monkeypatch.setattr(wake_gate, "log", recorded)
    (tmp_path / "nox.onnx").write_bytes(b"x")

    def refuse(self: Any) -> None:
        raise ValueError(f"Load model from {folder}\\nox.onnx failed")

    monkeypatch.setattr(wake_gate.OpenWakeWordDetector, "load", refuse)
    detector = build_detector(engine="openwakeword", models_dir=tmp_path)
    assert detector.acoustic is False
    _assert_clean(detector.health()[1], secrets)
    _assert_clean(recorded.text, secrets)
    assert "voice.wake_detector_unavailable" in recorded.text


def test_a_missing_wake_word_model_does_not_name_the_folder(tmp_path: Path) -> None:
    folder = tmp_path / "Example Person"
    detector = build_detector(engine="openwakeword", models_dir=folder)
    reason = detector.health()[1]
    assert "Example" not in reason and str(tmp_path) not in reason


@PATH_SHAPES
def test_a_detector_that_fails_on_a_block_logs_no_folder(
    folder: str, secrets: tuple[str, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    import numpy as np

    recorded = Recorder()
    monkeypatch.setattr(wake_gate, "log", recorded)

    class Model:
        def predict(self, _pcm: Any) -> dict[str, float]:
            raise OSError(5, f"cannot read {folder}\\nox.onnx")

    detector = wake_gate.OpenWakeWordDetector([Path("nox.onnx")])
    detector._model = Model()
    detector.push(np.zeros(wake_gate.DETECTOR_BLOCK, dtype=np.float32))
    assert "voice.wake_detector_failed" in recorded.text
    _assert_clean(recorded.text, secrets)


# ---- the speech engines' health text ----------------------------------------------------------


@PATH_SHAPES
async def test_the_missing_model_reason_of_the_speech_engines_names_no_folder(
    folder: str, secrets: tuple[str, ...], tmp_path: Path
) -> None:
    from nox.voice.tts.kokoro_engine import KokoroTts
    from nox.voice.tts.supertonic_engine import SupertonicTts

    for engine in (
        KokoroTts(models_dir=tmp_path / "Example Person"),
        SupertonicTts(models_dir=tmp_path / "Example Person"),
    ):
        _status, reason = await engine.health()
        assert "Example" not in reason and str(tmp_path) not in reason
        assert "missing" in reason


# ---- the worker (main.py, heartbeat.py, capture) ----------------------------------------------


class _Engine:
    def __init__(self, engine_id: str, error: BaseException | None) -> None:
        self.id = engine_id
        self.error = error
        self.sample_rate = 22050
        self.loaded_voices = ["v"]
        self.load_time_ms = 1.0

    async def load(self) -> None:
        if self.error is not None:
            raise self.error

    async def health(self) -> tuple[HealthStatus, str]:
        return HealthStatus.AVAILABLE, "voices: v"


@PATH_SHAPES
async def test_the_fallback_voice_reason_names_no_folder(
    folder: str, secrets: tuple[str, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded = Recorder()
    monkeypatch.setattr(worker_main, "log", recorded)
    monkeypatch.setattr(
        worker_main, "build_piper", lambda _voice, *, configured_voice=True: _Engine("piper", None)
    )
    wanted = _Engine("supertonic", FileNotFoundError(f"model files missing in {folder}"))
    tts = await worker_main.load_tts(wanted, VoiceConfig())
    _assert_clean(tts.reason, secrets)
    _assert_clean(recorded.text, secrets)
    _assert_clean((await tts.health())[1], secrets)


@PATH_SHAPES
async def test_a_failing_heartbeat_logs_no_folder(
    folder: str, secrets: tuple[str, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded = Recorder()
    monkeypatch.setattr(heartbeat, "log", recorded)
    beats = {"n": 0}

    async def no_wait(_stop: asyncio.Event, _timeout: float) -> bool:
        beats["n"] += 1
        return beats["n"] >= 2

    monkeypatch.setattr(heartbeat, "wait_or_stop", no_wait)

    def extra() -> dict[str, Any]:
        raise OSError(5, f"cannot read {folder}\\report.json")

    class Client(FakeIpcClient):
        async def request(self, *_args: Any, **_kwargs: Any) -> Any:
            raise ConnectionError(f"hub at {folder} is gone")

    await heartbeat_loop(
        Client(), asyncio.Event(), status=lambda: "running", interval_s=1.0, extra=extra
    )
    assert "extra_failed" in recorded.text and "heartbeat_failed" in recorded.text
    _assert_clean(recorded.text, secrets)


@PATH_SHAPES
async def test_a_capture_that_stops_keeps_no_folder_in_its_reason(
    folder: str, secrets: tuple[str, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    from nox.voice import capture_health

    recorded = Recorder()
    monkeypatch.setattr(capture_health, "log", recorded)
    monitor = CaptureMonitor()

    async def listen() -> None:
        raise OSError(-9996, f"Invalid input device {folder}\\mic")

    async def reopen() -> None:
        raise OSError(-9996, f"cannot reopen {folder}\\mic")

    supervisor = CaptureSupervisor(
        monitor=monitor,
        listen=listen,
        is_active=lambda: True,
        reopen=reopen,
        announce=lambda _notice: None,
        stopped=lambda: False,
    )
    await supervisor._guarded_listen()
    assert "voice.capture_failed" in recorded.text
    _assert_clean(monitor.reason, secrets)
    _assert_clean(recorded.text, secrets)
