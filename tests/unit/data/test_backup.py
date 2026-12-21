"""Database backups: consistent verified copies, rotation, and what a copy must not contain."""

from __future__ import annotations

import os
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from nox.data.backup import (
    BackupError,
    check_database_file,
    create_backup,
    database_in_use,
    is_valid_backup,
    list_backups,
    prune_backups,
    purge_backups,
)
from nox.data.db import Database

NOW = datetime(2030, 3, 1, 12, 0, tzinfo=UTC)
SECRET = "zzyzxqforgetme"


def make_database(path: Path, *texts: str) -> Database:
    db = Database(path)
    db.migrate()
    for text in texts:
        add_memory(db, text)
    return db


def add_memory(db: Database, text: str) -> int:
    row = db.insert_returning(
        "INSERT INTO memory_items (type, text, created_at) VALUES ('fact', ?, ?) RETURNING *",
        (text, NOW.isoformat()),
    )
    return int(row["id"])


def memory_texts(path: Path) -> list[str]:
    conn = sqlite3.connect(path)
    try:
        return [r[0] for r in conn.execute("SELECT text FROM memory_items ORDER BY id")]
    finally:
        conn.close()


# ---- looking at a file ---------------------------------------------------------------------------


def test_check_tells_the_cases_apart(tmp_path: Path) -> None:
    assert check_database_file(tmp_path / "none.db").status == "missing"
    empty = tmp_path / "empty.db"
    empty.touch()
    # SQLite itself calls an empty file a healthy database.
    assert check_database_file(empty).status == "empty"
    garbage = tmp_path / "garbage.db"
    garbage.write_bytes(os.urandom(8192))
    assert check_database_file(garbage).status == "corrupt"
    folder = tmp_path / "folder.db"
    folder.mkdir()
    assert check_database_file(folder).status == "unreadable"
    make_database(tmp_path / "good.db").close()
    good = check_database_file(tmp_path / "good.db")
    assert good.status == "ok"
    assert good.migrations > 10


def test_checking_a_damaged_database_changes_none_of_its_bytes(tmp_path: Path) -> None:
    path = tmp_path / "nox.db"
    make_database(path, "hello " * 200).close()
    raw = bytearray(path.read_bytes())
    raw[4096:12288] = b"\xab" * 8192
    path.write_bytes(bytes(raw))
    assert check_database_file(path).status == "corrupt"
    assert path.read_bytes() == bytes(raw)


def test_a_locked_database_is_not_called_damaged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "nox.db"
    make_database(path).close()

    def locked(*_args: object, **_kwargs: object) -> object:
        error = sqlite3.OperationalError("database is locked")
        error.sqlite_errorcode = sqlite3.SQLITE_BUSY  # type: ignore[misc]
        raise error

    monkeypatch.setattr(sqlite3, "connect", locked)
    assert check_database_file(path).status == "unreadable"


def test_in_use_is_seen_while_nox_has_it_open(tmp_path: Path) -> None:
    path = tmp_path / "nox.db"
    db = make_database(path)
    assert database_in_use(path, timeout_s=0.2) is True
    db.close()
    assert database_in_use(path, timeout_s=0.2) is False


# ---- making a backup -----------------------------------------------------------------------------


def test_a_backup_of_a_database_in_use_holds_what_was_committed(tmp_path: Path) -> None:
    path = tmp_path / "nox.db"
    db = make_database(path, "committed before")
    db.connection.execute("BEGIN IMMEDIATE")
    db.connection.execute(
        "INSERT INTO memory_items (type, text, created_at) VALUES ('fact', 'not yet', 'x')"
    )
    info = create_backup(path, tmp_path / "backups", "auto", now=NOW)
    db.connection.execute("COMMIT")
    db.close()
    assert info.name == "nox-20300301T120000000000Z-auto.db"
    assert memory_texts(info.path) == ["committed before"]
    assert is_valid_backup(info.path)
    # One self-contained file, nothing half-written left over.
    assert [p.name for p in (tmp_path / "backups").iterdir()] == [info.name]


def test_deleted_text_does_not_travel_into_a_backup(tmp_path: Path) -> None:
    path = tmp_path / "nox.db"
    db = make_database(path, "something harmless")
    gone = add_memory(db, f"the user lives at {SECRET}")
    db.execute("DELETE FROM memory_items WHERE id = ?", (gone,))
    info = create_backup(path, tmp_path / "backups", "auto", now=NOW)
    db.close()
    assert SECRET.encode() not in info.path.read_bytes()
    assert memory_texts(info.path) == ["something harmless"]
    # The search index of the copy still works after the rebuild.
    conn = sqlite3.connect(info.path)
    hits = conn.execute(
        "SELECT count(*) FROM memory_items_fts WHERE memory_items_fts MATCH 'harmless'"
    ).fetchone()
    conn.close()
    assert hits[0] == 1


