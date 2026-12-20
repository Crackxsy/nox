"""Database backups: checking a database file, copying it safely, listing and rotating the copies.

Everything here is synchronous and opens its own connections, so it runs in a worker thread and
never takes the lock of the core's shared connection. A backup is made with SQLite's online backup
API: it is a consistent snapshot even while Nox writes.

A plain page copy is not enough for privacy. A deleted row can stay behind in free pages and in the
full-text index, so every copy has its search indexes rebuilt and is compacted (`VACUUM INTO`)
before it counts. What you deleted before a backup was made is not in that backup. Nothing of it
is written outside the backup folder on the way: SQLite's temporary files would land in the
system's temporary folder, so sorting happens in memory and the compacted copy is written
straight into its place.

The backup folder and every copy in it are for the owner only, where the system has file modes.

Only files named by `BACKUP_NAME` are ever listed or deleted - nothing else in the folder is
touched.
"""

from __future__ import annotations

import contextlib
import os
import re
import sqlite3
from collections.abc import Collection, Iterator
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal, get_args

__all__ = [
    "BACKUP_NAME",
    "SIDE_FILES",
    "BackupError",
    "BackupInfo",
    "BackupKind",
    "DbCheck",
    "PRIVATE_DIR_MODE",
    "check_database_file",
    "copy_database",
    "create_backup",
    "database_in_use",
    "is_valid_backup",
    "list_backups",
    "private_dir",
    "prune_backups",
    "purge_backups",
]

BackupKind = Literal["auto", "manual", "pre-migration", "pre-restore"]
DbStatus = Literal["ok", "missing", "empty", "corrupt", "unreadable"]

_STAMP = "%Y%m%dT%H%M%S%fZ"
BACKUP_NAME = re.compile(r"^nox-(\d{8}T\d{12}Z)-(auto|manual|pre-migration|pre-restore)\.db$")
_PARTIAL_SUFFIX = ".partial"
#: The page copy that is cleaned before it becomes the partial copy.
_RAW_SUFFIX = ".raw"
#: Folders that hold copies of the database: the owner only.
PRIVATE_DIR_MODE = 0o700
#: The files SQLite keeps next to a database. They belong to it and move with it.
SIDE_FILES: tuple[str, ...] = ("-wal", "-shm", "-journal")

#: Primary result codes that mean "this file is damaged". Anything else (locked, disk error, no
#: permission) says nothing about the file and must never be treated as damage.
_SQLITE_CORRUPT = 11
_SQLITE_NOTADB = 26
#: A read-only connection cannot replay a leftover journal; a normal one can.
_NEEDS_WRITABLE = frozenset({8, 14})  # SQLITE_READONLY, SQLITE_CANTOPEN
_BUSY = frozenset({5, 6})  # SQLITE_BUSY, SQLITE_LOCKED


class BackupError(RuntimeError):
    """A backup could not be made or used."""


@dataclass(frozen=True, slots=True)
class BackupInfo:
    path: Path
    created_at: datetime
    kind: BackupKind
    size: int

    @property
    def name(self) -> str:
        return self.path.name


@dataclass(frozen=True, slots=True)
class DbCheck:
    """What a look at a database file found. `migrations` counts the applied schema migrations."""

    status: DbStatus
    detail: str = ""
    migrations: int = 0


def _primary_code(exc: sqlite3.Error) -> int:
    code = getattr(exc, "sqlite_errorcode", None)
    return int(code) & 0xFF if code is not None else -1


def is_damage(exc: sqlite3.Error) -> bool:
    """The file itself is broken - as opposed to a full disk, a lock or a missing permission."""
    return _primary_code(exc) in (_SQLITE_CORRUPT, _SQLITE_NOTADB)


def _inspect(conn: sqlite3.Connection) -> DbCheck:
    rows = conn.execute("PRAGMA integrity_check").fetchall()
    if len(rows) != 1 or str(rows[0][0]).lower() != "ok":
        return DbCheck("corrupt", "; ".join(str(row[0]) for row in rows[:3])[:300])
    table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
    ).fetchone()
    count = 0
    if table is not None:
        count = int(conn.execute("SELECT count(*) FROM schema_migrations").fetchone()[0])
    return DbCheck("ok", migrations=count)


