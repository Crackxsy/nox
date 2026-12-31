"""What happens when the database cannot be used as it is - and putting a backup back.

The one rule: Nox never starts with an empty database without saying so, and never deletes a
damaged one.

* **Healthy** - nothing happens.
* **Cannot be read** (locked, disk error, no permission) - that says nothing about the file, so
  nothing is touched and the start fails. A passing disk problem must not cost the memory.
* **Damaged or empty** - the file and its write-ahead log are set aside in `damaged/`, and the
  newest backup that passes its check is put in its place. Without one, Nox starts with a fresh
  database in safe mode.
* **Gone, although backups exist** - nothing is restored on its own (the user may have deleted it
  on purpose); Nox starts with a fresh database in safe mode and says how to restore.

Whatever happened is written to `recovery.json` next to the database, before any file moves, so an
interrupted recovery is finished at the next start and the notice survives restarts until the user
acknowledges it. A notice that is there but cannot be read counts as unread: backups and rotation
rest until the user acknowledges it, which keeps the file aside (`nox backup acknowledge`).

A restored database is older than the one it replaces. Trust that was withdrawn in between must not
come back with it, so every paired device, node certificate, open pairing code, recording consent
and remembered grant in the restored copy is revoked: pair again.

Nor may what was deleted in between. The database notes every deletion (table, number and time of
the row - never its content) in `deletion_log`, filled by triggers that are set up with the backups
(`remember_deletions`). The note travels with every backup and is also kept in `deletions.json`
next to the database, so it outlives a damaged one; all of them are applied to the copy before it
takes the database's place.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
from collections.abc import Iterable
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ValidationError

from nox.core.logging import get_logger
from nox.data.backup import (
    SIDE_FILES,
    BackupError,
    BackupInfo,
    check_database_file,
    copy_database,
    create_backup,
    database_in_use,
    is_damage,
    is_valid_backup,
    list_backups,
    private_dir,
)
from nox.ipc.tokens import restrict_to_owner

__all__ = [
    "DAMAGED_DIR",
    "DELETIONS_FILE",
    "NOTICE_FILE",
    "DatabaseUnavailableError",
    "NoticeUnreadableError",
    "RecoveryNotice",
    "acknowledge",
    "load_notice",
    "notice_text",
    "notice_unreadable",
    "prepare_database",
    "purge_set_aside",
    "read_notice",
    "record_history_cleared",
    "remember_deletions",
    "set_aside_files",
    "staging_files",
    "restore_backup",
    "revoke_restored_trust",
    "save_notice",
]

log = get_logger(__name__)

NOTICE_FILE = "recovery.json"
DAMAGED_DIR = "damaged"
_STAGING_SUFFIX = ".restoring"
_REPLACED_DIR = "replaced"
_REVOKE_REASON = "database restored from a backup"

Cause = Literal["corrupt", "empty", "missing", "requested"]
Outcome = Literal[
    "in_progress", "restored", "started_empty", "database_missing", "restored_by_user"
]


class DatabaseUnavailableError(RuntimeError):
    """The database cannot be opened or recovered right now. Nothing was changed."""


class RecoveryNotice(BaseModel):
    """What happened to the database, until the user has seen it."""

    at: datetime
    cause: Cause
    outcome: Outcome
    detail: str = ""
    restored_from: str = ""
    restored_backup_at: datetime | None = None
    #: The folder the damaged (or replaced) files were moved to; empty if there was none.
    set_aside: str = ""
    acknowledged_at: datetime | None = None
    audited: bool = False
    announced: bool = False

    @property
    def pending(self) -> bool:
        return self.acknowledged_at is None

    @property
    def restricted(self) -> bool:
        """Nox runs on a fresh database although there was one before: safe mode."""
        return self.outcome in ("started_empty", "database_missing")

    @property
    def holds_backups(self) -> bool:
        """An unread restricted recovery: the database in place is an empty stand-in. Backing
        it up would make it the newest copy and rotation would then remove the real ones."""
        return self.restricted and self.pending


class NoticeUnreadableError(RuntimeError):
    """`recovery.json` is there and cannot be read: what it said is unknown."""


def read_notice(database_dir: Path) -> RecoveryNotice | None:
    """The notice on record, None when there is none. Raises `NoticeUnreadableError`."""
    path = database_dir / NOTICE_FILE
    try:
        return RecoveryNotice.model_validate_json(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, ValidationError) as exc:
        log.error("db.recovery_notice_unreadable", error=type(exc).__name__)
        raise NoticeUnreadableError(type(exc).__name__) from exc


def load_notice(database_dir: Path) -> RecoveryNotice | None:
    """`read_notice`, with an unreadable notice as none; see `notice_unreadable`."""
    try:
        return read_notice(database_dir)
    except NoticeUnreadableError:
        return None


def notice_unreadable(database_dir: Path) -> bool:
    try:
        read_notice(database_dir)
    except NoticeUnreadableError:
        return True
    return False


def _write_atomically(path: Path, text: str) -> None:
    """All or nothing, also when the process or the power goes in the middle of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def save_notice(database_dir: Path, notice: RecoveryNotice) -> None:
    _write_atomically(database_dir / NOTICE_FILE, notice.model_dump_json(indent=2))


