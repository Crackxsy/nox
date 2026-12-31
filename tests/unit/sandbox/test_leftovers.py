"""A work folder that could not be removed is noted, reported and tried again."""

from __future__ import annotations

import os
import shutil
import stat
import sys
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


def _link(target: Path, link: Path) -> None:
    """A junction on Windows (no special rights needed), a symlink elsewhere."""
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def _read_only(path: Path) -> bool:
    return not path.stat().st_mode & stat.S_IWRITE


def test_read_only_files_are_removed(temp: Path) -> None:
    work = _work(temp)
    (work / "deeper").mkdir()
    locked = work / "deeper" / "locked.txt"
    locked.write_text("x", encoding="utf-8")
    locked.chmod(stat.S_IREAD)
    (work / "deeper").chmod(stat.S_IREAD | stat.S_IEXEC)

    leftovers.remove_work_folder(work)

    assert not work.exists() and leftovers.pending() == []


def test_what_a_link_leads_to_is_neither_removed_nor_changed(temp: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    kept = outside / "kept.txt"
    kept.write_text("x", encoding="utf-8")
    kept.chmod(stat.S_IREAD)
    work = _work(temp)
    _link(outside, work / "out")

    leftovers.remove_work_folder(work)

    assert kept.exists() and _read_only(kept)
    assert not work.exists()


def test_a_second_name_of_an_outside_file_keeps_its_rights(temp: Path, tmp_path: Path) -> None:
    kept = tmp_path / "kept.txt"
    kept.write_text("x", encoding="utf-8")
    work = _work(temp)
    os.link(kept, work / "second-name.txt")
    kept.chmod(stat.S_IREAD)

    leftovers.remove_work_folder(work)

    assert kept.exists() and _read_only(kept)
    kept.chmod(stat.S_IREAD | stat.S_IWRITE)  # for the clean-up of this test
