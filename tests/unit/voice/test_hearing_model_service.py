"""`voice.hearing.*`: the speech-recognition model, offered by the dashboard like the voice."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nox.ipc.dispatch import RequestRegistry
from nox.voice import install as voice_install
from nox.voice.model_setup import (
    JsonProgress,
    download_whisper_with_json_progress,
    hearing_status,
)
from nox.voice.service import HearingModelService
from nox.worker.main import parse_args
from tests.unit.voice.whisper_fixtures import pin_fake_model, write_fake_model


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
