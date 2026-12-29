"""A stand-in Recycle Bin: tests never put anything into the user's real one."""

from __future__ import annotations

import os
from pathlib import Path

import pytest


def fake_bin(monkeypatch: pytest.MonkeyPatch, folder: Path) -> Path:
    bin_folder = folder / "bin"
    bin_folder.mkdir()

    def recycle(path: Path) -> None:
        os.replace(path, bin_folder / f"{len(list(bin_folder.iterdir()))}-{path.name}")

    monkeypatch.setattr("nox.files.ops.to_recycle_bin", recycle)
    return bin_folder
