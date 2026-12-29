"""The speech model arrives only through `nox voice setup`: pinned, after a yes, never alone."""

from __future__ import annotations

import sys
import types
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

from nox.voice import models
from nox.voice.model_setup import TEXTS, hearing_status, run_whisper_setup
from nox.voice.models import (
    WHISPER_DOWNLOAD_FAILED,
    WHISPER_FILES,
    WHISPER_HASH_MISMATCH,
    WHISPER_INCOMPLETE,
    WHISPER_REVISIONS,
    WHISPER_SIZES_MB,
    WHISPER_UNPINNED,
    WhisperModelError,
    download_whisper,
    locate_verified_whisper,
    locate_whisper_model,
    whisper_folder,
    whisper_installed,
    whisper_state,
    whisper_unchanged,
    whisper_verified,
)
from nox.voice.stt.faster_whisper_engine import FasterWhisperStt, WhisperModelMissingError
from tests.unit.voice.whisper_fixtures import FAKE_BYTES, pin_fake_model, write_fake_model

# ---- the engine ---------------------------------------------------------------------------------


class FakeWhisperModel:
    calls: list[dict[str, Any]] = []
    fail: Exception | None = None

    def __init__(self, source: str, **kwargs: Any) -> None:
        if FakeWhisperModel.fail is not None:
            raise FakeWhisperModel.fail
        FakeWhisperModel.calls.append({"source": source, **kwargs})


@pytest.fixture
def fake_whisper(monkeypatch: pytest.MonkeyPatch) -> type[FakeWhisperModel]:
    FakeWhisperModel.calls = []
    FakeWhisperModel.fail = None
    module = types.ModuleType("faster_whisper")
    module.WhisperModel = FakeWhisperModel  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "faster_whisper", module)
    return FakeWhisperModel


def test_the_engine_never_asks_for_a_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_whisper: type[FakeWhisperModel]
) -> None:
    pin_fake_model(monkeypatch, "small")
    write_fake_model(whisper_folder(tmp_path, "small"))
    FasterWhisperStt(model_size="small", models_dir=str(tmp_path))._load_sync()
    assert [c["local_files_only"] for c in fake_whisper.calls] == [True]


def test_a_model_from_the_setup_is_preferred_and_also_loaded_from_disk_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_whisper: type[FakeWhisperModel]
) -> None:
    pin_fake_model(monkeypatch, "base")
    folder = whisper_folder(tmp_path, "base")
    write_fake_model(folder)
    FasterWhisperStt(model_size="base", models_dir=str(tmp_path))._load_sync()
    assert fake_whisper.calls[0]["source"] == str(folder)
    assert fake_whisper.calls[0]["local_files_only"] is True


def test_nothing_on_disk_is_missing_and_loads_nothing(
    tmp_path: Path, fake_whisper: type[FakeWhisperModel]
) -> None:
    with pytest.raises(WhisperModelMissingError):
        FasterWhisperStt(model_size="small", models_dir=str(tmp_path))._load_sync()
    assert fake_whisper.calls == []


def test_a_verified_cache_from_an_older_install_is_still_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_whisper: type[FakeWhisperModel]
) -> None:
    pin_fake_model(monkeypatch, "small")
    snapshot = tmp_path / "models--Systran--faster-whisper-small" / "snapshots" / "abc"
    write_fake_model(snapshot)
    FasterWhisperStt(model_size="small", models_dir=str(tmp_path))._load_sync()
    assert fake_whisper.calls[0]["source"] == str(snapshot)


@pytest.mark.parametrize(
    ("damage", "code"),
    [
        (
            lambda folder: (folder / "model.bin").write_bytes(b"swapped weights"),
            WHISPER_HASH_MISMATCH,
        ),
        (
            lambda folder: (folder / "tokenizer.json").write_bytes(
                FAKE_BYTES["tokenizer.json"][:-1] + b"!"
            ),
            WHISPER_HASH_MISMATCH,
        ),
        (lambda folder: (folder / "config.json").unlink(), WHISPER_INCOMPLETE),
    ],
    ids=["weights-swapped", "same-size-other-byte", "file-missing"],
)
def test_a_model_that_is_not_the_pinned_one_is_refused_and_never_loaded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_whisper: type[FakeWhisperModel],
    damage: Any,
    code: str,
) -> None:
    pin_fake_model(monkeypatch, "small")
    folder = whisper_folder(tmp_path, "small")
    write_fake_model(folder)
    damage(folder)
    with pytest.raises(WhisperModelError) as caught:
        FasterWhisperStt(model_size="small", models_dir=str(tmp_path))._load_sync()
    assert caught.value.code == code
    assert str(tmp_path) not in str(caught.value) and "small" not in str(caught.value)
    assert fake_whisper.calls == []  # nothing was handed to faster-whisper


