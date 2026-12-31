"""The notes and settings that are backed up next to the database."""

from __future__ import annotations

import os
import sys
import zipfile
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from nox.core.config import BackupConfig
from nox.core.events import HealthStatus
from nox.data import backup_cli
from nox.data.backup import BackupError, list_archives, list_backups, purge_backups
from nox.data.backup_files import FileSources, archive_of, extract_files, read_summary
from nox.data.backup_service import BackupManager
from nox.data.db import Database

NOTE = "Fictional note about a paper lantern."


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2030, 3, 1, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def manager(tmp_path: Path, clock: Clock | None = None, **policy: object) -> BackupManager:
    write(tmp_path / "home" / "user.yaml", "assistant: {}\n")
    write(tmp_path / "home" / "profiles" / "quiet.yaml", "id: quiet\n")
    write(tmp_path / "home" / "vault" / "ideas" / "lantern.md", NOTE)
    target = BackupManager(
        tmp_path / "database" / "nox.db",
        tmp_path / "backups",
        BackupConfig.model_validate(policy),
        clock=clock or Clock(),
        files=FileSources(
            vault_dir=tmp_path / "home" / "vault",
            user_config=tmp_path / "home" / "user.yaml",
            exclude=(tmp_path / "backups", tmp_path / "database"),
        ),
    )
    db = Database(target.db_path)
    db.migrate()
    db.close()
    return target


def members(archive: Path) -> set[str]:
    with zipfile.ZipFile(archive) as zf:
        return set(zf.namelist()) - {"manifest.json"}


def test_a_backup_holds_the_vault_the_settings_and_the_profiles(tmp_path: Path) -> None:
    info = manager(tmp_path).create("manual")
    assert members(archive_of(info.path)) == {
        "settings/user.yaml",
        "settings/profiles/quiet.yaml",
        "vault/ideas/lantern.md",
    }
    summary = read_summary(archive_of(info.path))
    assert summary is not None
    assert (summary.files, summary.skipped) == (3, 0)
    assert [entry.path for entry in list_backups(tmp_path / "backups")] == [info.path]


def test_hidden_folders_and_the_backup_folder_stay_out(tmp_path: Path) -> None:
    target = manager(tmp_path)
    assert target.files is not None
    write(target.files.vault_dir / ".trash" / "gone.md", "deleted")
    write(target.files.vault_dir / ".obsidian" / "plugin.json", "{}")
    inside = target.files.vault_dir / "own-backups"
    write(inside / "old.bin", "x")
    wider = FileSources(target.files.vault_dir, target.files.user_config, exclude=(inside,))
    target.files = wider
    info = target.create("manual")
    assert not any(
        part in name
        for name in members(archive_of(info.path))
        for part in (".trash", ".obsidian", "own-backups")
    )


@pytest.mark.skipif(sys.platform != "win32", reason="a junction is a Windows thing")
def test_a_linked_folder_is_not_followed_and_is_reported(tmp_path: Path) -> None:
    import _winapi  # noqa: PLC0415

    target = manager(tmp_path)
    assert target.files is not None
    write(tmp_path / "elsewhere" / "foreign.md", "not part of the vault")
    _winapi.CreateJunction(str(tmp_path / "elsewhere"), str(target.files.vault_dir / "link"))
    info = target.create("manual")
    assert not any("foreign" in name for name in members(archive_of(info.path)))
    summary = read_summary(archive_of(info.path))
    assert summary is not None
    assert summary.skipped == 1


def test_what_does_not_fit_is_left_out_and_health_says_so(tmp_path: Path) -> None:
    target = manager(tmp_path, files_max_mb=1)
    assert target.files is not None
    (target.files.vault_dir / "big.bin").write_bytes(b"0" * (2 * 1024 * 1024))
    info = target.create("manual")
    assert "vault/ideas/lantern.md" in members(archive_of(info.path))
    assert "vault/big.bin" not in members(archive_of(info.path))
    assert target.status() == (HealthStatus.LIMITED, "backup_files_incomplete")


def test_a_failing_file_copy_keeps_the_database_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = manager(tmp_path)

    def full(*_args: object, **_kwargs: object) -> None:
        raise BackupError("no room", "no_space")

    monkeypatch.setattr("nox.data.backup_service.archive_files", full)
    info = target.create("pre-migration")
    assert info.path.is_file()
    assert not archive_of(info.path).exists()
    assert target.status() == (HealthStatus.LIMITED, "backup_files_incomplete")


def test_switched_off_means_the_database_only(tmp_path: Path) -> None:
    target = manager(tmp_path, include_files=False)
    info = target.create("manual")
    assert not archive_of(info.path).exists()
    assert target.status() == (HealthStatus.AVAILABLE, "ok")


