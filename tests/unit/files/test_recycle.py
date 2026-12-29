"""The Recycle Bin or nothing: where Windows would delete for good, Nox does not delete.

No test here reaches the real shell, the real registry or a file outside `tmp_path`.
"""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nox.files import ops, recycle

FIXED, REMOVABLE, REMOTE = 3, 2, 4
MB = 1024 * 1024
GUID = "{00000000-0000-0000-0000-000000000001}"
VOLUME_KEY = rf"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume\{GUID}"
POLICY_KEY = r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"


class FakeMachine:
    """One drive and the registry settings of its Recycle Bin."""

    def __init__(self) -> None:
        self.drive = FIXED
        self.guid = GUID
        self.total = 1000 * MB
        self.values: dict[tuple[str, str, str], int] = {}
        self.unreadable = False

    def read(self, hive: str, key: str, name: str) -> int | None:
        if self.unreadable:
            raise PermissionError("denied")
        return self.values.get((hive, key, name))


@pytest.fixture
def machine(monkeypatch: pytest.MonkeyPatch) -> FakeMachine:
    fake = FakeMachine()
    monkeypatch.setattr(recycle, "_volume", lambda _p: ("X:\\", fake.guid), raising=False)
    monkeypatch.setattr(recycle, "_drive_type", lambda _root: fake.drive, raising=False)
    monkeypatch.setattr(recycle, "_drive_size", lambda _root: fake.total, raising=False)
    monkeypatch.setattr(recycle, "_registry_number", fake.read, raising=False)
    # tmp_path on a CI runner can be long; the length limit has its own test.
    monkeypatch.setattr(recycle, "MAX_SHELL_PATH", 4096, raising=False)
    return fake