def test_a_good_folder_wins_over_a_damaged_cache_and_a_damaged_folder_over_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin_fake_model(monkeypatch, "small")
    snapshot = tmp_path / "models--Systran--faster-whisper-small" / "snapshots" / "abc"
    write_fake_model(snapshot)
    (snapshot / "model.bin").write_bytes(b"damaged")
    with pytest.raises(WhisperModelError):
        locate_whisper_model(tmp_path, "small")
    folder = whisper_folder(tmp_path, "small")
    write_fake_model(folder)
    assert locate_whisper_model(tmp_path, "small") == folder
    assert whisper_verified(tmp_path, "small")


@pytest.mark.parametrize("model", ["medium", "large-v3-turbo", "my-own"])
def test_a_model_without_a_pin_is_not_loaded_even_when_its_files_are_there(
    tmp_path: Path, fake_whisper: type[FakeWhisperModel], model: str
) -> None:
    assert model not in WHISPER_FILES
    write_fake_model(whisper_folder(tmp_path, model))
    with pytest.raises(WhisperModelError) as caught:
        FasterWhisperStt(model_size=model, models_dir=str(tmp_path))._load_sync()
    assert caught.value.code == WHISPER_UNPINNED
    assert fake_whisper.calls == []
    assert not whisper_verified(tmp_path, model)


def test_a_verified_folder_is_not_hashed_again_until_a_file_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin_fake_model(monkeypatch, "small")
    folder = whisper_folder(tmp_path, "small")
    write_fake_model(folder)
    hashed: list[Path] = []
    real = models._sha256  # noqa: SLF001
    monkeypatch.setattr(models, "_sha256", lambda p: (hashed.append(p), real(p))[1])
    assert whisper_verified(tmp_path, "small")
    first = len(hashed)
    assert first == len(FAKE_BYTES)
    assert whisper_verified(tmp_path, "small")
    assert len(hashed) == first
    (folder / "model.bin").write_bytes(b"other weights!")
    assert not whisper_verified(tmp_path, "small")


def test_the_state_is_known_without_hashing_and_a_verdict_is_remembered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin_fake_model(monkeypatch, "small")
    assert whisper_state(tmp_path, "small") == "absent"
    write_fake_model(whisper_folder(tmp_path, "small"))
    hashed: list[Path] = []
    real = models._sha256  # noqa: SLF001
    monkeypatch.setattr(models, "_sha256", lambda p: (hashed.append(p), real(p))[1])
    assert whisper_state(tmp_path, "small") == "unchecked" and hashed == []
    assert whisper_verified(tmp_path, "small")
    assert whisper_state(tmp_path, "small") == "verified"


def test_a_damaged_folder_of_the_right_size_is_hashed_once_not_on_every_ask(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin_fake_model(monkeypatch, "small")
    folder = whisper_folder(tmp_path, "small")
    write_fake_model(folder)
    (folder / "tokenizer.json").write_bytes(FAKE_BYTES["tokenizer.json"][:-1] + b"!")
    hashed: list[Path] = []
    real = models._sha256  # noqa: SLF001
    monkeypatch.setattr(models, "_sha256", lambda p: (hashed.append(p), real(p))[1])
    assert not whisper_verified(tmp_path, "small")
    first = len(hashed)
    assert first > 0
    for _ in range(3):
        assert not whisper_verified(tmp_path, "small")
        assert whisper_state(tmp_path, "small") == "refused"
    assert len(hashed) == first


def test_the_engine_hashes_afresh_before_it_loads_whatever_was_remembered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_whisper: type[FakeWhisperModel]
) -> None:
    pin_fake_model(monkeypatch, "small")
    write_fake_model(whisper_folder(tmp_path, "small"))
    assert whisper_verified(tmp_path, "small")  # remembered: a status poll saw it
    hashed: list[Path] = []
    real = models._sha256  # noqa: SLF001
    monkeypatch.setattr(models, "_sha256", lambda p: (hashed.append(p), real(p))[1])
    FasterWhisperStt(model_size="small", models_dir=str(tmp_path))._load_sync()
    assert len(hashed) == len(FAKE_BYTES)


