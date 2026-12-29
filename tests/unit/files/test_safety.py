"""What the file tools may never lose or reach: replaced files, whole roots, Nox's own folders,
keys and privacy zones."""

from __future__ import annotations

import errno
import os
from pathlib import Path
from typing import Any

import pytest

from nox.core.config.files import FilesConfig
from nox.files import ops
from nox.files.recycle import RecycleError
from nox.files.roots import OutsideRootsError, resolve_inside
from nox.files.tools import register_file_tools
from nox.security.model import Risk
from nox.tools.registry import ToolRegistry
from tests.unit.files.support import fake_bin


@pytest.fixture
def root(tmp_path: Path) -> Path:
    inside = tmp_path / "files"
    inside.mkdir()
    (inside / "alt.txt").write_bytes(b"alt")
    (inside / "neu.txt").write_bytes(b"neu")
    return inside


@pytest.fixture
def bin_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return fake_bin(monkeypatch, tmp_path)


def contents(folder: Path) -> list[bytes]:
    return sorted(path.read_bytes() for path in folder.iterdir())


def names(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.iterdir())


def refuse(_path: Path) -> None:
    raise RecycleError("no bin here")


async def test_a_replaced_move_target_lands_in_the_bin(root: Path, bin_folder: Path) -> None:
    answer = await ops.move(
        str(root / "neu.txt"), str(root / "alt.txt"), [str(root)], overwrite=True
    )

    assert answer["ok"]
    assert (root / "alt.txt").read_bytes() == b"neu"
    assert contents(bin_folder) == [b"alt"]