def test_a_backup_works_with_the_vector_table_present(tmp_path: Path) -> None:
    path = tmp_path / "nox.db"
    db = make_database(path, "x")
    if not db.ensure_memory_vec(4):
        pytest.skip("sqlite-vec cannot be loaded here")
    info = create_backup(path, tmp_path / "backups", "manual", now=NOW)
    db.close()
    assert is_valid_backup(info.path)


@pytest.mark.skipif(sys.platform == "win32", reason="no POSIX file modes")
def test_a_backup_is_readable_by_its_owner_only(tmp_path: Path) -> None:
    path = tmp_path / "nox.db"
    make_database(path).close()
    info = create_backup(path, tmp_path / "backups", "auto", now=NOW)
    assert info.path.stat().st_mode & 0o077 == 0
    # A folder Nox creates for its copies is the owner's alone as well.
    assert (tmp_path / "backups").stat().st_mode & 0o077 == 0


def test_a_backup_builds_no_copy_in_the_temporary_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SQLite puts its temporary files in the system's temporary folder: a plain VACUUM would
    build a whole copy of the database there. Sorting stays in memory, the compacted copy is
    written straight into the backup folder, and only the finished backup is left in it."""
    path = tmp_path / "nox.db"
    db = make_database(path, *(f"memory number {n} " * 40 for n in range(300)))
    db.close()
    statements: list[str] = []
    real_connect = sqlite3.connect

    def tracing_connect(*args: object, **kwargs: object) -> sqlite3.Connection:
        conn = real_connect(*args, **kwargs)  # type: ignore[arg-type]
        conn.set_trace_callback(statements.append)
        return conn

    monkeypatch.setattr("nox.data.backup.sqlite3.connect", tracing_connect)
    info = create_backup(path, tmp_path / "backups", "auto", now=NOW)
    assert [p.name for p in (tmp_path / "backups").iterdir()] == [info.name]
    assert "PRAGMA temp_store = MEMORY" in statements
    assert not any(statement.strip().upper() == "VACUUM" for statement in statements)
    assert len(memory_texts(info.path)) == 300


def test_a_failed_backup_leaves_nothing_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "nox.db"
    make_database(path, "x").close()
    original = path.read_bytes()

    def fail(_raw: Path, _destination: Path) -> None:
        raise sqlite3.OperationalError("disk is full")

    monkeypatch.setattr("nox.data.backup._drop_deleted_content", fail)
    with pytest.raises(BackupError, match="disk is full"):
        create_backup(path, tmp_path / "backups", "auto", now=NOW)
    assert list((tmp_path / "backups").iterdir()) == []
    assert path.read_bytes() == original


def test_a_copy_that_fails_its_check_gets_no_backup_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "nox.db"
    make_database(path, "x").close()

    def damage(_raw: Path, copy: Path) -> None:
        copy.write_bytes(os.urandom(4096))

    monkeypatch.setattr("nox.data.backup._drop_deleted_content", damage)
    with pytest.raises(BackupError, match="integrity"):
        create_backup(path, tmp_path / "backups", "auto", now=NOW)
    assert list_backups(tmp_path / "backups") == []


def test_no_database_no_backup(tmp_path: Path) -> None:
    with pytest.raises(BackupError, match="no database"):
        create_backup(tmp_path / "nox.db", tmp_path / "backups", "auto")


def test_an_empty_database_is_not_a_usable_backup(tmp_path: Path) -> None:
    hollow = tmp_path / "hollow.db"
    conn = sqlite3.connect(hollow)
    conn.execute("CREATE TABLE t (a)")
    conn.commit()
    conn.close()
    assert check_database_file(hollow).status == "ok"
    assert is_valid_backup(hollow) is False


# ---- listing and rotating ------------------------------------------------------------------------


def fake_backup(folder: Path, age: timedelta, kind: str = "auto") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    stamp = (NOW - age).strftime("%Y%m%dT%H%M%S%fZ")
    path = folder / f"nox-{stamp}-{kind}.db"
    path.write_bytes(b"x")
    return path


def test_only_files_with_a_backup_name_are_listed_or_removed(tmp_path: Path) -> None:
    folder = tmp_path / "backups"
    ours = [fake_backup(folder, timedelta(days=d)) for d in (1, 100, 200)]
    foreign = [folder / "nox.db", folder / "notes.txt", folder / "nox-old-auto.db"]
    for file in foreign:
        file.write_bytes(b"keep")
    assert [info.path for info in list_backups(folder)] == ours
    purge_backups(folder)
    assert sorted(folder.iterdir()) == sorted(foreign)


def test_rotation_by_count_keeps_the_newest(tmp_path: Path) -> None:
    folder = tmp_path / "backups"
    files = [fake_backup(folder, timedelta(hours=h)) for h in range(1, 7)]
    removed = prune_backups(folder, keep_count=3, max_age=timedelta(days=14), now=NOW)
    assert sorted(removed) == sorted(files[3:])
    assert [info.path for info in list_backups(folder)] == files[:3]


def test_rotation_by_age_deletes_old_ones_but_never_the_newest(tmp_path: Path) -> None:
    folder = tmp_path / "backups"
    young = fake_backup(folder, timedelta(days=13, hours=23))
    old = fake_backup(folder, timedelta(days=14, hours=1))
    older = fake_backup(folder, timedelta(days=30), "pre-migration")
    removed = prune_backups(folder, keep_count=10, max_age=timedelta(days=14), now=NOW)
    assert sorted(removed) == sorted([old, older])
    assert [info.path for info in list_backups(folder)] == [young]
    # Alone and ancient: still the only way back, so it stays.
    removed = prune_backups(
        folder, keep_count=1, max_age=timedelta(days=1), now=NOW + timedelta(days=400)
    )
    assert removed == []


def test_a_protected_backup_is_spared_the_count_but_never_the_age(tmp_path: Path) -> None:
    folder = tmp_path / "backups"
    files = [fake_backup(folder, timedelta(days=d)) for d in (1, 2, 3, 20)]
    removed = prune_backups(
        folder, keep_count=1, max_age=timedelta(days=14), now=NOW, protect={files[2], files[3]}
    )
    assert sorted(removed) == sorted([files[1], files[3]])


def test_stale_half_written_copies_are_cleared(tmp_path: Path) -> None:
    folder = tmp_path / "backups"
    folder.mkdir()
    stale = folder / "nox-20300101T000000000000Z-auto.db.partial"
    fresh = folder / "nox-20300301T115900000000Z-auto.db.partial"
    for file, age in ((stale, timedelta(hours=2)), (fresh, timedelta(minutes=1))):
        file.write_bytes(b"x")
        moment = (NOW - age).timestamp()
        os.utime(file, (moment, moment))
    prune_backups(folder, keep_count=3, max_age=timedelta(days=14), now=NOW)
    assert list(folder.iterdir()) == [fresh]


# ---- owner-only on every system ------------------------------------------------------------------


class Restrictions:
    """Stands in for `restrict_to_owner`: records what was restricted, succeeds or not."""

    def __init__(self, works: bool = True) -> None:
        self.works = works
        self.calls: list[tuple[str, bool, int]] = []

    def __call__(self, path: Path, *, directory: bool = False, strict: bool = True) -> bool:
        assert strict is False  # backups act on False themselves; they must never see a raise
        size = path.stat().st_size if path.is_file() else -1
        self.calls.append((path.name, directory, size))
        return self.works


def test_the_folder_and_every_copy_are_restricted_before_anything_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "nox.db"
    make_database(path, "x").close()
    restricted = Restrictions()
    monkeypatch.setattr("nox.data.backup.restrict_to_owner", restricted)
    info = create_backup(path, tmp_path / "backups", "auto", now=NOW)
    names = [(name, directory) for name, directory, _size in restricted.calls]
    assert names[0] == ("backups", True)
    assert (info.name + ".partial.raw", False) in names
    assert (info.name + ".partial", False) in names
    # Each file was restricted while it was still empty.
    assert all(size == 0 for _name, directory, size in restricted.calls if not directory)


def test_a_folder_that_exists_already_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "nox.db"
    make_database(path, "x").close()
    (tmp_path / "shared").mkdir()
    restricted = Restrictions()
    monkeypatch.setattr("nox.data.backup.restrict_to_owner", restricted)
    create_backup(path, tmp_path / "shared", "auto", now=NOW)
    assert not any(directory for _name, directory, _size in restricted.calls)


def test_a_copy_that_cannot_be_restricted_is_not_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "nox.db"
    make_database(path, "x").close()
    (tmp_path / "backups").mkdir()
    monkeypatch.setattr("nox.data.backup.restrict_to_owner", Restrictions(works=False))
    with pytest.raises(BackupError) as caught:
        create_backup(path, tmp_path / "backups", "auto", now=NOW)
    assert caught.value.problem == "not_private"
    assert list((tmp_path / "backups").iterdir()) == []


def test_a_full_disk_is_named_as_such(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "nox.db"
    make_database(path, "x").close()

    def full(_raw: Path, _destination: Path) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("nox.data.backup._drop_deleted_content", full)
    with pytest.raises(BackupError) as caught:
        create_backup(path, tmp_path / "backups", "auto", now=NOW)
    assert caught.value.problem == "no_space"