def test_a_file_replaced_while_the_model_loads_is_noticed_and_the_model_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_whisper: type[FakeWhisperModel]
) -> None:
    pin_fake_model(monkeypatch, "small")
    folder = whisper_folder(tmp_path, "small")
    write_fake_model(folder)

    class Swapping(FakeWhisperModel):
        def __init__(self, source: str, **kwargs: Any) -> None:
            super().__init__(source, **kwargs)
            (folder / "model.bin").write_bytes(b"replaced after the check")

    sys.modules["faster_whisper"].WhisperModel = Swapping  # type: ignore[attr-defined]
    stt = FasterWhisperStt(model_size="small", models_dir=str(tmp_path))
    with pytest.raises(WhisperModelError) as caught:
        stt._load_sync()
    assert caught.value.code == WHISPER_HASH_MISMATCH
    assert stt._model is None  # noqa: SLF001 - nothing of it is kept


def test_a_file_the_engine_would_read_but_the_pin_does_not_list_refuses_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_whisper: type[FakeWhisperModel]
) -> None:
    pin_fake_model(monkeypatch, "small")
    folder = whisper_folder(tmp_path, "small")
    write_fake_model(folder)
    (folder / "preprocessor_config.json").write_text('{"feature_size": 80}', encoding="utf-8")
    with pytest.raises(WhisperModelError) as caught:
        FasterWhisperStt(model_size="small", models_dir=str(tmp_path))._load_sync()
    assert caught.value.code == WHISPER_HASH_MISMATCH and fake_whisper.calls == []
    assert whisper_state(tmp_path, "small") == "refused"


def test_the_pinned_revisions_have_no_file_beyond_the_four_we_pin() -> None:
    for files in WHISPER_FILES.values():
        assert set(files) == {"config.json", "model.bin", "tokenizer.json", "vocabulary.txt"}
    assert "preprocessor_config.json" in models._UNPINNED_READS  # noqa: SLF001


def test_unchanged_means_the_same_sizes_and_times_as_when_it_was_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin_fake_model(monkeypatch, "small")
    folder = whisper_folder(tmp_path, "small")
    write_fake_model(folder)
    located = locate_verified_whisper(tmp_path, "small")
    assert located is not None and located[0] == folder
    assert whisper_unchanged(folder, "small", located[1])
    (folder / "config.json").write_bytes(b"{}")
    assert not whisper_unchanged(folder, "small", located[1])


def test_a_model_that_vanishes_while_loading_says_so_and_how_to_install_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_whisper: type[FakeWhisperModel]
) -> None:
    pin_fake_model(monkeypatch, "small")
    write_fake_model(whisper_folder(tmp_path, "small"))
    fake_whisper.fail = FileNotFoundError("Cannot find an appropriate cached snapshot folder")
    stt = FasterWhisperStt(model_size="small", models_dir=str(tmp_path))
    with pytest.raises(WhisperModelMissingError) as caught:
        stt._load_sync()
    message = str(caught.value)
    assert "'small'" in message and "nox voice setup" in message and "480 MB" in message
    assert isinstance(caught.value.__cause__, FileNotFoundError)
    assert isinstance(caught.value, FileNotFoundError)  # what the node's own check looks for


def test_any_other_load_failure_is_not_called_a_missing_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_whisper: type[FakeWhisperModel]
) -> None:
    pin_fake_model(monkeypatch, "small")
    write_fake_model(whisper_folder(tmp_path, "small"))
    fake_whisper.fail = RuntimeError("corrupt model.bin")
    with pytest.raises(RuntimeError, match="corrupt"):
        FasterWhisperStt(model_size="small", models_dir=str(tmp_path))._load_sync()


def test_a_model_that_cannot_be_read_is_not_called_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_whisper: type[FakeWhisperModel]
) -> None:
    pin_fake_model(monkeypatch, "small")
    write_fake_model(whisper_folder(tmp_path, "small"))
    fake_whisper.fail = PermissionError("access denied")
    with pytest.raises(PermissionError):
        FasterWhisperStt(model_size="small", models_dir=str(tmp_path))._load_sync()


async def test_a_missing_model_is_an_unavailable_engine_with_the_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_whisper: type[FakeWhisperModel]
) -> None:
    pin_fake_model(monkeypatch, "small")
    write_fake_model(whisper_folder(tmp_path, "small"))
    fake_whisper.fail = FileNotFoundError("nothing there")
    stt = FasterWhisperStt(model_size="small", models_dir=str(tmp_path))
    with pytest.raises(WhisperModelMissingError):
        await stt.load()
    status, reason = await stt.health()
    assert str(status) == "unavailable" and "nox voice setup" in reason
    assert str(tmp_path) not in reason and tmp_path.name not in reason  # no folder in the health


