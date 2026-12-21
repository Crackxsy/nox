"""The running side of database backups: the rotation policy, the periodic backup and its health.

`BackupManager` knows one installation's database and backup folder. `BackupScheduler` asks it on
a timer whether a backup is due; the copy itself runs in a worker thread, so the event loop - and
the heartbeat on it - never waits for it.

Rotation is also the retention promise: a backup older than `backup.max_age_days` is deleted
(the newest one always stays), so something you deleted is gone from the backups after that many
days at the latest, as long as Nox runs with automatic backups on.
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
from nox.core.logging import get_logger
from nox.data.backup import (
    BackupError,
    BackupInfo,
    BackupKind,
    BackupProblem,
    create_backup,
    list_backups,
    prune_backups,
)
from nox.data.recovery import RecoveryNotice, load_notice

__all__ = ["BACKUP_COMPONENT", "BackupManager", "BackupScheduler"]

log = get_logger(__name__)

BACKUP_COMPONENT = "data.backup"
#: The first look after a start: late enough that it does not compete with the boot.
INITIAL_DELAY_S = 60.0
#: How often the scheduler looks. Short against the interval, so a PC that slept catches up soon.
CHECK_EVERY_S = 900.0

Clock = Callable[[], datetime]

_FAILED_REASONS: dict[BackupProblem, str] = {
    "no_space": "the last backup failed: not enough space; see the log",
    "not_private": "the last backup failed: it could not be made readable by this account only",
    "failed": "the last backup failed; see the log",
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
    ) -> None:
        self.db_path = db_path
        self.backups_dir = backups_dir
        self.policy = policy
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

    def create(self, kind: BackupKind) -> BackupInfo:
        """Make a verified backup, then rotate. Rotation only ever follows a good new copy."""
        with self._lock:
            if self.held():
                raise BackupError(
                    "the database is an empty stand-in after a recovery; restore a backup "
                    "(nox backup restore latest) or acknowledge the notice first"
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
            self._rotate()
            return info

    def rotate(self) -> list[Path]:
        with self._lock:
            return self._rotate()

    def _rotate(self) -> list[Path]:
        if self.held():
            return []
        try:
            removed = prune_backups(
                self.backups_dir,
                keep_count=self.policy.keep_count,
                max_age=timedelta(days=self.policy.max_age_days),
                now=self._clock(),
                protect=self._protected(),
            )
        except OSError as exc:
            self.last_error = f"rotation failed: {type(exc).__name__}"
            log.error("backup.rotation_failed", error=f"{type(exc).__name__}: {exc}")
            return []
        if removed:
            log.info("backup.rotated", removed=len(removed))
        return removed

    def _protected(self) -> set[Path]:
        """While a recovery notice is unread, the newest backup from before it keeps its place:
        backups of a fresh, empty database must not push the last good one out by number."""
        notice = self.notice()
        if notice is None or not notice.pending:
            return set()
        before = [info for info in self.backups() if info.created_at < notice.at]
        return {before[0].path} if before else set()

    def due(self) -> bool:
        if not self.policy.enabled or not self.db_path.is_file() or self.held():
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
            self.rotate()

    def status(self) -> tuple[HealthStatus, str]:
        """For the health page, which needs no authentication: no paths, no file names."""
        notice = self.notice()
        if notice is not None and notice.pending:
            kind = "safe mode, fresh database" if notice.restricted else "restored from a backup"
            return (
                HealthStatus.LIMITED,
                f"database {notice.cause} on {notice.at:%Y-%m-%d}: {kind}; see nox backup status",
            )
        if self.last_error:
            return HealthStatus.LIMITED, _FAILED_REASONS[self.last_problem or "failed"]
        if not self.policy.enabled:
            return HealthStatus.LIMITED, "automatic backups are off"
        backups = self.backups()
        if not backups:
            return HealthStatus.AVAILABLE, "no backup yet; the first one follows shortly"
        age = self._clock() - backups[0].created_at
        hours = max(0, int(age.total_seconds() // 3600))
        reason = f"last backup {hours} h ago, {len(backups)} kept"
        if age > timedelta(hours=3 * self.policy.interval_hours):
            return HealthStatus.LIMITED, reason
        return HealthStatus.AVAILABLE, reason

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