def test_a_file_copy_leaves_with_its_database_backup(tmp_path: Path) -> None:
    clock = Clock()
    target = manager(tmp_path, clock, max_age_days=5)
    old = target.create("manual")
    clock.now += timedelta(days=6)
    new = target.create("manual")
    assert not old.path.exists()
    assert not archive_of(old.path).exists()
    assert archive_of(new.path).is_file()


def test_the_last_file_copy_is_not_pushed_out_by_number(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    target = manager(tmp_path, clock, keep_count=2)
    good = target.create("manual")

    def fail(*_args: object, **_kwargs: object) -> None:
        raise BackupError("no")

    monkeypatch.setattr("nox.data.backup_service.archive_files", fail)
    for _ in range(3):
        clock.now += timedelta(hours=1)
        target.create("manual")
    assert archive_of(good.path).is_file()


def test_purge_deletes_the_file_copies_and_their_leftovers(tmp_path: Path) -> None:
    target = manager(tmp_path)
    info = target.create("manual")
    leftover = archive_of(info.path)
    leftover = leftover.with_name(leftover.name + ".partial")
    leftover.write_bytes(b"half")
    purge_backups(target.backups_dir)
    assert list(target.backups_dir.iterdir()) == []


def test_unpacking_writes_into_a_new_folder_only(tmp_path: Path) -> None:
    target = manager(tmp_path)
    info = target.create("manual")
    out = tmp_path / "out"
    assert extract_files(archive_of(info.path), out) == 3
    assert (out / "vault" / "ideas" / "lantern.md").read_text(encoding="utf-8") == NOTE
    with pytest.raises(BackupError):
        extract_files(archive_of(info.path), out)


@pytest.mark.parametrize("name", ["../escape.md", "/abs.md", "vault/../../escape.md", "c:x.md"])
def test_unpacking_refuses_a_name_that_leaves_the_folder(tmp_path: Path, name: str) -> None:
    archive = tmp_path / "bad.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(name, "x")
    with pytest.raises(BackupError):
        extract_files(archive, tmp_path / "inner" / "out")
    assert not (tmp_path / "inner" / "escape.md").exists()
    assert not (tmp_path / "escape.md").exists()


def test_the_command_unpacks_the_newest_file_copy(tmp_path: Path) -> None:
    target = manager(tmp_path)
    lines: list[str] = []
    assert backup_cli.create_now(target, lines.append) == 0
    out = tmp_path / "out"
    assert backup_cli.unpack_files(target, "latest", out, say=lines.append) == 0
    assert (out / "settings" / "user.yaml").is_file()
    assert any("3 files" in line for line in lines)


def test_the_command_says_when_there_is_no_file_copy(tmp_path: Path) -> None:
    target = manager(tmp_path, include_files=False)
    target.create("manual")
    lines: list[str] = []
    assert backup_cli.unpack_files(target, "latest", tmp_path / "out", say=lines.append) == 1
    assert not (tmp_path / "out").exists()


def test_an_installation_leaves_its_own_folders_out(tmp_path: Path) -> None:
    from nox.core.config import load_config  # noqa: PLC0415
    from nox.paths import defaults_path  # noqa: PLC0415

    config = load_config(defaults_path(), None)
    target = backup_cli.manager_for(config)
    assert target.files is not None
    assert target.files.vault_dir == Path(config.paths.vault_dir)
    assert Path(config.paths.backups_dir) in target.files.exclude
    assert str(target.files.user_config).startswith(os.environ["NOX_HOME"])


def lose_the_vault(target: BackupManager, tmp_path: Path) -> None:
    assert target.files is not None
    target.files.vault_dir.rename(tmp_path / "vault-gone")


def test_a_missing_vault_makes_the_copy_incomplete(tmp_path: Path) -> None:
    target = manager(tmp_path)
    lose_the_vault(target, tmp_path)
    info = target.create("manual")
    summary = read_summary(archive_of(info.path))
    assert summary is not None
    assert summary.skipped == 1
    assert target.status() == (HealthStatus.LIMITED, "backup_files_incomplete")


@pytest.mark.parametrize("policy", [{"keep_count": 2}, {"max_age_days": 5}])
def test_the_last_complete_file_copy_outlives_incomplete_ones(
    tmp_path: Path, policy: dict[str, int]
) -> None:
    clock = Clock()
    target = manager(tmp_path, clock, **policy)
    good = target.create("manual")
    lose_the_vault(target, tmp_path)
    for _ in range(3):
        clock.now += timedelta(days=4)
        target.create("manual")
    target.rotate()
    assert archive_of(good.path).is_file()

    out = tmp_path / "out"
    assert backup_cli.unpack_files(target, "latest", out, say=lambda _line: None) == 0
    assert (out / "vault" / "ideas" / "lantern.md").is_file()
    lines: list[str] = []
    backup_cli.show_list(target, lines.append)
    assert any(archive_of(good.path).name in line or good.name in line for line in lines)


def test_an_old_complete_copy_leaves_once_a_newer_complete_one_exists(tmp_path: Path) -> None:
    clock = Clock()
    target = manager(tmp_path, clock, max_age_days=5)
    good = target.create("manual")
    lose_the_vault(target, tmp_path)
    clock.now += timedelta(days=6)
    target.create("manual")
    (tmp_path / "vault-gone").rename(tmp_path / "home" / "vault")
    clock.now += timedelta(days=1)
    target.create("manual")
    assert not archive_of(good.path).exists()


@pytest.mark.parametrize("exists", [False, True])
def test_unpacking_restricts_the_folder_before_it_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exists: bool
) -> None:
    info = manager(tmp_path).create("manual")
    out = tmp_path / "out"
    if exists:
        out.mkdir()
    seen: list[tuple[Path, bool, int]] = []

    def restrict(path: Path, *, directory: bool = False, strict: bool = True) -> bool:
        seen.append((path, directory, len(list(path.iterdir()))))
        return True

    monkeypatch.setattr("nox.data.backup_files.restrict_to_owner", restrict)
    extract_files(archive_of(info.path), out)
    assert seen == [(out, True, 0)]