# ---- the pinned download ------------------------------------------------------------------------


def test_every_pin_is_a_full_commit_hash_with_a_size() -> None:
    assert set(WHISPER_REVISIONS) == set(WHISPER_SIZES_MB) == {"tiny", "base", "small"}
    for revision in WHISPER_REVISIONS.values():
        assert len(revision) == 40 and set(revision) <= set("0123456789abcdef")


def test_every_pinned_model_has_a_sha256_for_every_file_it_needs() -> None:
    assert set(WHISPER_FILES) == set(WHISPER_REVISIONS)
    for model, files in WHISPER_FILES.items():
        assert {"model.bin", "config.json", "tokenizer.json"} <= set(files)
        assert any(name.startswith("vocabulary.") for name in files)
        for name, source in files.items():
            assert len(source.sha256) == 64 and set(source.sha256) <= set("0123456789abcdef")
            assert source.size > 0
            assert source.url.endswith(
                f"/faster-whisper-{model}/resolve/{WHISPER_REVISIONS[model]}/{name}"
            )
        approx = WHISPER_SIZES_MB[model] * 1_000_000
        assert abs(files["model.bin"].size - approx) < approx * 0.05


def test_the_weights_of_the_three_sizes_are_three_different_files() -> None:
    digests = {files["model.bin"].sha256 for files in WHISPER_FILES.values()}
    assert len(digests) == 3


class FakeResponse:
    def __init__(self, body: bytes) -> None:
        self.body = body
        self.headers: dict[str, str] = {}

    def raise_for_status(self) -> None:
        return None

    def iter_bytes(self, size: int) -> Iterator[bytes]:
        yield self.body


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """What `httpx.Client.stream` serves for each file name; a name not in `bodies` is 404."""
    state: dict[str, Any] = {"bodies": dict(FAKE_BYTES), "urls": []}

    @contextmanager
    def fake_stream(method: str, url: str, **kwargs: Any) -> Iterator[FakeResponse]:
        state["urls"].append(url)
        body = state["bodies"].get(url.rsplit("/", 1)[1])
        if body is None:
            raise httpx.ConnectError("no route to models.invalid")
        yield FakeResponse(body)

    monkeypatch.setattr(httpx.Client, "stream", lambda _, *a, **kw: fake_stream(*a, **kw))
    return state


def test_the_download_fetches_the_pinned_files_and_verifies_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, served: dict[str, Any]
) -> None:
    files = pin_fake_model(monkeypatch, "small")
    download_whisper("small", tmp_path)
    folder = whisper_folder(tmp_path, "small")
    assert sorted(served["urls"]) == sorted(source.url for source in files.values())
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == FAKE_BYTES
    assert whisper_verified(tmp_path, "small")


def test_a_download_with_one_wrong_byte_is_discarded_and_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, served: dict[str, Any]
) -> None:
    pin_fake_model(monkeypatch, "small")
    served["bodies"]["model.bin"] = b"X" + FAKE_BYTES["model.bin"][1:]
    with pytest.raises(WhisperModelError) as caught:
        download_whisper("small", tmp_path)
    assert caught.value.code == WHISPER_HASH_MISMATCH
    assert str(tmp_path) not in str(caught.value)
    folder = whisper_folder(tmp_path, "small")
    assert not (folder / "model.bin").exists() and not list(folder.rglob("*.part"))
    assert not whisper_verified(tmp_path, "small")


def test_a_failed_transfer_keeps_nothing_and_says_so_with_a_fixed_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, served: dict[str, Any]
) -> None:
    pin_fake_model(monkeypatch, "small")
    del served["bodies"]["tokenizer.json"]
    with pytest.raises(WhisperModelError) as caught:
        download_whisper("small", tmp_path)
    assert caught.value.code == WHISPER_DOWNLOAD_FAILED
    assert "models.invalid" not in str(caught.value) and str(tmp_path) not in str(caught.value)
    assert not whisper_verified(tmp_path, "small")  # the half set is never loadable


