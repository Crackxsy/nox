"""A work folder that could not be removed is noted, reported and tried again."""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from nox.sandbox import leftovers


@pytest.fixture
def temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    folder = tmp_path / "temp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    yield folder.resolve()


def _work(temp: Path, name: str = "nox-sbx-abc") -> Path:
    work = temp / name
    work.mkdir()
    (work / "held.txt").write_text("x", encoding="utf-8")
    return work


def test_a_folder_that_stays_is_noted_and_cleared_later(
    temp: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = _work(temp)
    with monkeypatch.context() as locked:
        locked.setattr(shutil, "rmtree", lambda *_a, **_k: None)  # a file is held open
        leftovers.remove_work_folder(work)
    assert leftovers.pending() == [str(work)]

    leftovers.sweep()

    assert not work.exists() and leftovers.pending() == []


def test_a_removed_folder_is_not_noted(temp: Path) -> None:
    work = _work(temp)

    leftovers.remove_work_folder(work)

    assert not work.exists() and leftovers.pending() == []


def test_the_sweep_touches_only_work_folders_in_the_temp_folder(temp: Path, tmp_path: Path) -> None:
    outside = tmp_path / "nox-sbx-elsewhere"
    outside.mkdir()
    foreign = _work(temp, "holiday-pictures")
    leftovers.note([str(outside), str(foreign), str(temp / "nox-sbx-x" / ".." / "..")])

    leftovers.sweep()

    assert outside.exists() and foreign.exists() and temp.exists()
    assert leftovers.pending() == []