def acknowledge(database_dir: Path, *, now: datetime | None = None) -> bool:
    """The user has seen the notice. False when there was nothing to acknowledge."""
    moment = now or datetime.now(UTC)
    try:
        notice = read_notice(database_dir)
    except NoticeUnreadableError:
        # Kept, not deleted: it may be the only record of where the damaged files are.
        path = database_dir / NOTICE_FILE
        os.replace(path, path.with_name(f"{path.name}.unreadable-{moment:%Y%m%dT%H%M%S%fZ}"))
        return True
    if notice is None or not notice.pending:
        return False
    save_notice(database_dir, notice.model_copy(update={"acknowledged_at": moment}))
    return True


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def purge_set_aside(db_path: Path) -> int:
    """Delete the databases Nox moved out of the way. Returns how many files went.

    Only files with the database's own names, inside the folders below `damaged/` and
    `replaced/`; anything else there stays, and a link is never followed.
    """
    removed = 0
    for file in set_aside_files(db_path):
        file.unlink()
        removed += 1
    for base in _set_aside_bases(db_path):
        for folder in list(base.iterdir()):
            if folder.is_dir() and not _is_link(folder):
                with contextlib.suppress(OSError):  # not empty: something of the user's is in it
                    folder.rmdir()
        with contextlib.suppress(OSError):
            base.rmdir()
    return removed


def _set_aside_bases(db_path: Path) -> list[Path]:
    bases = (db_path.parent / name for name in (DAMAGED_DIR, _REPLACED_DIR))
    return [base for base in bases if base.is_dir() and not _is_link(base)]


def set_aside_files(db_path: Path) -> list[Path]:
    """The files of the databases Nox moved out of the way: regular files with the database's own
    names, one folder below `damaged/` and `replaced/`, reached without passing a link."""
    return [
        file
        for base in _set_aside_bases(db_path)
        for folder in base.iterdir()
        if folder.is_dir() and not _is_link(folder)
        for file in (folder / (db_path.name + suffix) for suffix in ("", *SIDE_FILES))
        if file.is_file() and not _is_link(file)
    ]


def notice_text(notice: RecoveryNotice, language: str) -> str:
    """The notice in plain words. It names no folder: it is shown and spoken."""
    german = language.startswith("de")
    when = (
        notice.restored_backup_at.astimezone().strftime(
            "%d.%m.%Y %H:%M" if german else "%Y-%m-%d %H:%M"
        )
        if notice.restored_backup_at is not None
        else ""
    )
    if notice.outcome in ("restored", "restored_by_user"):
        if german:
            lead = (
                "Meine Datenbank war beschädigt. Ich habe sie"
                if notice.outcome == "restored"
                else "Die Datenbank wurde auf deinen Wunsch"
            )
            tail = "" if notice.outcome == "restored" else " worden"
            return (
                f"{lead} aus der Sicherung vom {when} wiederhergestellt{tail}. Was danach "
                "dazukam, fehlt. Gekoppelte Geräte und Aufnahme-Einwilligungen musst du neu "
                "einrichten."
            )
        lead = (
            "My database was damaged. I restored it"
            if notice.outcome == "restored"
            else "The database was restored at your request"
        )
        return (
            f"{lead} from the backup of {when}. What came after it is missing. Paired devices and "
            "recording consents have to be set up again."
        )
    if notice.outcome == "database_missing":
        if german:
            return (
                "Meine Datenbank fehlt, obwohl es Sicherungen gibt. Ich laufe im sicheren Modus "
                "mit leerem Gedächtnis. Beende mich und stelle mit nox backup restore latest "
                "wieder her - oder verlasse den sicheren Modus, um neu anzufangen."
            )
        return (
            "My database is gone although there are backups. I am in safe mode with an empty "
            "memory. Stop me and run nox backup restore latest - or leave safe mode to start over."
        )
    if german:
        return (
            "Meine Datenbank war beschädigt und es gibt keine brauchbare Sicherung. Die "
            "beschädigte Datei ist aufgehoben. Ich laufe im sicheren Modus mit leerem Gedächtnis."
        )
    return (
        "My database was damaged and there is no usable backup. The damaged file is kept. I am "
        "in safe mode with an empty memory."
    )


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}


# ---- what was deleted ----------------------------------------------------------------------------