def test_an_old_different_file_does_not_stay_behind_when_the_new_download_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, served: dict[str, Any]
) -> None:
    pin_fake_model(monkeypatch, "small")
    folder = whisper_folder(tmp_path, "small")
    write_fake_model(folder)
    (folder / "model.bin").write_bytes(b"old and different")
    (folder / "preprocessor_config.json").write_text("{}", encoding="utf-8")
    del served["bodies"]["model.bin"]  # the fetch of the replacement fails
    with pytest.raises(WhisperModelError) as caught:
        download_whisper("small", tmp_path)
    assert caught.value.code == WHISPER_DOWNLOAD_FAILED
    assert not (folder / "model.bin").exists()  # not left lying around, never loaded either
    assert not (folder / "preprocessor_config.json").exists()
    assert (folder / "config.json").read_bytes() == FAKE_BYTES["config.json"]  # what matches stays


def test_a_file_that_cannot_be_removed_does_not_cost_the_fixed_refusal_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, served: dict[str, Any], caplog: Any
) -> None:
    pin_fake_model(monkeypatch, "small")
    folder = whisper_folder(tmp_path, "small")
    write_fake_model(folder)
    (folder / "preprocessor_config.json").mkdir()  # a folder where the extra file would be
    (folder / "model.bin").write_bytes(b"old and different")
    del served["bodies"]["model.bin"]
    real_unlink = Path.unlink

    def locked(self: Path, missing_ok: bool = False) -> None:
        if self.name == "model.bin":
            raise PermissionError(13, "Access is denied", str(self))
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", locked)
    with pytest.raises(WhisperModelError) as caught:
        download_whisper("small", tmp_path)
    assert caught.value.code == WHISPER_DOWNLOAD_FAILED  # not an OSError, not a path in a text
    assert str(tmp_path) not in str(caught.value)
    assert not whisper_verified(tmp_path, "small")  # and what stayed is never loaded


def test_a_read_that_failed_is_not_remembered_as_a_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin_fake_model(monkeypatch, "small")
    write_fake_model(whisper_folder(tmp_path, "small"))
    real = models._sha256  # noqa: SLF001
    busy = {"on": True}

    def scanner(path: Path) -> str:
        if busy["on"]:
            raise PermissionError(13, "The process cannot access the file", str(path))
        return real(path)

    monkeypatch.setattr(models, "_sha256", scanner)
    assert not whisper_verified(tmp_path, "small")
    assert whisper_state(tmp_path, "small") == "unchecked"  # no verdict was kept
    busy["on"] = False  # the scanner let go: same sizes, same mtimes
    assert whisper_verified(tmp_path, "small")


def test_a_damaged_file_is_replaced_by_the_pinned_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, served: dict[str, Any]
) -> None:
    pin_fake_model(monkeypatch, "small")
    folder = whisper_folder(tmp_path, "small")
    write_fake_model(folder)
    (folder / "model.bin").write_bytes(b"swapped weights")
    download_whisper("small", tmp_path)
    assert served["urls"] == [WHISPER_FILES["small"]["model.bin"].url]  # only the bad one
    assert (folder / "model.bin").read_bytes() == FAKE_BYTES["model.bin"]


def test_a_model_without_a_pin_is_refused_before_anything_is_created(
    tmp_path: Path, served: dict[str, Any]
) -> None:
    with pytest.raises(WhisperModelError) as caught:
        download_whisper("large-v3-turbo", tmp_path)
    assert caught.value.code == WHISPER_UNPINNED
    assert list(tmp_path.iterdir()) == [] and served["urls"] == []


def test_installed_means_the_weights_are_there_in_either_layout(tmp_path: Path) -> None:
    assert not whisper_installed(tmp_path, "small")
    whisper_folder(tmp_path, "small").mkdir()
    assert not whisper_installed(tmp_path, "small")  # a folder without weights is nothing
    (whisper_folder(tmp_path, "small") / "model.bin").write_bytes(b"x")
    assert whisper_installed(tmp_path, "small")
    assert not whisper_installed(tmp_path, "base")
    cache = tmp_path / "models--Systran--faster-whisper-base" / "snapshots" / "abc"
    cache.mkdir(parents=True)
    assert not whisper_installed(tmp_path, "base")
    (cache / "model.bin").write_bytes(b"x")
    assert whisper_installed(tmp_path, "base")


def test_the_node_uses_the_same_pins() -> None:
    from nox.node.device.voice import setup

    assert setup.WHISPER_REVISIONS is models.WHISPER_REVISIONS


# ---- `nox voice setup` --------------------------------------------------------------------------