def test_unpacking_writes_nothing_into_a_folder_it_cannot_restrict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    info = manager(tmp_path).create("manual")
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr("nox.data.backup_files.restrict_to_owner", lambda *_a, **_k: False)
    with pytest.raises(BackupError) as refused:
        extract_files(archive_of(info.path), out)
    assert refused.value.problem == "not_private"
    assert list(out.iterdir()) == []


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_unpacked_files_are_the_owners_alone(tmp_path: Path) -> None:
    info = manager(tmp_path).create("manual")
    out = tmp_path / "out"
    out.mkdir(mode=0o755)
    extract_files(archive_of(info.path), out)
    modes = {path.stat().st_mode & 0o777 for path in out.rglob("*") if path.is_dir()}
    assert modes | {out.stat().st_mode & 0o777} == {0o700}
    assert {p.stat().st_mode & 0o777 for p in out.rglob("*") if p.is_file()} == {0o600}


@pytest.mark.parametrize("policy", [{"keep_count": 2}, {"max_age_days": 5}])
def test_single_skipped_files_protect_by_number_but_not_by_age(
    tmp_path: Path, policy: dict[str, int]
) -> None:
    clock = Clock()
    target = manager(tmp_path, clock, files_max_mb=1, **policy)
    good = target.create("manual")
    assert target.files is not None
    (target.files.vault_dir / "big.bin").write_bytes(b"0" * (2 * 1024 * 1024))
    for _ in range(3):
        clock.now += timedelta(days=2 if "max_age_days" in policy else 0, minutes=1)
        target.create("manual")
    assert archive_of(good.path).exists() is ("keep_count" in policy)


def test_the_manifest_says_that_the_vault_was_missing(tmp_path: Path) -> None:
    target = manager(tmp_path)
    lose_the_vault(target, tmp_path)
    summary = read_summary(archive_of(target.create("manual").path))
    assert summary is not None
    assert summary.no_vault is True


def test_status_names_the_copy_kept_past_its_age(tmp_path: Path) -> None:
    clock = Clock()
    target = manager(tmp_path, clock, max_age_days=5)
    good = target.create("manual")
    lines: list[str] = []
    backup_cli.show_status(target, lines.append)
    assert not any("Kept past" in line for line in lines)
    lose_the_vault(target, tmp_path)
    clock.now += timedelta(days=6)
    target.create("manual")
    lines.clear()
    backup_cli.show_status(target, lines.append)
    assert any("Kept past" in line and archive_of(good.path).name in line for line in lines)


def damaged_zip(path: Path, damage: str, name: str = "manifest.json") -> None:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(name, '{"files": 1, "skipped": 0}' * 20)
    data = bytearray(path.read_bytes())
    central = data.index(b"PK\x01\x02")
    if damage == "stream":  # zlib.error
        start = 30 + len(name)
        data[start : start + 4] = b"\xff\xff\xff\xff"
    elif damage == "encrypted":  # RuntimeError
        data[6] |= 1
        data[central + 8] |= 1
    else:  # NotImplementedError
        data[8] = data[central + 10] = 99
    path.write_bytes(bytes(data))