def check_database_file(path: Path, *, timeout_s: float = 10.0) -> DbCheck:
    """Look at `path` without changing it.

    The look is read-only: opening a damaged database for writing and closing it again can move
    the write-ahead log into the file and destroy what a repair would need. An empty file is
    reported as such: SQLite would call it a healthy database and Nox would start with nothing.
    """
    try:
        if not path.exists():
            return DbCheck("missing")
        if not path.is_file():
            return DbCheck("unreadable", "not a regular file")
        if path.stat().st_size == 0:
            return DbCheck("empty", "the file is empty")
    except OSError as exc:
        return DbCheck("unreadable", f"{type(exc).__name__}: {exc}")
    targets = (
        (f"{path.resolve().as_uri()}?mode=ro", True),
        (str(path), False),
    )
    failure = DbCheck("unreadable")
    for target, uri in targets:
        try:
            with closing(sqlite3.connect(target, uri=uri, timeout=timeout_s)) as conn:
                return _inspect(conn)
        except sqlite3.Error as exc:
            if _primary_code(exc) in (_SQLITE_CORRUPT, _SQLITE_NOTADB):
                return DbCheck("corrupt", str(exc))
            failure = DbCheck("unreadable", str(exc))
            if _primary_code(exc) not in _NEEDS_WRITABLE:
                break
    return failure


def database_in_use(path: Path, *, timeout_s: float = 1.0) -> bool:
    """Whether another connection - a running Nox - has this healthy database open."""
    conn = sqlite3.connect(str(path), timeout=timeout_s, isolation_level=None)
    try:
        conn.execute("PRAGMA locking_mode=EXCLUSIVE")
        conn.execute("BEGIN EXCLUSIVE")
        conn.execute("SELECT count(*) FROM sqlite_master")
        conn.execute("COMMIT")
    except sqlite3.Error as exc:
        if _primary_code(exc) in _BUSY:
            return True
        raise BackupError(f"cannot tell whether the database is in use: {exc}") from exc
    finally:
        conn.close()
    return False


