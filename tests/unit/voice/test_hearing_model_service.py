"""`voice.hearing.*`: the speech-recognition model, offered by the dashboard like the voice."""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nox.ipc.dispatch import RequestRegistry
from nox.voice import install as voice_install
from nox.voice import models
from nox.voice.model_setup import (
    JsonProgress,
    download_whisper_with_json_progress,
    hearing_status,
)
from nox.voice.service import HearingModelService
from nox.worker.main import parse_args
from tests.unit.voice.whisper_fixtures import FAKE_BYTES, pin_fake_model, write_fake_model


def _service(tmp_path: Path, model: str, privacy: str = "balanced") -> HearingModelService:
    async def never(_argv: Any) -> Any:
        raise AssertionError("no process may be started")

    return HearingModelService(
        engine=lambda: model,
        models_root=lambda: tmp_path,
        privacy_mode=lambda: privacy,
        spawn=never,
        python="python",
    )


def test_a_missing_model_is_offered_with_its_size(tmp_path: Path) -> None:
    status = hearing_status("small", tmp_path)
    assert not status.present and status.files == 1
    assert status.missing_bytes == 480_000_000 and status.license == "MIT"


def test_an_installed_model_is_present(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pin_fake_model(monkeypatch, "small")
    write_fake_model(tmp_path / "faster-whisper" / "whisper-small")
    assert hearing_status("small", tmp_path).present
    assert _service(tmp_path, "small").download()["outcome"] == "already_present"


def _count_hashing(monkeypatch: pytest.MonkeyPatch, pause_s: float = 0.0) -> list[Path]:
    """Record every file `models` hashes; a pause makes the hashing as slow as a big file."""
    hashed: list[Path] = []
    real = models._sha256  # noqa: SLF001

    def slow(path: Path) -> str:
        hashed.append(path)
        time.sleep(pause_s)
        return real(path)

    monkeypatch.setattr(models, "_sha256", slow)
    return hashed


async def test_the_status_never_hashes_and_the_loop_stays_free_while_a_big_model_is_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin_fake_model(monkeypatch, "small")
    write_fake_model(tmp_path / "faster-whisper" / "whisper-small")
    hashed = _count_hashing(monkeypatch, pause_s=0.25)  # four files, a second in all
    service = _service(tmp_path, "small")
    ticks = 0

    async def heartbeat() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.01)
            ticks += 1

    beat = asyncio.create_task(heartbeat())
    try:
        started = time.perf_counter()
        first = service.status()
        asked_for = time.perf_counter() - started
        assert asked_for < 0.1 and hashed == []  # an honest "checking", nothing read yet
        assert first["checking"] is True and first["present"] is False
        assert service.download()["reason"] == "checking"  # no download on a guess either
        await asyncio.sleep(0.2)
        assert ticks >= 10  # the loop kept turning while a thread hashed (0 when it hashes itself)
        assert service.status()["checking"] is True
        await service.settled()
    finally:
        beat.cancel()
    done = service.status()
    assert done["present"] is True and done["checking"] is False
    assert len(hashed) == len(FAKE_BYTES)


async def test_a_second_ask_does_not_hash_again_even_for_a_damaged_folder_of_the_same_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin_fake_model(monkeypatch, "small")
    folder = tmp_path / "faster-whisper" / "whisper-small"
    write_fake_model(folder)
    weights = folder / "model.bin"
    weights.write_bytes(b"X" + weights.read_bytes()[1:])  # one wrong byte, same size
    hashed = _count_hashing(monkeypatch)
    service = _service(tmp_path, "small")
    assert service.status()["checking"] is True
    await service.settled()
    first = len(hashed)
    assert first >= 1
    for _ in range(5):
        status = service.status()
        assert status["present"] is False and status["checking"] is False
    await service.settled()
    assert len(hashed) == first  # one verdict, remembered while size and mtime stay
    weights.write_bytes(FAKE_BYTES["model.bin"])  # replaced by the right bytes: judged anew
    os.utime(weights, ns=(2_000_000_000, 2_000_000_000))  # a coarse file clock must not hide it
    assert service.status()["checking"] is True
    await service.settled()
    assert service.status()["present"] is True and len(hashed) > first


async def test_a_folder_of_the_wrong_size_needs_no_hashing_at_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin_fake_model(monkeypatch, "small")
    folder = tmp_path / "faster-whisper" / "whisper-small"
    write_fake_model(folder)
    (folder / "model.bin").write_bytes(b"x")
    hashed = _count_hashing(monkeypatch)
    status = _service(tmp_path, "small").status()
    assert status["present"] is False and status["checking"] is False and hashed == []