class Recorder:
    def __init__(self, *, fail: Exception | None = None) -> None:
        self.downloads: list[tuple[str, Path]] = []
        self.fail = fail
        self.lines: list[str] = []
        self.questions: list[str] = []

    def download(self, model: str, directory: Path) -> None:
        if self.fail:
            raise self.fail
        self.downloads.append((model, directory))

    def echo(self, line: str) -> None:
        self.lines.append(line)

    def run(self, tmp_path: Path, *, answer: bool | None = True, **kw: Any) -> int:
        def confirm(question: str) -> bool:
            self.questions.append(question)
            return bool(answer)

        return run_whisper_setup(
            **{
                "model": "small",
                "directory": tmp_path,
                "privacy_mode": "balanced",
                "language": "en",
                "echo": self.echo,
                "confirm": None if answer is None else confirm,
                "download": self.download,
                **kw,
            }
        )


def test_the_model_is_downloaded_after_a_yes(tmp_path: Path) -> None:
    rec = Recorder()
    assert rec.run(tmp_path) == 0
    assert rec.downloads == [("small", tmp_path)]
    assert rec.questions == ["Download Whisper now (about 480 MB)?"]
    assert any(WHISPER_REVISIONS["small"][:10] in line for line in rec.lines)
    assert rec.lines[-1] == "Whisper is in place."


def test_a_no_downloads_nothing_and_is_not_an_error(tmp_path: Path) -> None:
    rec = Recorder()
    assert rec.run(tmp_path, answer=False) == 0
    assert rec.downloads == [] and "nox voice setup" in rec.lines[-1]


def test_the_flag_that_skips_the_question_downloads(tmp_path: Path) -> None:
    rec = Recorder()
    assert rec.run(tmp_path, answer=None) == 0
    assert rec.downloads == [("small", tmp_path)] and rec.questions == []


@pytest.mark.parametrize("mode", ["offline", "private"])
def test_the_private_modes_download_nothing_and_do_not_even_ask(tmp_path: Path, mode: str) -> None:
    rec = Recorder()
    assert rec.run(tmp_path, privacy_mode=mode) == 1
    assert rec.downloads == [] and rec.questions == []
    assert mode in rec.lines[-1]


@pytest.mark.parametrize("mode", ["full", "balanced", "minimal"])
def test_the_other_modes_may_download(tmp_path: Path, mode: str) -> None:
    rec = Recorder()
    assert rec.run(tmp_path, privacy_mode=mode) == 0
    assert len(rec.downloads) == 1


def test_a_model_that_is_already_there_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin_fake_model(monkeypatch, "small")
    write_fake_model(whisper_folder(tmp_path, "small"))
    rec = Recorder()
    assert rec.run(tmp_path) == 0
    assert rec.downloads == [] and rec.questions == []
    assert "already there" in rec.lines[-1]


def test_files_that_are_not_the_pinned_ones_are_not_called_present_and_are_fetched_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin_fake_model(monkeypatch, "small")
    folder = whisper_folder(tmp_path, "small")
    write_fake_model(folder)
    (folder / "model.bin").write_bytes(b"swapped weights")
    assert hearing_status("small", tmp_path.parent / "root").present is False
    rec = Recorder()
    assert rec.run(tmp_path) == 0
    assert rec.downloads == [("small", tmp_path)]
    assert any("SHA-256" in line for line in rec.lines)


def test_the_dashboard_status_counts_only_a_verified_model_as_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin_fake_model(monkeypatch, "small")
    folder = whisper_folder(tmp_path / "faster-whisper", "small")
    write_fake_model(folder)
    assert hearing_status("small", tmp_path).present
    (folder / "config.json").write_bytes(b"{}")
    assert not hearing_status("small", tmp_path).present


@pytest.mark.parametrize("language", ["en", "de"])
def test_a_model_without_a_pin_is_not_fetched_and_not_loaded_from_files_placed_by_hand(
    tmp_path: Path, language: str
) -> None:
    write_fake_model(whisper_folder(tmp_path, "large-v3-turbo"))
    rec = Recorder()
    assert rec.run(tmp_path, model="large-v3-turbo", language=language) == 0
    assert rec.downloads == [] and rec.questions == []
    assert "SHA-256" in rec.lines[-1] and "tiny" in rec.lines[-1]


def test_a_failed_download_is_reported_not_raised(tmp_path: Path) -> None:
    rec = Recorder(fail=OSError("connection reset"))
    assert rec.run(tmp_path) == 1
    assert "OSError: connection reset" in rec.lines[-1]


def test_the_german_texts_exist_for_every_english_one() -> None:
    assert set(TEXTS["de"]) == set(TEXTS["en"])
    assert TEXTS["de"]["whisper_ask"].startswith("Whisper jetzt")
