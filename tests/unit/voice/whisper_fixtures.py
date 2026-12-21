"""A fake pin manifest for the speech model: tiny files with real SHA-256 values, no download."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from nox.voice import models
from nox.voice.models import ModelFile

#: The files a pinned model consists of, as bytes the tests can write and tamper with.
FAKE_BYTES: dict[str, bytes] = {
    "config.json": b'{"fake": true}',
    "model.bin": b"fake weights " * 8,
    "tokenizer.json": b'{"fake": "tokenizer"}',
    "vocabulary.txt": b"fake\nwords\n",
}


def pin_fake_model(monkeypatch: pytest.MonkeyPatch, model: str = "small") -> dict[str, ModelFile]:
    """Make `model` a pinned model whose manifest is `FAKE_BYTES`."""
    files = {
        name: ModelFile(
            f"https://models.invalid/{model}/{name}", len(data), hashlib.sha256(data).hexdigest()
        )
        for name, data in FAKE_BYTES.items()
    }
    monkeypatch.setitem(models.WHISPER_FILES, model, files)
    monkeypatch.setitem(models.WHISPER_REVISIONS, model, "0" * 40)
    models._verified_stamps.clear()  # noqa: SLF001 - a clean memo for every test
    return files


def write_fake_model(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, data in FAKE_BYTES.items():
        (folder / name).write_bytes(data)