@pytest.fixture
def shell(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Replaces the shell call by one that removes nothing but records the flags it was given."""
    calls: list[int] = []

    def operation(reference: Any) -> int:
        given = reference._obj
        calls.append(int(given.fFlags))
        source = ctypes.wstring_at(given.pFrom)
        os.remove(source)  # what Windows does where there is no bin: gone for good
        return 0

    fake = SimpleNamespace(
        create_unicode_buffer=ctypes.create_unicode_buffer,
        cast=ctypes.cast,
        c_void_p=ctypes.c_void_p,
        byref=ctypes.byref,
        windll=SimpleNamespace(shell32=SimpleNamespace(SHFileOperationW=operation)),
    )
    monkeypatch.setattr(recycle, "ctypes", fake)
    return calls


@pytest.fixture
def note(tmp_path: Path) -> Path:
    path = tmp_path / "notiz.txt"
    path.write_text("x", encoding="utf-8")
    return path


windows_only = pytest.mark.skipif(sys.platform != "win32", reason="the shell's structures")


@windows_only
@pytest.mark.parametrize("drive", [REMOVABLE, REMOTE])
async def test_on_a_drive_without_a_bin_the_file_stays_and_the_answer_says_why(
    machine: FakeMachine, shell: list[int], note: Path, drive: int
) -> None:
    machine.drive = drive

    answer = await ops.delete(str(note), [str(note.parent)])

    assert note.exists()  # noqa: ASYNC240
    assert shell == []
    assert answer["ok"] is False
    assert "no Recycle Bin" in answer["error"] and "still there" in answer["error"]
    assert "recoverable" not in answer


@windows_only
def test_with_a_bin_the_shell_is_asked_to_warn_before_destroying(
    machine: FakeMachine, shell: list[int], note: Path
) -> None:
    recycle.to_recycle_bin(note)

    assert shell == [recycle.FLAGS]
    assert recycle.FLAGS & 0x4000  # FOF_WANTNUKEWARNING
    assert recycle.FLAGS & 0x0040  # FOF_ALLOWUNDO


def test_a_fixed_drive_with_a_bin_takes_the_file(machine: FakeMachine, note: Path) -> None:
    assert recycle.bin_refusal(str(note)) is None


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda m: setattr(m, "guid", ""), "cannot be checked"),
        (lambda m: setattr(m, "unreadable", True), "cannot be read"),
        (
            lambda m: m.values.update({("HKCU", POLICY_KEY, "NoRecycleFiles"): 1}),
            "switched off by policy",
        ),
        (
            lambda m: m.values.update({("HKLM", POLICY_KEY, "NoRecycleFiles"): 1}),
            "switched off by policy",
        ),
        (
            lambda m: m.values.update({("HKCU", VOLUME_KEY, "NukeOnDelete"): 1}),
            "deletes files immediately",
        ),
        (lambda m: m.values.update({("HKCU", VOLUME_KEY, "MaxCapacity"): 0}), "too large"),
        (lambda m: m.values.update({("HKCU", POLICY_KEY, "RecycleBinSize"): 0}), "too large"),
        # No setting stored: only what Windows' smallest default surely holds (5 % of the drive).
        (lambda m: setattr(m, "total", 10), "too large"),
    ],
)
def test_whatever_is_unsure_is_refused(
    machine: FakeMachine, note: Path, change: Any, reason: str
) -> None:
    note.write_bytes(b"ab")
    change(machine)

    refusal = recycle.bin_refusal(str(note))

    assert refusal is not None and reason in refusal


def test_a_folder_counts_with_everything_in_it(machine: FakeMachine, tmp_path: Path) -> None:
    folder = tmp_path / "ordner"
    (folder / "tief").mkdir(parents=True)
    (folder / "eins.bin").write_bytes(b"\0" * MB)
    (folder / "tief" / "zwei.bin").write_bytes(b"\0" * MB)
    machine.values[("HKCU", VOLUME_KEY, "MaxCapacity")] = 1

    assert "too large" in str(recycle.bin_refusal(str(folder)))
    machine.values[("HKCU", VOLUME_KEY, "MaxCapacity")] = 3
    assert recycle.bin_refusal(str(folder)) is None


def test_a_path_too_long_for_the_shell_is_refused(
    machine: FakeMachine, note: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(recycle, "MAX_SHELL_PATH", len(str(note.parent)) + 3)

    assert "too long" in str(recycle.bin_refusal(str(note)))
    assert "too long" in str(recycle.bin_refusal(str(note.parent)))


def test_the_length_limit_counts_utf16_units(
    machine: FakeMachine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    emoji = tmp_path / ("\U0001f600" * 4)  # four code points, eight units of `MAX_PATH`
    emoji.write_text("x", encoding="utf-8")
    monkeypatch.setattr(recycle, "MAX_SHELL_PATH", len(str(emoji)) + 2)

    assert "too long" in str(recycle.bin_refusal(str(emoji)))


@windows_only
@pytest.mark.parametrize(
    "target",
    [
        "X:\\",
        "x:/",
        "X:\\ordner\\..",
        "\\\\?\\X:\\",
        "X:\\$Recycle.Bin",
        "x:/$RECYCLE.BIN/",
        "X:\\$Recycle.Bin. \\S-1-5-21-0\\$RAB12CD.txt",
        "X:\\$Recycle.Bin::$INDEX_ALLOCATION",
        "X:\\$RECYC~1\\S-1-5-21-0",
    ],
)
def test_a_drive_root_and_the_bin_itself_are_refused(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    real = os.path.realpath

    def long_names(path: Any, *args: Any, **kwargs: Any) -> str:
        return real(path, *args, **kwargs).replace("$RECYC~1", "$Recycle.Bin")  # an 8.3 name

    monkeypatch.setattr(recycle.os.path, "realpath", long_names)
    # Nothing on a real drive is looked at: the refusal has to come before the walk.
    monkeypatch.setattr(recycle, "_content_refusal", lambda _path, _limit: None)

    assert "drive or the Recycle Bin itself" in str(recycle.bin_refusal(target))


def test_a_folder_that_cannot_be_looked_through_is_refused(
    machine: FakeMachine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def denied(_path: str) -> Any:
        raise PermissionError("denied")

    monkeypatch.setattr(recycle.os, "scandir", denied)

    assert "cannot be checked" in str(recycle.bin_refusal(str(tmp_path)))


def _fake_reparse_point(monkeypatch: pytest.MonkeyPatch, folder: Path, tag: int) -> None:
    """`lstat` reports `folder` as a reparse point with this tag; nothing is created for it."""
    real = os.lstat

    def lstat(path: Any, *args: Any, **kwargs: Any) -> Any:
        info = real(path, *args, **kwargs)
        if str(path) != str(folder):
            return info
        return SimpleNamespace(
            st_mode=info.st_mode,
            st_size=info.st_size,
            st_file_attributes=0x400,  # FILE_ATTRIBUTE_REPARSE_POINT
            st_reparse_tag=tag,
        )

    monkeypatch.setattr(recycle.os, "lstat", lstat)


@pytest.fixture
def big_folder(machine: FakeMachine, tmp_path: Path) -> Path:
    folder = tmp_path / "wolke"
    folder.mkdir()
    (folder / "gross.bin").write_bytes(b"\0" * (2 * MB))
    machine.values[("HKCU", VOLUME_KEY, "MaxCapacity")] = 1
    return folder


@pytest.mark.parametrize("tag", [0x9000001A, 0x80000013])  # a cloud folder, deduplication
def test_a_reparse_point_that_is_no_link_is_looked_through(
    big_folder: Path, monkeypatch: pytest.MonkeyPatch, tag: int
) -> None:
    _fake_reparse_point(monkeypatch, big_folder, tag)

    assert "too large" in str(recycle.bin_refusal(str(big_folder)))


def test_a_reparse_point_without_a_known_tag_is_refused(
    big_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_reparse_point(monkeypatch, big_folder, 0)

    assert "cannot be checked" in str(recycle.bin_refusal(str(big_folder)))


@pytest.mark.parametrize("tag", [0xA0000003, 0xA000000C])  # a junction, a symbolic link
def test_a_link_is_recycled_as_itself(
    big_folder: Path, monkeypatch: pytest.MonkeyPatch, tag: int
) -> None:
    _fake_reparse_point(monkeypatch, big_folder, tag)

    assert recycle.bin_refusal(str(big_folder)) is None
