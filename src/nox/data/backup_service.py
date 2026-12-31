"""The running side of database backups: the rotation policy, the periodic backup and its health.

`BackupManager` knows one installation's database and backup folder. `BackupScheduler` asks it on
a timer whether a backup is due; the copy itself runs in a worker thread, so the event loop - and
the heartbeat on it - never waits for it.

Rotation is also the retention promise: a backup older than `backup.max_age_days` is deleted, so
something you deleted leaves the backups after that many days of Nox running. With automatic
backups on, the newest one and the newest `MIN_KEPT` Nox made by itself stay however old they are -
after a long pause there is more than one state to go back to - and make way as new ones follow.
With automatic backups off nothing follows, so every copy Nox made expires, the newest too.
The newest one the person made themselves always stays, until they delete it.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from nox.core.config import BackupConfig
from nox.core.events import HealthStatus
from nox.core.health import Check
from nox.core.health_reasons import OK, note_detail
from nox.core.logging import get_logger
from nox.data.backup import (
    BackupError,
    BackupInfo,
    BackupKind,
    BackupProblem,
    archive_created,
    archive_of,
    create_backup,
    list_archives,
    list_backups,
    prune_backups,
    purge_backups,
)
from nox.data.backup_files import (
    FileSources,
    archive_files,
    is_complete,
    read_summary,
)
from nox.data.recovery import (
    RecoveryNotice,
    discard_staging,
    load_notice,
    notice_unreadable,
    purge_set_aside,
    remember_deletions,
)

__all__ = ["BACKUP_COMPONENT", "MIN_KEPT", "BackupManager", "BackupScheduler"]

log = get_logger(__name__)

BACKUP_COMPONENT = "data.backup"
#: Automatic copies that stay past their age while automatic backups are on (at most `keep_count`).
MIN_KEPT = 3
#: The first look after a start: late enough that it does not compete with the boot.
INITIAL_DELAY_S = 60.0
#: How often the scheduler looks. Short against the interval, so a PC that slept catches up soon.
CHECK_EVERY_S = 900.0

Clock = Callable[[], datetime]

_FAILED_REASONS: dict[BackupProblem, str] = {
    "no_space": "backup_no_space",
    "not_private": "backup_not_private",
    "failed": "backup_failed",
}


def _utcnow() -> datetime:
    return datetime.now(UTC)


class BackupManager:
    def __init__(
        self,
        db_path: Path,
        backups_dir: Path,
        policy: BackupConfig,
        *,
        clock: Clock = _utcnow,
        files: FileSources | None = None,
    ) -> None:
        self.db_path = db_path
        self.backups_dir = backups_dir
        self.policy = policy
        #: The notes and settings to copy next to the database, if any.
        self.files = files
        self._clock = clock
        #: One backup or rotation at a time, whoever asks.
        self._lock = threading.Lock()
        #: Empty, or why the last attempt failed (for the log).
        self.last_error = ""
        #: Why the last attempt failed, in words fit for the health page.
        self.last_problem: BackupProblem | None = None

    def notice(self) -> RecoveryNotice | None:
        return load_notice(self.db_path.parent)

    def backups(self) -> list[BackupInfo]:
        return list_backups(self.backups_dir)

    def held(self) -> bool:
        """No backup and no rotation while a restricted recovery is open (`holds_backups`)."""
        notice = self.notice()
        return notice is not None and notice.holds_backups

    def unreadable(self) -> bool:
        """The notice cannot be read, so whether the database is a stand-in is unknown: no
        backup and no rotation - only the extra copy before an update, which displaces nothing."""
        return notice_unreadable(self.db_path.parent)

    def create(self, kind: BackupKind) -> BackupInfo:
        """Make a verified backup, then rotate. Rotation only ever follows a good new copy."""
        with self._lock:
            if self.held():
                raise BackupError(
                    "the database is an empty stand-in after a recovery; restore a backup "
                    "(nox backup restore latest) or acknowledge the notice first"
                )
            if kind != "pre-migration" and self.unreadable():
                raise BackupError(
                    "recovery.json cannot be read, so backups rest; see nox backup status, then "
                    "nox backup acknowledge"
                )
            try:
                info = create_backup(self.db_path, self.backups_dir, kind, now=self._clock())
            except BackupError as exc:
                self.last_error = str(exc)
                self.last_problem = exc.problem
                log.error("backup.failed", kind=kind, problem=exc.problem, error=str(exc))
                raise
            self.last_error = ""
            self.last_problem = None
            log.info("backup.created", kind=kind, backup=info.name, bytes=info.size)
            self._copy_files(info)
            if not self.unreadable():
                self._rotate()
                # Not before an update: a failed one leaves the database exactly as it was.
                if kind != "pre-migration":
                    self._note_deletions()
            return info

    def _note_deletions(self) -> None:
        """So that a restore does not bring back what was deleted (`remember_deletions`)."""
        if not self.held() and not self.unreadable():
            remember_deletions(self.db_path, self.backups())

    def _includes_files(self) -> bool:
        return self.files is not None and self.policy.include_files

    def _copy_files(self, info: BackupInfo) -> None:
        """The zip of notes and settings. Its failure never costs the database copy - nor the
        start before an update; `status` reports the newest copy without one."""
        if self.files is None or not self.policy.include_files:
            return
        try:
            archive_files(
                self.files,
                archive_of(info.path),
                max_bytes=self.policy.files_max_mb * 1024 * 1024,
            )
        except BackupError as exc:
            log.error("backup.files_failed", problem=exc.problem, error=str(exc))

    def rotate(self) -> list[Path]:
        with self._lock:
            return self._rotate()

    def purge(self) -> int:
        """Delete every backup and every database set aside, on the user's request. Returns how
        many files went. Refused while the copies are held: they are then the only good ones."""
        with self._lock:
            if self.held() or self.unreadable():
                raise BackupError("the backups are held until the recovery notice is read")
            try:
                removed = purge_backups(self.backups_dir)
                removed += purge_set_aside(self.db_path)
                discard_staging(self.db_path)  # a copy an interrupted restore left behind
            except OSError as exc:
                log.error("backup.purge_failed", error=f"{type(exc).__name__}: {exc}")
                raise BackupError(f"not every backup was deleted: {type(exc).__name__}") from exc
            log.info("backup.purged", files=removed)
            return removed

    def _rotate(self) -> list[Path]:
        if self.held() or self.unreadable():
            return []
        complete: Path | None = None
        keep_expired = False
        try:
            complete = self._last_complete_archive()
            keep_expired = complete is not None and not self._newer_holds_vault(complete)
        except Exception as exc:  # noqa: BLE001 - the age limit holds whatever happens here
            self.last_error = f"choosing the kept copy failed: {type(exc).__name__}"
            log.error("backup.keep_choice_failed", error=f"{type(exc).__name__}: {exc}")
        try:
            removed = prune_backups(
                self.backups_dir,
                keep_count=self.policy.keep_count,
                max_age=timedelta(days=self.policy.max_age_days),
                now=self._clock(),
                protect=self._protected(),
                keep_archive=complete,
                keep_expired=keep_expired,
                min_keep=MIN_KEPT,
                expire_newest=not self.policy.enabled,
            )
        except OSError as exc:
            self.last_error = f"rotation failed: {type(exc).__name__}"
            log.error("backup.rotation_failed", error=f"{type(exc).__name__}: {exc}")
            return []
        if removed:
            log.info("backup.rotated", removed=len(removed))
        return removed

    def _last_complete_archive(self) -> Path | None:
        """The newest zip with nothing left out. With automatic backups off none is kept back:
        a zip then lives only as long as its database copy."""
        if not self._includes_files() or not self.policy.enabled:
            return None
        return next((zip_ for zip_ in list_archives(self.backups_dir) if is_complete(zip_)), None)

    def _newer_holds_vault(self, archive: Path) -> bool:
        """Whether a zip newer than `archive` has the vault in it, even with files left out."""
        since = archive_created(archive)
        for newer in list_archives(self.backups_dir):
            if archive_created(newer) > since:
                summary = read_summary(newer)
                if summary is not None and not summary.no_vault:
                    return True
        return False

    def kept_past_age(self) -> Path | None:
        """The last complete zip, when it is older than copies may be and stays all the same."""
        archive = self._last_complete_archive()
        if archive is None or self._newer_holds_vault(archive):
            return None
        age = self._clock() - archive_created(archive)
        newest = self.backups()[:1]
        if age <= timedelta(days=self.policy.max_age_days):
            return None
        if newest and archive_of(newest[0].path) == archive:  # stays as the newest copy anyway
            return None
        return archive

    def _protected(self) -> set[Path]:
        """While a recovery notice is unread, the newest backup from before it keeps its place:
        backups of a fresh, empty database must not push the last good one out by number."""
        notice = self.notice()
        if notice is None or not notice.pending:
            return set()
        before = [info for info in self.backups() if info.created_at < notice.at]
        return {before[0].path} if before else set()

    def due(self) -> bool:
        if not self.policy.enabled or not self.db_path.is_file():
            return False
        if self.held() or self.unreadable():
            return False
        backups = self.backups()
        if not backups:
            return True
        age = self._clock() - backups[0].created_at
        # A backup dated in the future (a clock that was wrong) must not stop all further ones.
        return age >= timedelta(hours=self.policy.interval_hours) or age < timedelta(0)

    def tick(self) -> None:
        """One scheduler step: a backup if one is due, otherwise only the rotation by age."""
        if self.due():
            with contextlib.suppress(BackupError):  # recorded in `last_error`, shown in health
                self.create("auto")
        else:
            with self._lock:
                self._rotate()
                self._note_deletions()

    def status(self) -> tuple[HealthStatus, str]:
        """For the health page, which needs no authentication: a fixed code
        (`nox.core.health_reasons`); what lies behind it goes to the local log, never a path."""
        if self.unreadable():
            detail = "recovery.json cannot be read: nox backup acknowledge"
            return HealthStatus.LIMITED, note_detail(BACKUP_COMPONENT, "backup_failed", detail)
        notice = self.notice()
        if notice is not None and notice.pending:
            code = "db_started_empty" if notice.restricted else "db_restored"
            detail = f"database {notice.cause} on {notice.at:%Y-%m-%d}"
            return HealthStatus.LIMITED, note_detail(BACKUP_COMPONENT, code, detail)
        if self.last_error:
            return HealthStatus.LIMITED, _FAILED_REASONS[self.last_problem or "failed"]
        if not self.policy.enabled:
            return HealthStatus.LIMITED, "backups_off"
        backups = self.backups()
        if not backups:
            return HealthStatus.AVAILABLE, "backup_pending"
        age = self._clock() - backups[0].created_at
        if age > timedelta(hours=3 * self.policy.interval_hours):
            hours = max(0, int(age.total_seconds() // 3600))
            detail = f"last backup {hours} h ago, {len(backups)} kept"
            return HealthStatus.LIMITED, note_detail(BACKUP_COMPONENT, "backup_overdue", detail)
        if self._includes_files():
            # A restore's own safety copy is of the database alone.
            newest = next((info for info in backups if info.kind != "pre-restore"), None)
            if newest is not None:
                summary = read_summary(archive_of(newest.path))
                if summary is None or summary.skipped:
                    return HealthStatus.LIMITED, "backup_files_incomplete"
        return HealthStatus.AVAILABLE, OK

    def health_check(self) -> Check:
        async def probe() -> tuple[HealthStatus, str]:
            return await asyncio.to_thread(self.status)

        return Check(BACKUP_COMPONENT, probe)


class BackupScheduler:
    """Runs `BackupManager.tick` periodically, in a worker thread."""

    def __init__(
        self,
        manager: BackupManager,
        *,
        initial_delay_s: float = INITIAL_DELAY_S,
        check_every_s: float = CHECK_EVERY_S,
    ) -> None:
        self._manager = manager
        self._initial_delay_s = initial_delay_s
        self._check_every_s = check_every_s
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="database-backup")

    async def stop(self) -> None:
        """End the timer. A copy already running in its thread finishes on its own connections."""
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _run(self) -> None:
        await asyncio.sleep(self._initial_delay_s)
        while True:
            try:
                await asyncio.to_thread(self._manager.tick)
            except Exception as exc:  # noqa: BLE001 - the timer must outlive one bad step
                log.error("backup.tick_failed", error=f"{type(exc).__name__}: {exc}")
            await asyncio.sleep(self._check_every_s)