DELETIONS_FILE = "deletions.json"
_LOG_TABLE = "deletion_log"
#: Table -> the column that numbers a row, and the one that tells two rows with the same number
#: apart (a number can be given out again).
_DELETABLE: dict[str, tuple[str, str]] = {
    "turns": ("id", "ts"),
    "memory_items": ("id", "created_at"),
    "tasks": ("id", "created_at"),
    "viewers": ("twitch_user_id", "first_seen_at"),
    "viewer_memory": ("id", "created_at"),
    "chat_events": ("id", "ts"),
}
#: Rows that are not removed but marked as withdrawn: table -> the column that marks it.
_WITHDRAWABLE = {"reminders": "cancelled_at", "watchers": "deleted_at"}
#: Rows here carry an expiry date, and Nox removes them by itself once it has passed. Only a
#: deletion before that date is the person's and is noted: a computer clock that runs ahead must not
#: turn what expired under it into something to delete from every good copy. The retention job
#: removes what really has expired from a restored copy again. Reminders and notifications are not
#: here at all: only Nox's own tidying removes their rows.
_EXPIRING = frozenset({"turns", "memory_items", "viewers", "viewer_memory", "chat_events"})
#: Child table -> (column, parent table, its key). What goes along when the parent expires is no
#: deletion by the person either, so its notes are taken back. The trigger that does this names
#: only the parent: one that named another table would stop a migration from rebuilding it.
_CASCADED = {"viewer_memory": ("viewer_id", "viewers", "twitch_user_id")}
_UNEXPIRED = (
    "(old.retain_until IS NULL OR substr(old.retain_until, 1, 19) "
    "> strftime('%Y-%m-%dT%H:%M:%S', 'now'))"
)
#: The entry for "the history was deleted up to `row_key`".
_HISTORY = "audit_log"
_CLEARED = "cleared"
#: A note is dropped once it is this much older than the oldest backup: no copy holds the row.
_NOTE_MARGIN = timedelta(days=30)

_LOG_SCHEMA = f"""CREATE TABLE IF NOT EXISTS {_LOG_TABLE} (
    tbl TEXT NOT NULL, row_id TEXT NOT NULL, row_key TEXT NOT NULL, mark TEXT NOT NULL,
    at TEXT NOT NULL, value TEXT NOT NULL,
    PRIMARY KEY (tbl, row_id, row_key, mark)
) WITHOUT ROWID"""
_NOW_SQL = "strftime('%Y-%m-%dT%H:%M:%fZ', 'now')"


@dataclass(slots=True)
class _Deletions:
    #: (table, row number, row key, mark) -> (when noted, the value of the mark)
    rows: dict[tuple[str, str, str, str], tuple[str, str]] = field(default_factory=dict)
    #: Digests of forgotten facts (`memory_forgotten`) -> when.
    forgotten: dict[str, str] = field(default_factory=dict)

    def add(self, other: _Deletions) -> None:
        for key, value in other.rows.items():
            self.rows.setdefault(key, value)
        for digest, at in other.forgotten.items():
            self.forgotten.setdefault(digest, at)

    def __bool__(self) -> bool:
        return bool(self.rows or self.forgotten)

    def dumps(self) -> str:
        return json.dumps(
            {
                "rows": sorted([*key, *value] for key, value in self.rows.items()),
                "forgotten": sorted(self.forgotten.items()),
            },
            separators=(",", ":"),
        )


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _triggers(present: set[str]) -> dict[str, str]:
    """Name -> statement of every trigger that notes a deletion, for the tables in `present`."""
    wanted: dict[str, str] = {}
    insert = f"INSERT OR IGNORE INTO {_LOG_TABLE} VALUES"  # noqa: S608 - constants only
    for table, (number, key) in _DELETABLE.items():
        if table not in present:
            continue
        when = f"WHEN {_UNEXPIRED} " if table in _EXPIRING else ""
        parent_id = f"old.{_CASCADED[table][0]}" if table in _CASCADED else "''"
        name = f"{_LOG_TABLE}_{table}"
        wanted[name] = (
            f"CREATE TRIGGER {name} AFTER DELETE ON {table} {when}"
            f"BEGIN {insert} ('{table}', old.{number}, old.{key}, '', {_NOW_SQL}, {parent_id}); END"
        )
    for child, (_column, parent, parent_key) in _CASCADED.items():
        if child not in present or parent not in present:
            continue
        # The cascade has run by now, in the same statement: 'now' is the same as for its notes.
        name = f"{_LOG_TABLE}_{parent}_expired"
        wanted[name] = (
            f"CREATE TRIGGER {name} AFTER DELETE ON {parent} WHEN NOT {_UNEXPIRED} "  # noqa: S608
            f"BEGIN DELETE FROM {_LOG_TABLE} WHERE tbl = '{child}' AND mark = '' "
            f"AND value = old.{parent_key} AND at = {_NOW_SQL}; END"
        )
    for table, mark in _WITHDRAWABLE.items():
        if table not in present:
            continue
        name = f"{_LOG_TABLE}_{table}_{mark}"
        wanted[name] = (
            f"CREATE TRIGGER {name} AFTER UPDATE OF {mark} "
            f"ON {table} WHEN old.{mark} IS NULL AND new.{mark} IS NOT NULL "
            f"BEGIN {insert} ('{table}', old.id, old.created_at, '{mark}', {_NOW_SQL}, "
            f"new.{mark}); END"
        )
    return wanted