def copy_database(source: Path, destination: Path) -> None:
    """A consistent copy of `source` at `destination`, which must not exist yet.

    The result is one self-contained file (no write-ahead log next to it), readable by the owner
    only where the system has file modes.
    """
    os.close(os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    with (
        closing(sqlite3.connect(str(source), timeout=30.0)) as src,
        closing(sqlite3.connect(str(destination), isolation_level=None)) as dst,
    ):
        src.execute("PRAGMA query_only = ON")
        src.backup(dst)
        dst.execute("PRAGMA journal_mode = DELETE")


def private_dir(folder: Path) -> None:
    """Create `folder` (and its parents) for the owner alone, where the system has file modes.

    A folder that exists already is left as it is - it may be one the user chose and shares with
    other things; every copy in it is owner-only anyway.
    """
    folder.mkdir(parents=True, exist_ok=True, mode=PRIVATE_DIR_MODE)


def _drop_deleted_content(raw: Path, destination: Path) -> None:
    """Rebuild every full-text index of the page copy `raw` from its table, then write it compacted
    to `destination` (which must not exist), so rows deleted before this copy was made leave no
    readable trace in it.

    `temp_store = MEMORY` and `VACUUM INTO` keep every intermediate copy away from the system's
    temporary folder: a plain `VACUUM` builds the whole database there first.
    """
    os.close(os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    with closing(sqlite3.connect(str(raw), isolation_level=None)) as conn:
        conn.execute("PRAGMA temp_store = MEMORY")
        names = [
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND lower(sql) LIKE '%using fts5%'"
            )
        ]
        for name in names:
            quoted = '"' + name.replace('"', '""') + '"'
            conn.execute(f"INSERT INTO {quoted}({quoted}) VALUES ('rebuild')")  # noqa: S608
        conn.execute("VACUUM INTO ?", (str(destination),))


def _unlink_with_side_files(path: Path) -> None:
    for suffix in ("", *SIDE_FILES):
        with contextlib.suppress(FileNotFoundError):
            path.with_name(path.name + suffix).unlink()


def _partials(backups_dir: Path) -> Iterator[Path]:
    """Half-written copies, left behind by a process that ended in the middle of a backup."""
    if backups_dir.is_dir():
        for file in backups_dir.glob(f"nox-*{_PARTIAL_SUFFIX}*"):
            base = file.name.split(_PARTIAL_SUFFIX)[0]
            if BACKUP_NAME.match(base):
                yield file


def create_backup(
    db_path: Path, backups_dir: Path, kind: BackupKind, *, now: datetime | None = None
) -> BackupInfo:
    """Make one verified backup of `db_path` in `backups_dir`.

    The copy gets its final name only after it passed the integrity check, so a file that carries
    a backup name is a usable backup. A failed attempt leaves nothing behind and never touches
    the database itself.
    """
    if kind not in get_args(BackupKind):
        raise ValueError(f"unknown backup kind {kind!r}")
    if not db_path.is_file():
        raise BackupError("there is no database to back up")
    created = (now or datetime.now(UTC)).astimezone(UTC)
    final = backups_dir / f"nox-{created.strftime(_STAMP)}-{kind}.db"
    partial = final.with_name(final.name + _PARTIAL_SUFFIX)
    raw = partial.with_name(partial.name + _RAW_SUFFIX)
    try:
        private_dir(backups_dir)
        if final.exists():
            raise BackupError(f"{final.name} exists already")
        _unlink_with_side_files(partial)
        _unlink_with_side_files(raw)
        copy_database(db_path, raw)
        _drop_deleted_content(raw, partial)
        check = check_database_file(partial)
        if check.status != "ok":
            raise BackupError(f"the copy failed its integrity check: {check.status} {check.detail}")
        os.replace(partial, final)
        size = final.stat().st_size
    except (sqlite3.Error, OSError) as exc:
        raise BackupError(f"backup failed: {type(exc).__name__}: {exc}") from exc
    finally:
        with contextlib.suppress(OSError):
            _unlink_with_side_files(raw)
        with contextlib.suppress(OSError):
            _unlink_with_side_files(partial)
    return BackupInfo(final, created, kind, size)


def list_backups(backups_dir: Path) -> list[BackupInfo]:
    """The backups in `backups_dir`, newest first. Links and foreign files are left out."""
    if not backups_dir.is_dir():
        return []
    found: list[BackupInfo] = []
    for file in backups_dir.iterdir():
        match = BACKUP_NAME.match(file.name)
        if match is None or file.is_symlink() or not file.is_file():
            continue
        try:
            created = datetime.strptime(match.group(1), _STAMP).replace(tzinfo=UTC)
        except ValueError:
            continue
        kind: BackupKind = match.group(2)  # type: ignore[assignment]
        found.append(BackupInfo(file, created, kind, file.stat().st_size))
    found.sort(key=lambda info: info.created_at, reverse=True)
    return found


def is_valid_backup(path: Path) -> bool:
    """Intact, and a Nox database (it has applied migrations) rather than an empty one."""
    check = check_database_file(path)
    return check.status == "ok" and check.migrations > 0


def prune_backups(
    backups_dir: Path,
    *,
    keep_count: int,
    max_age: timedelta,
    now: datetime | None = None,
    protect: Collection[Path] = (),
) -> list[Path]:
    """Delete backups beyond `keep_count` or older than `max_age`. Returns what was deleted.

    The newest backup always stays. A path in `protect` is exempt from the count, never from the
    age: how long a copy of deleted data may live does not depend on anything else. Half-written
    copies older than an hour go too.
    """
    moment = now or datetime.now(UTC)
    removed: list[Path] = []
    for index, info in enumerate(list_backups(backups_dir)):
        if index == 0:
            continue
        too_old = moment - info.created_at > max_age
        too_many = index >= keep_count and info.path not in protect
        if too_old or too_many:
            info.path.unlink()
            removed.append(info.path)
    for partial in _partials(backups_dir):
        with contextlib.suppress(FileNotFoundError):
            if moment.timestamp() - partial.stat().st_mtime > 3600:
                partial.unlink()
    return removed


def purge_backups(backups_dir: Path) -> int:
    """Delete every backup, half-written ones included. Returns how many files went."""
    files = [info.path for info in list_backups(backups_dir)]
    files.extend(_partials(backups_dir))
    for file in files:
        file.unlink(missing_ok=True)
    return len(files)