async def test_a_finished_download_is_judged_off_the_loop_before_it_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin_fake_model(monkeypatch, "small")
    write_fake_model(tmp_path / "faster-whisper" / "whisper-small")
    service = _service(tmp_path, "small")
    after = await service._settled_model()  # noqa: SLF001 - what a finished download asks
    assert after.present and not after.checking


def test_weights_that_are_not_the_pinned_ones_are_not_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin_fake_model(monkeypatch, "small")
    folder = tmp_path / "faster-whisper" / "whisper-small"
    write_fake_model(folder)
    (folder / "model.bin").write_bytes(b"x")  # what a swapped file looks like from outside
    assert not hearing_status("small", tmp_path).present


def test_nothing_is_started_for_a_size_without_a_download_or_in_a_closed_mode(
    tmp_path: Path,
) -> None:
    unpinned = _service(tmp_path, "medium").download()
    assert unpinned["reason"] == "unavailable" and unpinned["files"] == 0
    assert _service(tmp_path, "small", "offline").download()["reason"] == "privacy_blocked"


def test_the_download_runs_in_the_worker_with_the_chosen_size(tmp_path: Path) -> None:
    argv = _service(tmp_path, "base")._argv("base")  # noqa: SLF001 - what would be spawned
    args = parse_args(argv[3:])
    assert args.download_whisper == "base" and args.progress_json
    assert args.models_dir == str(tmp_path)


def test_the_downloader_reports_the_result_and_the_reason(tmp_path: Path) -> None:
    lines: list[str] = []
    out = JsonProgress(write=lines.append)
    assert download_whisper_with_json_progress("small", tmp_path, out, download=_ok) == 0
    assert json.loads(lines[-1]) == {"type": "result", "code": 0}
    assert download_whisper_with_json_progress("small", tmp_path, out, download=_offline) == 1
    assert json.loads(lines[-1]) == {"type": "result", "code": 1}
    assert json.loads(lines[-2])["text"].startswith("failed OSError: no network")


def _ok(_model: str, _directory: Path) -> None:
    return None


def _offline(_model: str, _directory: Path) -> None:
    raise OSError("no network")


def test_the_core_registers_both_downloads_for_the_local_ui(tmp_path: Path) -> None:
    registry = RequestRegistry()
    core: Any = SimpleNamespace(
        config=SimpleNamespace(
            voice=SimpleNamespace(
                tts=SimpleNamespace(engine="supertonic"),
                stt=SimpleNamespace(model="small"),
                models_dir="",
            ),
            paths=SimpleNamespace(data_dir=str(tmp_path)),
            privacy=SimpleNamespace(mode="balanced"),
        ),
        registry=registry,
    )
    service = voice_install.install(core)
    assert isinstance(service.companion, HearingModelService)
    for name in ("voice.hearing.status", "voice.hearing.download"):
        registration = registry.get(name)
        assert registration is not None
        assert registration.allowed_roles == frozenset({"shell", "dashboard"})


async def test_a_finished_download_hashes_in_a_thread_and_afresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin_fake_model(monkeypatch, "small")
    write_fake_model(tmp_path / "faster-whisper" / "whisper-small")
    hashed = _count_hashing(monkeypatch, pause_s=0.25)
    service = _service(tmp_path, "small")
    await service._settled_model()  # noqa: SLF001 - remembers the verdict
    before = len(hashed)
    ticks = 0

    async def heartbeat() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.01)
            ticks += 1

    beat = asyncio.create_task(heartbeat())
    try:
        after = await service._settled_model()  # noqa: SLF001
    finally:
        beat.cancel()
    assert after.present
    assert len(hashed) - before == len(FAKE_BYTES)  # hashed again, whatever was remembered
    assert ticks >= 20  # and the loop kept turning for the second it took (0 when it hashes itself)


async def test_a_check_that_keeps_failing_is_given_up_with_a_next_step_not_repeated_forever(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin_fake_model(monkeypatch, "small")
    write_fake_model(tmp_path / "faster-whisper" / "whisper-small")
    attempts: list[Path] = []
    real = models._sha256  # noqa: SLF001
    locked = {"on": True}

    def scanner(path: Path) -> str:
        attempts.append(path)
        if locked["on"]:
            raise PermissionError(13, "The process cannot access the file", str(path))
        return real(path)

    monkeypatch.setattr(models, "_sha256", scanner)
    service = _service(tmp_path, "small")
    for _ in range(8):  # eight polls of the tile
        service.status()
        await service.settled()
    assert len(attempts) == 3  # three tries, then it stays quiet
    status = service.status()
    assert status["checking"] is False and status["check_failed"] is True
    assert status["present"] is False
    locked["on"] = False  # the download that follows, or a restart, judges afresh
    after = await service._settled_model()  # noqa: SLF001
    assert after.present
    assert service.status()["check_failed"] is False