def _install_log(conn: sqlite3.Connection) -> None:
    """The note table and its triggers, for every table there is. Safe to repeat: a migration that
    rebuilds a table takes its triggers with it, and a trigger of an earlier form - also one in a
    copy being restored - is replaced. The caller holds the transaction."""
    present = _tables(conn)
    conn.execute(_LOG_SCHEMA)
    wanted = _triggers(present)
    installed = {
        str(row[0]): str(row[1])
        for row in conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'")
        if str(row[0]).startswith(f"{_LOG_TABLE}_")
    }
    for name, statement in installed.items():
        if wanted.get(name) != statement:
            conn.execute(f"DROP TRIGGER {name}")
    for name, statement in wanted.items():
        if installed.get(name) != statement:
            conn.execute(statement)


def _read_log(conn: sqlite3.Connection) -> _Deletions:
    found = _Deletions()
    present = _tables(conn)
    if _LOG_TABLE in present:
        for row in conn.execute(f"SELECT tbl, row_id, row_key, mark, at, value FROM {_LOG_TABLE}"):  # noqa: S608
            found.rows[(str(row[0]), str(row[1]), str(row[2]), str(row[3]))] = (
                str(row[4]),
                str(row[5]),
            )
    if "memory_forgotten" in present:
        for row in conn.execute("SELECT digest, forgotten_at FROM memory_forgotten"):
            found.forgotten[str(row[0])] = str(row[1])
    return found


def _read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5.0)


def _log_of(path: Path) -> _Deletions:
    """What the database at `path` noted - nothing when it is not there or cannot be read."""
    if not path.is_file():
        return _Deletions()
    try:
        with closing(_read_only(path)) as conn:
            return _read_log(conn)
    except sqlite3.Error as exc:
        log.warning("db.deletions_unreadable", file=path.name, error=type(exc).__name__)
        return _Deletions()


def _log_file(directory: Path) -> _Deletions:
    """What `deletions.json` holds. A damaged one is set aside, never written over. Raises
    `OSError` when it cannot be opened or moved: what it says is unknown then, and nothing may
    take its place."""
    path = directory / DELETIONS_FILE
    found = _Deletions()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        for tbl, row_id, row_key, mark, at, value in data["rows"]:
            found.rows[(str(tbl), str(row_id), str(row_key), str(mark))] = (str(at), str(value))
        for digest, at in data["forgotten"]:
            found.forgotten[str(digest)] = str(at)
    except FileNotFoundError:
        return found
    except (ValueError, KeyError, TypeError) as exc:
        aside = path.with_name(f"{path.name}.unreadable-{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}")
        path.replace(aside)
        log.warning("db.deletions_file_unreadable", kept=aside.name, error=type(exc).__name__)
        return _Deletions()
    return found


def _save_log_file(directory: Path, deletions: _Deletions) -> None:
    path = directory / DELETIONS_FILE
    text = deletions.dumps()
    with contextlib.suppress(OSError, ValueError):
        if path.read_text(encoding="utf-8") == text:
            return
    if deletions or path.exists():
        _write_atomically(path, text)


