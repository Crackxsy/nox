"""`nox backup` and `nox restore`: the database backups from a terminal.

The commands work on the files directly, with or without a running Nox - except restoring, which
needs Nox stopped. Output goes through `say`, questions through `confirm`, so tests need no
console.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from nox.core.config import NoxConfig
from nox.data.backup import (
    BackupError,
    BackupInfo,
    archive_of,
    is_valid_backup,
    list_archives,
    purge_backups,
)
from nox.data.backup_files import extract_files, is_complete, read_summary, sources_for
from nox.data.backup_service import MIN_KEPT, BackupManager
from nox.data.recovery import (
    DAMAGED_DIR,
    NOTICE_FILE,
    acknowledge,
    discard_staging,
    purge_set_aside,
    restore_backup,
)

__all__ = [
    "SET_ASIDE_FOLDERS",
    "acknowledge_notice",
    "create_now",
    "manager_for",
    "purge",
    "restore",
    "show_list",
    "show_status",
    "unpack_files",
]

Say = Callable[[str], None]
Confirm = Callable[[str], bool]

#: Folders next to the database that hold databases Nox moved out of the way.
SET_ASIDE_FOLDERS = (DAMAGED_DIR, "replaced")


def manager_for(config: NoxConfig) -> BackupManager:
    return BackupManager(
        Path(config.paths.database_dir) / "nox.db",
        Path(config.paths.backups_dir),
        config.backup,
        files=sources_for(config),
    )


def _line(info: BackupInfo) -> str:
    when = info.created_at.astimezone().strftime("%Y-%m-%d %H:%M")
    return f"{info.name}  {when}  {info.kind}  {info.size / 1_000_000:.1f} MB  {_holds(info)}"


def _holds(info: BackupInfo) -> str:
    summary = read_summary(archive_of(info.path))
    if summary is None:
        return "database only"
    missing = f", {summary.skipped} left out" if summary.skipped else ""
    return f"+ {summary.files} files{missing}"


def create_now(manager: BackupManager, say: Say) -> int:
    try:
        info = manager.create("manual")
    except BackupError as exc:
        say(f"No backup: {exc}")
        return 1
    say(f"Backup made: {info.path}")
    say(f"Holds: {_holds(info)}")
    return 0


def _kept_archives(manager: BackupManager) -> list[Path]:
    """Zips whose database copy has rotated away."""
    paired = {archive_of(info.path) for info in manager.backups()}
    return [zip_ for zip_ in list_archives(manager.backups_dir) if zip_ not in paired]


def show_list(manager: BackupManager, say: Say) -> int:
    backups = manager.backups()
    kept = _kept_archives(manager)
    if not backups and not kept:
        say(f"No backups in {manager.backups_dir}")
        return 0
    for info in backups:
        say(_line(info))
    for zip_ in kept:
        say(f"{zip_.name}  notes and settings only, no database copy")
    return 0


def _pick_archive(manager: BackupManager, name: str) -> Path:
    """`latest` is the newest complete zip, or the newest one when none is complete. A name is
    that of the database copy or of the zip."""
    archives = list_archives(manager.backups_dir)
    if name == "latest":
        if not archives:
            raise BackupError("there is no backup with notes and settings")
        return next((zip_ for zip_ in archives if is_complete(zip_)), archives[0])
    for zip_ in archives:
        if name in (zip_.name, zip_.name.removesuffix(".files.zip") + ".db"):
            return zip_
    raise BackupError(f"there are no notes and settings for {name!r} (see: nox backup list)")


def unpack_files(manager: BackupManager, name: str, target: Path, *, say: Say) -> int:
    """Unpack the notes and settings of a backup into a new folder; the user's own stay as they
    are."""
    try:
        archive = _pick_archive(manager, name)
        count = extract_files(archive, target)
    except BackupError as exc:
        say(f"Not unpacked: {exc}")
        return 1
    say(f"Unpacked {count} files from {archive.name} into {target}")
    say("Copy back what you need. This folder is not rotated or purged: delete it afterwards.")
    return 0


def _set_aside(manager: BackupManager) -> list[Path]:
    found: list[Path] = []
    for name in SET_ASIDE_FOLDERS:
        folder = manager.db_path.parent / name
        if folder.is_dir():
            found.extend(sorted(entry for entry in folder.iterdir() if entry.is_dir()))
    return found


def _expiry(manager: BackupManager) -> str:
    """Which copies stay past the age limit, in words."""
    policy = manager.policy
    if not policy.enabled:
        return "the newest one too"
    return f"the newest {min(MIN_KEPT, policy.keep_count)} automatic ones stay"


def show_status(manager: BackupManager, say: Say) -> int:
    policy = manager.policy
    say(f"Backup folder: {manager.backups_dir}")
    say(
        f"Automatic: {'on' if policy.enabled else 'off'}, every {policy.interval_hours} h, "
        f"at most {policy.keep_count} kept, deleted after {policy.max_age_days} days "
        f"({_expiry(manager)})"
    )
    backups = manager.backups()
    say(f"Backups: {len(backups)}" + (f", newest {_line(backups[0])}" if backups else ""))
    expired = manager.kept_past_age()
    if expired is not None:
        say(
            f"Kept past {policy.max_age_days} days: {expired.name} - the last complete notes and "
            "settings, until a newer zip holds the vault again"
        )
    if manager.unreadable():
        say(
            f"{NOTICE_FILE} cannot be read: no backups and no rotation until "
            "nox backup acknowledge (the file is kept aside)"
        )
    notice = manager.notice()
    if notice is not None:
        when = notice.at.astimezone().strftime("%Y-%m-%d %H:%M")
        seen = "unread" if notice.pending else "acknowledged"
        say(f"Last recovery ({seen}): {when}, database {notice.cause} -> {notice.outcome}")
        if notice.restored_from:
            say(f"  restored from {notice.restored_from}")
        if notice.set_aside:
            say(f"  the previous files are kept in {notice.set_aside}")
        if notice.pending:
            say("  read it? then: nox backup acknowledge")
    for folder in _set_aside(manager):
        say(f"Kept, never deleted automatically: {folder}")
    return 0


def acknowledge_notice(manager: BackupManager, say: Say) -> int:
    try:
        done = acknowledge(manager.db_path.parent)
    except OSError as exc:
        say(f"Not acknowledged: {type(exc).__name__}: {exc}")
        return 1
    say("Acknowledged." if done else "There is no unread notice.")
    return 0


def _pick(manager: BackupManager, name: str) -> BackupInfo:
    backups = manager.backups()
    if name == "latest":
        # Not the copy a restore itself made of the data it replaced.
        notice = manager.notice()
        # While the database is an empty stand-in, nothing made since then is "the latest".
        before = notice.at if notice is not None and notice.holds_backups else None
        for info in backups:
            if before is not None and info.created_at >= before:
                continue
            if info.kind != "pre-restore" and is_valid_backup(info.path):
                return info
        raise BackupError("there is no usable backup")
    for info in backups:
        if info.name == name:
            return info
    raise BackupError(f"there is no backup called {name!r} (see: nox backup list)")


def restore(
    manager: BackupManager, name: str, *, say: Say, confirm: Confirm, assume_yes: bool = False
) -> int:
    try:
        info = _pick(manager, name)
        say(_line(info))
        say(
            "Restoring replaces the database with this copy. What came after it is not in it; "
            "the current database is backed up first. Paired devices, nodes and recording "
            "consents have to be set up again. Notes and settings stay as they are "
            "(nox backup files unpacks them). Stop Nox before you go on."
        )
        if not assume_yes and not confirm("Restore this backup?"):
            say("Nothing was changed.")
            return 1
        notice = restore_backup(manager.db_path, manager.backups_dir, info.path)
    except BackupError as exc:
        say(f"Not restored: {exc}")
        return 1
    say(f"Restored from {info.name}. Start Nox again.")
    if notice.set_aside:
        say(f"The previous, damaged files are kept in {notice.set_aside}")
    return 0


def purge(
    manager: BackupManager,
    *,
    damaged: bool,
    say: Say,
    confirm: Confirm,
    assume_yes: bool = False,
) -> int:
    """Delete every backup - the part of "forget everything" the data folder alone may miss."""
    count = len(manager.backups())
    kept = _set_aside(manager)
    what = f"Delete all {count} backups in {manager.backups_dir}"
    if damaged and kept:
        what += f" and the {len(kept)} set-aside databases"
    if not assume_yes and not confirm(f"{what}? This cannot be undone."):
        say("Nothing was changed.")
        return 1
    try:
        removed = purge_backups(manager.backups_dir)
        discard_staging(manager.db_path)  # a copy an interrupted restore left behind
        if damaged:
            purge_set_aside(manager.db_path)
    except OSError as exc:
        say(f"Not everything was deleted: {type(exc).__name__}: {exc}")
        return 1
    say(f"Deleted {removed} backup files.")
    if kept and not damaged:
        say(f"{len(kept)} set-aside databases are still there; --damaged deletes them too.")
    elif kept:
        say(f"Deleted {len(kept)} set-aside databases.")
    if manager.policy.enabled:
        say("While Nox runs, new backups of the current database follow.")
    return 0