@pytest.mark.parametrize("damage", ["stream", "encrypted", "method"])
def test_a_damaged_zip_never_stops_the_rotation(tmp_path: Path, damage: str) -> None:
    clock = Clock()
    target = manager(tmp_path, clock, max_age_days=5)
    old = target.create("manual")
    clock.now += timedelta(days=6)
    new = target.create("manual")
    old.path.write_bytes(new.path.read_bytes())  # an expired copy again
    damaged_zip(archive_of(new.path), damage)
    assert read_summary(archive_of(new.path)) is None
    target.rotate()
    assert not old.path.exists()
    damaged_zip(tmp_path / "bad.zip", damage, "vault/a.md")
    with pytest.raises(BackupError):
        extract_files(tmp_path / "bad.zip", tmp_path / "out")


def test_a_cut_off_zip_reads_as_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    info = manager(tmp_path).create("manual")

    def cut(*_args: object, **_kwargs: object) -> bytes:
        raise EOFError

    monkeypatch.setattr(zipfile.ZipFile, "read", cut)
    assert read_summary(archive_of(info.path)) is None


def test_unpacking_refuses_a_folder_filled_while_it_was_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    info = manager(tmp_path).create("manual")
    out = tmp_path / "out"

    def restrict(path: Path, **_kwargs: object) -> bool:
        write(path / "vault" / "planted.md", "planted")
        return True

    monkeypatch.setattr("nox.data.backup_files.restrict_to_owner", restrict)
    with pytest.raises(BackupError):
        extract_files(archive_of(info.path), out)
    assert [p.name for p in out.rglob("*") if p.is_file()] == ["planted.md"]


@pytest.mark.skipif(sys.platform != "win32", reason="a junction is a Windows thing")
def test_unpacking_refuses_a_linked_target(tmp_path: Path) -> None:
    import _winapi  # noqa: PLC0415

    info = manager(tmp_path).create("manual")
    (tmp_path / "elsewhere").mkdir()
    _winapi.CreateJunction(str(tmp_path / "elsewhere"), str(tmp_path / "out"))
    with pytest.raises(BackupError):
        extract_files(archive_of(info.path), tmp_path / "out")
    assert list((tmp_path / "elsewhere").iterdir()) == []


def test_unpacking_does_not_reuse_a_subfolder_it_did_not_make(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    info = manager(tmp_path).create("manual")
    out = tmp_path / "out"
    real = os.open

    def plant(path: str | Path, *args: int) -> int:
        (out / "vault").mkdir(exist_ok=True)  # appears while the settings are written
        return real(path, *args)

    monkeypatch.setattr("nox.data.backup_files.os.open", plant)
    with pytest.raises(BackupError):
        extract_files(archive_of(info.path), out)
    assert not (out / "vault" / "ideas").exists()


def test_a_vault_nothing_could_be_read_from_counts_as_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = manager(tmp_path)

    def refused(root: Path, onerror: Callable[[OSError], None]) -> Iterator[object]:
        onerror(PermissionError("no access"))
        return iter(())

    monkeypatch.setattr("nox.data.backup_files.os.walk", refused)
    summary = read_summary(archive_of(target.create("manual").path))
    assert summary is not None
    assert summary.no_vault is True


def test_a_zip_with_an_impossible_time_in_its_name_is_passed_over(tmp_path: Path) -> None:
    clock = Clock()
    target = manager(tmp_path, clock, max_age_days=5)
    old = target.create("manual")
    strange = target.backups_dir / "nox-20309999T999999999999Z-auto.files.zip"
    strange.write_bytes(archive_of(old.path).read_bytes())
    clock.now += timedelta(days=6)
    new = target.create("manual")
    assert not old.path.exists()
    assert list_archives(target.backups_dir) == [archive_of(new.path)]
    assert target.status() == (HealthStatus.AVAILABLE, "ok")
    purge_backups(target.backups_dir)
    assert not strange.exists()


def test_a_failing_choice_of_the_kept_copy_does_not_stop_the_age_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    target = manager(tmp_path, clock, max_age_days=5)
    old = target.create("manual")
    clock.now += timedelta(days=4)
    target.create("manual")
    clock.now += timedelta(days=2)

    def broken(_archive: Path) -> bool:
        raise ValueError("unexpected")

    monkeypatch.setattr("nox.data.backup_service.is_complete", broken)
    target.rotate()
    assert not old.path.exists()
    assert not archive_of(old.path).exists()
    assert target.status() == (HealthStatus.LIMITED, "backup_failed")