def remember_deletions(db_path: Path, backups: list[BackupInfo]) -> None:
    """Note deletions from now on, and keep the notes outside the database too. Notes about rows
    that no backup in `backups` can hold are dropped.

    Only for the database Nox runs on (it opens it for writing). A failure is logged and tried
    again with the next call.
    """
    if not backups or not db_path.is_file():
        return
    oldest = min(min(info.created_at for info in backups), datetime.now(UTC))
    limit = (oldest - _NOTE_MARGIN).strftime("%Y-%m-%dT%H:%M:%S")
    try:
        with closing(sqlite3.connect(str(db_path), timeout=10.0, isolation_level=None)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            _install_log(conn)
            conn.execute(f"DELETE FROM {_LOG_TABLE} WHERE at < ?", (limit,))  # noqa: S608
            conn.execute("COMMIT")
            noted = _read_log(conn)
        noted.add(_log_file(db_path.parent))
        noted.rows = {key: value for key, value in noted.rows.items() if value[0] >= limit}
        _save_log_file(db_path.parent, noted)
    except (sqlite3.Error, OSError) as exc:
        log.warning("db.deletions_not_noted", error=f"{type(exc).__name__}: {exc}")


def record_history_cleared(db_path: Path, before: datetime) -> None:
    """The user deleted the history up to `before`: a restored copy loses it again."""
    deletions = _log_file(db_path.parent)
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    deletions.rows[(_HISTORY, "", before.astimezone(UTC).isoformat(), _CLEARED)] = (stamp, "")
    _save_log_file(db_path.parent, deletions)


def _still_there(db_path: Path, deletions: _Deletions) -> None:
    """Drop notes about rows the current database still holds: they were not deleted."""
    try:
        with closing(_read_only(db_path)) as conn:
            present = _tables(conn)
            for key in list(deletions.rows):
                table, row_id, row_key, mark = key
                if mark or table not in _DELETABLE or table not in present:
                    continue
                number, column = _DELETABLE[table]
                query = f"SELECT 1 FROM {table} WHERE {number} = ? AND {column} = ?"  # noqa: S608
                if conn.execute(query, (row_id, row_key)).fetchone() is not None:
                    del deletions.rows[key]
    except sqlite3.Error as exc:
        log.warning("db.deletions_unreadable", file=db_path.name, error=type(exc).__name__)


def _collect_deletions(db_path: Path, backups: Iterable[BackupInfo]) -> _Deletions:
    """Everything known to have been deleted: from the database in place (as far as it can be
    read), the file next to it and every backup."""
    deletions = _log_of(db_path)
    deletions.add(_log_file(db_path.parent))
    for info in backups:
        deletions.add(_log_of(info.path))
    if db_path.is_file():
        _still_there(db_path, deletions)
    return deletions


def _drop_vectors(conn: sqlite3.Connection, fact_ids: list[str]) -> None:
    present = _tables(conn)
    if "vec_map" not in present or not fact_ids:
        return
    vectors = "memory_vec" in present
    if vectors:
        try:
            import sqlite_vec  # noqa: PLC0415 - optional dependency

            conn.enable_load_extension(True)
            sqlite_vec.load(conn)
            conn.enable_load_extension(False)
        except (ImportError, AttributeError, sqlite3.Error, OSError) as exc:
            # Without the mapping below a vector is never found again.
            log.warning("db.vectors_not_removed", error=type(exc).__name__)
            vectors = False
    for fact_id in fact_ids:
        where = "kind = 'memory_item' AND ref_id = ?"
        query = f"SELECT id FROM vec_map WHERE {where}"  # noqa: S608
        for row in conn.execute(query, (fact_id,)).fetchall():
            if vectors:
                conn.execute("DELETE FROM memory_vec WHERE rowid = ?", (row[0],))
        conn.execute(f"DELETE FROM vec_map WHERE {where}", (fact_id,))  # noqa: S608


def _clear_history(conn: sqlite3.Connection, before: datetime) -> None:
    from nox.security.audit import HistoryRefusedError, SqliteAuditLog  # noqa: PLC0415

    try:
        SqliteAuditLog(conn).clear_history(before=before)
    except HistoryRefusedError:
        # The copy's chain is broken: the start on it says so; nothing is destroyed here.
        log.error("db.restored_history_not_cleared")


def _apply_deletions(path: Path, deletions: _Deletions) -> None:
    """Delete from the database at `path` what `deletions` names, and leave no readable trace.
    Its own notes are brought to the current form, also when there is nothing to delete."""
    with closing(sqlite3.connect(str(path), isolation_level=None)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA secure_delete = ON")
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.execute("BEGIN IMMEDIATE")
        _install_log(conn)
        present = _tables(conn)
        facts: list[str] = []
        removed = 0
        cleared = ""
        for (table, row_id, row_key, mark), (at, value) in deletions.rows.items():
            if table == _HISTORY and mark == _CLEARED:
                cleared = max(cleared, row_key)
            elif table not in present:
                continue
            elif not mark and table in _DELETABLE:
                number, column = _DELETABLE[table]
                gone = conn.execute(
                    f"DELETE FROM {table} WHERE {number} = ? AND {column} = ?",  # noqa: S608
                    (row_id, row_key),
                ).rowcount
                removed += gone
                if gone and table == "memory_items":
                    facts.append(row_id)
            elif _WITHDRAWABLE.get(table) == mark:
                conn.execute(
                    f"UPDATE {table} SET {mark} = ? "  # noqa: S608
                    f"WHERE id = ? AND created_at = ? AND {mark} IS NULL",
                    (value, row_id, row_key),
                )
            conn.execute(
                f"INSERT OR REPLACE INTO {_LOG_TABLE} VALUES (?, ?, ?, ?, ?, ?)",  # noqa: S608
                (table, row_id, row_key, mark, at, value),
            )
        if "memory_forgotten" in present:
            conn.executemany(
                "INSERT OR IGNORE INTO memory_forgotten (digest, forgotten_at) VALUES (?, ?)",
                list(deletions.forgotten.items()),
            )
        _drop_vectors(conn, facts)
        conn.execute("COMMIT")
        if cleared:
            _clear_history(conn, datetime.fromisoformat(cleared))
        if removed or cleared:
            if "memory_items_fts" in present:
                conn.execute("INSERT INTO memory_items_fts(memory_items_fts) VALUES ('rebuild')")
            conn.execute("VACUUM")


def revoke_restored_trust(path: Path, *, now: datetime | None = None) -> None:
    """Revoke everything in `path` that grants somebody access or permission."""
    stamp = (now or datetime.now(UTC)).isoformat()
    with closing(sqlite3.connect(str(path), isolation_level=None)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for table in ("paired_devices", "node_certs", "consents", "temporary_grants"):
            columns = _columns(conn, table)
            if "revoked_at" not in columns:
                continue
            conn.execute(
                f"UPDATE {table} SET revoked_at = ? WHERE revoked_at IS NULL",  # noqa: S608
                (stamp,),
            )
            if "revoked_reason" in columns:
                conn.execute(
                    f"UPDATE {table} SET revoked_reason = ? "  # noqa: S608
                    "WHERE revoked_at = ? AND revoked_reason = ''",
                    (_REVOKE_REASON, stamp),
                )
        if "redeemed_at" in _columns(conn, "remote_pairings"):
            conn.execute("DELETE FROM remote_pairings WHERE redeemed_at IS NULL")
        if "core_opted_in" in _columns(conn, "node_capabilities"):
            conn.execute("UPDATE node_capabilities SET core_opted_in = 0")
        conn.execute("COMMIT")


def staging_files(db_path: Path) -> list[Path]:
    """Where the copy a restore prepares lives, its side files included."""
    staged = db_path.with_name(db_path.name + _STAGING_SUFFIX)
    return [staged.with_name(staged.name + suffix) for suffix in ("", *SIDE_FILES)]


def discard_staging(db_path: Path) -> None:
    """Remove the half-finished copy of a restore, if one is lying around."""
    for file in staging_files(db_path):
        with contextlib.suppress(OSError):
            file.unlink(missing_ok=True)


def _stage(db_path: Path, backup: Path, now: datetime, deletions: _Deletions) -> Path:
    """A checked copy of `backup` next to the database, ready to be renamed: trust revoked, and
    without what was deleted since."""
    staged = db_path.with_name(db_path.name + _STAGING_SUFFIX)
    discard_staging(db_path)
    try:
        # Restricted to the owner where possible; a drive without permissions must not keep the
        # database from coming back (the database it replaces lived there just the same).
        copy_database(backup, staged, strict=False)
        revoke_restored_trust(staged, now=now)
        _apply_deletions(staged, deletions)
        if not is_valid_backup(staged):
            raise BackupError(f"{backup.name} did not survive the copy")
    except BaseException:
        discard_staging(db_path)
        raise
    return staged


def _move_back(folder: Path, db_path: Path) -> None:
    """Undo `_move_aside`. The database goes last, so it never appears without its log."""
    for suffix in (*SIDE_FILES, ""):
        source = folder / (db_path.name + suffix)
        if source.exists():
            os.replace(source, db_path.with_name(db_path.name + suffix))
    with contextlib.suppress(OSError):
        folder.rmdir()


def _set_aside_folder(db_path: Path, parent: str, now: datetime) -> Path:
    base = db_path.parent / parent / now.strftime("%Y%m%dT%H%M%S%fZ")
    folder, counter = base, 1
    while folder.exists():
        folder = base.with_name(f"{base.name}-{counter}")
        counter += 1
    return folder


def _resumed_folder(db_path: Path) -> Path | None:
    """The set-aside folder of a recovery that was cut off, so what is left joins what went."""
    notice = load_notice(db_path.parent)
    if notice is None or notice.outcome != "in_progress" or not notice.set_aside:
        return None
    folder = Path(notice.set_aside)
    damaged = db_path.parent / DAMAGED_DIR
    return folder if folder.parent == damaged and folder.is_dir() else None


def _move_aside(db_path: Path, folder: Path) -> bool:
    """Move the database and its side files together into `folder`. False when there was nothing.

    Names are kept, so the set can be opened where it lands. The folder exists before anything
    moves, and the files go all or none: if one cannot be moved, those already moved go back, so
    a database is never separated from its write-ahead log. If even that fails, what is where is
    logged (names only) and the recovery notice - written before - lets the next start put the rest
    into the same folder. The folder and the files are made the owner's alone (file mode, or the
    ACL on Windows); where that is not possible it is logged - they had the database folder's
    protection before and keep it.
    """
    sources = [
        db_path.with_name(db_path.name + suffix)
        for suffix in ("", *SIDE_FILES)
        if db_path.with_name(db_path.name + suffix).exists()
    ]
    if not sources:
        return False
    private_dir(folder, strict=False)
    moved: list[Path] = []
    try:
        for source in sources:
            os.replace(source, folder / source.name)
            moved.append(source)
    except OSError:
        back: list[Path] = []
        try:
            # Side files first, the database last: it never reappears without its log.
            for source in sorted(moved, key=lambda p: p == db_path):
                os.replace(folder / source.name, source)
                back.append(source)
        except OSError:
            log.error(
                "db.set_aside_incomplete",
                moved=[p.name for p in moved if p not in back],
                left=[p.name for p in sources if p not in moved or p in back],
            )
        else:
            log.error("db.set_aside_failed", files=[p.name for p in sources])
        raise
    for source in moved:
        with contextlib.suppress(OSError):
            if not restrict_to_owner(folder / source.name, strict=False):
                log.error("db.set_aside_not_restricted", file=source.name)
    return True


def _loss_began(directory: Path, moment: datetime) -> datetime:
    """While a restricted recovery is open, the loss dates from when it was first noticed - a
    later start must not move it past anything that was made in between."""
    notice = load_notice(directory)
    return notice.at if notice is not None and notice.holds_backups else moment


def _recover(
    db_path: Path,
    backups: list[BackupInfo],
    cause: Cause,
    detail: str,
    now: datetime,
) -> RecoveryNotice:
    directory = db_path.parent
    deletions = _collect_deletions(db_path, backups)
    for candidate in backups:
        check = check_database_file(candidate.path)
        if check.status == "unreadable":
            # A locked or inaccessible copy may well be the good one: change nothing, try again.
            raise DatabaseUnavailableError(
                f"the backup {candidate.name} cannot be read right now ({check.detail}); "
                "nothing was changed"
            )
        if check.status != "ok" or check.migrations == 0:
            log.error("db.backup_invalid", backup=candidate.name)
            continue
        try:
            staged = _stage(db_path, candidate.path, now, deletions)
        except sqlite3.Error as exc:
            if is_damage(exc):
                log.error("db.backup_unusable", backup=candidate.name, error=str(exc))
                continue
            raise DatabaseUnavailableError(
                f"the database could not be recovered ({exc}); nothing was changed"
            ) from exc
        except BackupError as exc:
            raise DatabaseUnavailableError(
                f"the database could not be recovered ({exc}); nothing was changed"
            ) from exc
        folder = _resumed_folder(db_path) or _set_aside_folder(db_path, DAMAGED_DIR, now)
        notice = RecoveryNotice(
            at=now,
            cause=cause,
            outcome="in_progress",
            detail=detail,
            restored_from=candidate.name,
            restored_backup_at=candidate.created_at,
            set_aside=str(folder),
        )
        try:
            save_notice(directory, notice)
            _save_log_file(directory, deletions)
            if not _move_aside(db_path, folder):
                notice = notice.model_copy(update={"set_aside": ""})
            os.replace(staged, db_path)
        except OSError:
            # The notice says "in progress": the next start finishes the job.
            discard_staging(db_path)
            raise
        notice = notice.model_copy(update={"outcome": "restored"})
        save_notice(directory, notice)
        log.error(
            "db.restored_from_backup",
            cause=cause,
            backup=candidate.name,
            set_aside=notice.set_aside,
        )
        return notice
    folder = _resumed_folder(db_path) or _set_aside_folder(db_path, DAMAGED_DIR, now)
    notice = RecoveryNotice(
        at=_loss_began(directory, now),
        cause=cause,
        outcome="in_progress",
        detail=detail,
        set_aside=str(folder),
    )
    save_notice(directory, notice)
    if not _move_aside(db_path, folder):
        notice = notice.model_copy(update={"set_aside": ""})
    notice = notice.model_copy(update={"outcome": "started_empty"})
    save_notice(directory, notice)
    log.error("db.no_usable_backup", cause=cause, set_aside=notice.set_aside)
    return notice


def prepare_database(
    db_path: Path, backups_dir: Path, *, now: datetime | None = None
) -> RecoveryNotice | None:
    """Make sure `db_path` may be opened. Returns the notice that is on record, if any.

    Raises `DatabaseUnavailableError` - with every file left where it is - when the database
    cannot be read, or a recovery cannot be carried out (a full or read-only disk).
    """
    moment = now or datetime.now(UTC)
    notice = load_notice(db_path.parent)
    check = check_database_file(db_path)
    if check.status == "unreadable":
        log.error("db.unreadable", detail=check.detail)
        raise DatabaseUnavailableError(
            f"the database cannot be read right now ({check.detail}); nothing was changed"
        )
    backups = list_backups(backups_dir)
    interrupted = notice is not None and notice.outcome == "in_progress"
    try:
        if check.status == "ok":
            if not interrupted:
                discard_staging(db_path)  # left by a process that was killed mid-restore
            if check.migrations == 0 and backups:
                return _recover(db_path, backups, "empty", "no schema in the file", moment)
            if notice is not None and notice.outcome == "in_progress":
                outcome: Outcome = "restored" if notice.restored_from else "started_empty"
                notice = notice.model_copy(update={"outcome": outcome})
                save_notice(db_path.parent, notice)
            return notice
        if check.status == "missing":
            if notice is not None and interrupted:
                return _recover(db_path, backups, notice.cause, notice.detail, moment)
            if not backups:
                return notice  # a first start
            folder = _set_aside_folder(db_path, DAMAGED_DIR, moment)
            # A write-ahead log without its database: SQLite would delete it next to a new one.
            kept = _move_aside(db_path, folder)
            earlier = notice if notice is not None and notice.holds_backups else None
            notice = RecoveryNotice(
                at=_loss_began(db_path.parent, moment),
                cause="missing",
                outcome="database_missing",
                set_aside=str(folder) if kept else (earlier.set_aside if earlier else ""),
            )
            save_notice(db_path.parent, notice)
            log.error("db.missing_with_backups", backups=len(backups))
            return notice
        log.error("db.damaged", status=check.status, detail=check.detail)
        cause: Cause = "empty" if check.status == "empty" else "corrupt"
        return _recover(db_path, backups, cause, check.detail, moment)
    except OSError as exc:
        log.error("db.recovery_failed", error=f"{type(exc).__name__}: {exc}")
        raise DatabaseUnavailableError(
            f"the database could not be recovered ({type(exc).__name__}: {exc})"
        ) from exc


def restore_backup(
    db_path: Path, backups_dir: Path, backup: Path, *, now: datetime | None = None
) -> RecoveryNotice:
    """Put `backup` in place of the database, on the user's request. Nox must not be running.

    Nothing is overwritten without a safeguard: a healthy database is backed up first (a
    `pre-restore` backup, which rotates like every other), a damaged one is set aside and kept.
    """
    moment = now or datetime.now(UTC)
    if not is_valid_backup(backup):
        raise BackupError(f"{backup.name} is not a usable backup")
    current = check_database_file(db_path)
    if current.status == "unreadable":
        raise BackupError(f"the current database cannot be read: {current.detail}")
    if current.status == "ok" and database_in_use(db_path):
        raise BackupError("the database is in use - stop Nox first")
    try:
        deletions = _collect_deletions(db_path, list_backups(backups_dir))
        staged = _stage(db_path, backup, moment, deletions)
        _save_log_file(db_path.parent, deletions)
        if current.status == "ok":
            create_backup(db_path, backups_dir, "pre-restore", now=moment)
        folder = _set_aside_folder(
            db_path, _REPLACED_DIR if current.status == "ok" else DAMAGED_DIR, moment
        )
        try:
            kept = _move_aside(db_path, folder)
            os.replace(staged, db_path)
        except OSError:
            try:
                _move_back(folder, db_path)
            except OSError:
                # The database is not in its place: say so on disk, so that the next start
                # finishes the job from the newest backup (made just above).
                save_notice(
                    db_path.parent,
                    RecoveryNotice(
                        at=moment,
                        cause="requested",
                        outcome="in_progress",
                        restored_from=backup.name,
                        set_aside=str(folder),
                    ),
                )
            raise
    except (sqlite3.Error, OSError) as exc:
        discard_staging(db_path)
        raise BackupError(f"restore failed: {type(exc).__name__}: {exc}") from exc
    except BackupError:
        discard_staging(db_path)
        raise
    if kept and current.status == "ok":
        # The verified pre-restore backup holds this data and expires like any backup; a
        # second copy would never expire.
        try:
            for file in folder.iterdir():
                file.unlink()
            folder.rmdir()
            kept = False
        except OSError as exc:
            log.error("db.replaced_not_removed", error=f"{type(exc).__name__}: {exc}")
    created = next(
        (info.created_at for info in list_backups(backups_dir) if info.name == backup.name), None
    )
    notice = RecoveryNotice(
        at=moment,
        cause="requested",
        outcome="restored_by_user",
        restored_from=backup.name,
        restored_backup_at=created,
        set_aside=str(folder) if kept else "",
        acknowledged_at=moment,
    )
    save_notice(db_path.parent, notice)
    return notice