async def test_nothing_moves_when_the_target_cannot_be_kept(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("nox.files.ops.to_recycle_bin", refuse)

    answer = await ops.move(
        str(root / "neu.txt"), str(root / "alt.txt"), [str(root)], overwrite=True
    )

    assert answer["ok"] is False
    assert (root / "alt.txt").read_bytes() == b"alt"
    assert (root / "neu.txt").read_bytes() == b"neu"


async def test_moving_a_file_onto_itself_recycles_nothing(root: Path, bin_folder: Path) -> None:
    await ops.move(str(root / "alt.txt"), str(root / "alt.txt"), [str(root)], overwrite=True)

    assert (root / "alt.txt").read_bytes() == b"alt"
    assert contents(bin_folder) == []


async def test_a_folder_holding_the_source_is_never_replaced(root: Path, bin_folder: Path) -> None:
    (root / "x" / "x").mkdir(parents=True)

    answer = await ops.move(str(root / "x" / "x"), str(root), [str(root)], overwrite=True)

    assert answer["ok"] is False
    assert (root / "x" / "x").is_dir() and contents(bin_folder) == []


async def test_a_replaced_write_keeps_the_old_version(root: Path, bin_folder: Path) -> None:
    answer = await ops.write_text(
        str(root / "alt.txt"), "frisch", [str(root)], max_bytes=100, overwrite=True
    )

    assert answer["ok"]
    assert (root / "alt.txt").read_bytes() == b"frisch"
    assert contents(bin_folder) == [b"alt"]
    assert names(root) == ["alt.txt", "neu.txt"]


async def test_a_failing_write_leaves_the_original(
    root: Path, bin_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(_fd: int) -> None:
        raise OSError(errno.ENOSPC, "disk full")

    monkeypatch.setattr(os, "fsync", full)

    answer = await ops.write_text(
        str(root / "alt.txt"), "frisch", [str(root)], max_bytes=100, overwrite=True
    )

    assert answer["ok"] is False
    assert (root / "alt.txt").read_bytes() == b"alt"
    assert names(root) == ["alt.txt", "neu.txt"]
    assert contents(bin_folder) == []


async def test_no_replace_when_the_old_version_cannot_be_kept(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("nox.files.ops.to_recycle_bin", refuse)

    answer = await ops.write_text(
        str(root / "alt.txt"), "frisch", [str(root)], max_bytes=100, overwrite=True
    )

    assert answer["ok"] is False
    assert (root / "alt.txt").read_bytes() == b"alt"
    assert names(root) == ["alt.txt", "neu.txt"]


@pytest.mark.parametrize("nested", [False, True])
async def test_a_configured_folder_is_neither_deleted_nor_moved(
    tmp_path: Path, bin_folder: Path, nested: bool
) -> None:
    outer = tmp_path / "outer"
    inner = outer / "middle" / "inner"
    inner.mkdir(parents=True)
    roots = [str(outer), str(inner)]
    victim = str(outer / "middle") if nested else str(outer)

    deleted = await ops.delete(victim, roots)
    moved = await ops.move(victim, str(outer / "elsewhere"), roots)

    assert deleted["ok"] is False and moved["ok"] is False
    assert inner.is_dir() and contents(bin_folder) == []


@pytest.mark.parametrize(
    "name",
    [
        ".ssh/config",
        ".env",
        ".env.local",
        "secrets.json",
        "id_ed25519",
        "server.pem",
        "tresor.kdbx",
        ".env. ",
        "notiz.txt:versteckt",
    ],
)
def test_key_and_password_files_are_out_of_reach(root: Path, name: str) -> None:
    with pytest.raises(OutsideRootsError):
        resolve_inside(str(root / name), [str(root)])


def test_noxs_home_is_out_of_reach_inside_a_wide_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "profil" / "Nox"
    home.mkdir(parents=True)
    monkeypatch.setenv("NOX_HOME", str(home))

    with pytest.raises(OutsideRootsError, match="Nox's own"):
        resolve_inside(str(home / "config" / "user.yaml"), [str(tmp_path)])


async def test_a_folder_holding_noxs_home_is_not_moved(
    tmp_path: Path, bin_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "profil" / "Nox"
    home.mkdir(parents=True)
    monkeypatch.setenv("NOX_HOME", str(home))

    deleted = await ops.delete(str(tmp_path / "profil"), [str(tmp_path)])
    moved = await ops.move(str(tmp_path / "profil"), str(tmp_path / "weg"), [str(tmp_path)])

    assert deleted["ok"] is False and moved["ok"] is False and home.is_dir()


@pytest.mark.parametrize("name", ["gesundheit/blut.txt", "Steuer 2025.txt", "personal"])
def test_privacy_zone_paths_are_out_of_reach(root: Path, name: str) -> None:
    with pytest.raises(OutsideRootsError, match="privacy zone"):
        resolve_inside(str(root / name), [str(root)])


async def test_reading_takes_only_what_is_returned(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def whole(_self: Path) -> bytes:
        raise AssertionError("the whole file was loaded")

    monkeypatch.setattr(Path, "read_bytes", whole)

    answer = await ops.read_text(str(root / "alt.txt"), [str(root)], max_bytes=2)

    assert answer["ok"] and answer["text"] == "al" and answer["truncated"] is True


async def test_one_broken_entry_does_not_hide_the_folder(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = Path.stat

    def stat(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self.name == "alt.txt":
            raise OSError("broken link")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)

    answer = await ops.list_dir(str(root), [str(root)], limit=10)

    assert answer["ok"]
    kinds = {entry["name"]: entry["kind"] for entry in answer["entries"]}
    assert kinds == {"alt.txt": "unreadable", "neu.txt": "file"}


def cross_volume(monkeypatch: pytest.MonkeyPatch, source: Path) -> None:
    real = os.rename

    def rename(src: Any, dst: Any) -> None:
        if Path(src) == source:
            raise OSError(errno.EXDEV, "another volume")
        real(src, dst)

    monkeypatch.setattr(os, "rename", rename)


async def test_a_move_to_another_volume_copies_then_recycles(
    root: Path, bin_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cross_volume(monkeypatch, root / "neu.txt")

    answer = await ops.move(str(root / "neu.txt"), str(root / "drueben.txt"), [str(root)])

    assert answer["ok"]
    assert (root / "drueben.txt").read_bytes() == b"neu"
    assert not (root / "neu.txt").exists() and contents(bin_folder) == [b"neu"]


async def test_a_move_to_another_volume_that_cannot_recycle_changes_nothing(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cross_volume(monkeypatch, root / "neu.txt")
    monkeypatch.setattr("nox.files.ops.to_recycle_bin", refuse)

    answer = await ops.move(str(root / "neu.txt"), str(root / "drueben.txt"), [str(root)])

    assert answer["ok"] is False
    assert names(root) == ["alt.txt", "neu.txt"]


@pytest.mark.parametrize(
    "inner",
    ["tief/unten/id_ed25519", "tief/.ssh/config", "gesundheit/blut.txt", "tief/server.pem"],
)
async def test_a_folder_holding_something_off_limits_stays(
    root: Path, bin_folder: Path, inner: str
) -> None:
    hidden = root / "projekt" / inner
    hidden.parent.mkdir(parents=True)
    hidden.write_text("x", encoding="utf-8")
    other = root / "quelle" / "projekt"
    other.mkdir(parents=True)

    deleted = await ops.delete(str(root / "projekt"), [str(root)])
    moved = await ops.move(str(root / "projekt"), str(root / "weg"), [str(root)])
    replaced = await ops.move(str(other), str(root), [str(root)], overwrite=True)

    assert [deleted["ok"], moved["ok"], replaced["ok"]] == [False, False, False]
    assert hidden.exists() and contents(bin_folder) == []


async def test_a_folder_too_large_to_check_stays(
    root: Path, bin_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (root / "viel").mkdir()
    for number in range(5):
        (root / "viel" / f"{number}.txt").write_text("x", encoding="utf-8")
    monkeypatch.setattr("nox.files.roots.MAX_CONTENT_ENTRIES", 3)

    answer = await ops.delete(str(root / "viel"), [str(root)])

    assert answer["ok"] is False and (root / "viel").is_dir()


async def test_a_project_with_an_env_file_can_be_moved_but_asks(
    root: Path, bin_folder: Path
) -> None:
    (root / "projekt").mkdir()
    (root / "projekt" / ".env").write_text("A=1", encoding="utf-8")
    registry = ToolRegistry()
    register_file_tools(registry, lambda: FilesConfig(roots=[str(root)]))
    spec = registry.get("file.move")
    assert spec is not None and spec.scope is not None

    scope = spec.scope({"path": str(root / "projekt"), "to": str(root / "weg")})
    answer = await ops.move(str(root / "projekt"), str(root / "weg"), [str(root)])

    assert (scope.risk, scope.rememberable) == (Risk.HIGH, False)
    assert answer["ok"] and (root / "weg" / ".env").is_file()


def other_drive(monkeypatch: pytest.MonkeyPatch, source: Path) -> None:
    real = os.rename

    def rename(src: Any, dst: Any) -> None:
        if Path(src) == source:
            raise OSError(errno.EXDEV, "another volume")
        real(src, dst)

    monkeypatch.setattr(os, "rename", rename)


async def test_across_drives_the_destination_is_never_left_empty(
    root: Path, bin_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, target = root / "neu.txt", root / "alt.txt"
    real = ops.to_recycle_bin

    def no_bin_on_that_drive(path: Path) -> None:
        if path == source:
            raise RecycleError("no bin here")
        real(path)

    monkeypatch.setattr("nox.files.ops.to_recycle_bin", no_bin_on_that_drive)
    other_drive(monkeypatch, source)

    answer = await ops.move(str(source), str(target), [str(root)], overwrite=True)

    assert answer["ok"] is False and "Recycle Bin" in answer["error"]
    assert target.read_bytes() == b"neu" and source.read_bytes() == b"neu"
    assert contents(bin_folder) == [b"alt"]


async def test_a_source_that_cannot_be_moved_leaves_the_destination(
    root: Path, bin_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = root / "neu.txt"
    real = os.rename

    def locked(src: Any, dst: Any) -> None:
        if Path(src) == source:
            raise PermissionError(errno.EACCES, "in use")
        real(src, dst)

    monkeypatch.setattr(os, "rename", locked)

    answer = await ops.move(str(source), str(root / "alt.txt"), [str(root)], overwrite=True)

    assert answer["ok"] is False and contents(bin_folder) == []
    assert (root / "alt.txt").read_bytes() == b"alt"


@pytest.mark.parametrize("call", ["move", "write"])
async def test_a_failure_after_recycling_says_where_the_old_file_is(
    root: Path, bin_folder: Path, monkeypatch: pytest.MonkeyPatch, call: str
) -> None:
    target = root / "alt.txt"
    real = os.rename

    def stuck(src: Any, dst: Any) -> None:
        if Path(dst) == target:
            raise PermissionError(errno.EACCES, "in use")
        real(src, dst)

    monkeypatch.setattr(os, "rename", stuck)

    if call == "move":
        answer = await ops.move(str(root / "neu.txt"), str(target), [str(root)], overwrite=True)
        assert (root / "neu.txt").read_bytes() == b"neu"
    else:
        answer = await ops.write_text(
            str(target), "frisch", [str(root)], max_bytes=100, overwrite=True
        )

    assert answer["ok"] is False and "Recycle Bin" in answer["error"]
