"""The stop, written down, so that a restart does not lift it.

Two records say whether the kill switch is engaged: a small file in the data folder, and the audit
log (`kill_switch.kept*` / `kill_switch.released`). Stopped if either says so, and the stricter
flags win; so neither a lost file nor an outdated "released" one lifts a stop. A file that cannot
be read or parsed, a log that cannot be asked, and the marker left when a stop could not be written
all count as a security stop (PIN where one is set). Only the core's resume releases.

A stop goes into the file first and into the log afterwards, so it never waits for the database; a
release goes into the log first. A stored stop is never deleted.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

from nox.security._logging import get_logger
from nox.security.constants import (
    KILL_KEPT_ACTION,
    KILL_KEPT_PANIC_ACTION,
    KILL_KEPT_SECURE_ACTION,
    KILL_RELEASED_ACTION,
)

log = get_logger(__name__)

__all__ = ["KILL_STATE_FILE", "KillRecord", "KillStateStore"]

KILL_STATE_FILE = "kill_switch.json"
#: A virus scanner holding the file for a moment must not decide whether a stop is kept.
_ATTEMPTS = 3


class KillRecord(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)
    engaged: bool
    origin: str = ""
    reason: str = ""
    security_path: bool = False
    panic: bool = False
    engaged_at: str = ""


def _closed(origin: str, reason: str) -> KillRecord:
    return KillRecord(engaged=True, origin=origin, reason=reason, security_path=True)


class KillStateStore:
    """`history` answers with the newest unreleased `kept` action of the audit log, or None;
    `note` records such an entry (actor, action): a kept one without waiting, a release before it
    returns. The supervisor has neither."""

    def __init__(
        self,
        path: Path,
        *,
        history: Callable[[], str | None] | None = None,
        note: Callable[[str, str], None] | None = None,
    ) -> None:
        self.path = path
        #: Says "stopped" when a stop could not be written to the file.
        self.marker = path.with_suffix(".stop")
        self._history = history
        self._note = note

    def load(self) -> KillRecord | None:
        """What holds, or None when there never was a stop to keep. Never raises."""
        record = self._read()
        if self.marker.exists():
            panic = record is not None and record.panic
            record = _closed("unwritten-state", "a stop could not be written")
            record = record.model_copy(update={"panic": panic})
        kept = self._kept()
        if kept is None:
            return record
        if record is None or not record.engaged:
            return kept
        return record.model_copy(
            update={
                "security_path": record.security_path or kept.security_path,
                "panic": record.panic or kept.panic,
            }
        )

    def _read(self) -> KillRecord | None:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except (OSError, UnicodeDecodeError) as exc:
            log.error("security.kill_state_unreadable", error=type(exc).__name__)
            return _closed("unreadable-state", "the stored stop cannot be read")
        try:
            return KillRecord.model_validate_json(text)
        except ValidationError:
            log.error("security.kill_state_damaged")
            return _closed("unreadable-state", "the stored stop is damaged")

    def _kept(self) -> KillRecord | None:
        if self._history is None:
            return None
        try:
            action = self._history()
        except Exception as exc:  # noqa: BLE001 - a history that cannot be asked is a stop
            log.error("security.kill_history_unreadable", error=type(exc).__name__)
            return _closed("unreadable-history", "the audit log cannot be asked")
        if action is None:
            return None
        return KillRecord(
            engaged=True,
            origin="audit-log",
            reason="a stop in the audit log was never released",
            security_path=action != KILL_KEPT_ACTION,
            panic=action == KILL_KEPT_PANIC_ACTION,
        )

    def save(self, record: KillRecord, *, by: str = "") -> None:
        """Atomically, and logged: a stop file first, a release log first. Raises `OSError` when
        the file cannot be written."""
        actor = by or record.origin or "system"
        if not record.engaged:
            self._log_entry(record, actor)
        try:
            self._replace(record)
        finally:
            if record.engaged:
                self._log_entry(record, actor)
        with contextlib.suppress(OSError):
            self.marker.unlink(missing_ok=True)

    def _replace(self, record: KillRecord) -> None:
        for attempt in range(_ATTEMPTS):
            try:
                self._write(record)
                return
            except OSError:
                if attempt + 1 < _ATTEMPTS:
                    time.sleep(0.02)
                    continue
                if record.engaged:
                    self._mark_unwritten()
                raise

    def _mark_unwritten(self) -> None:
        """A stop that is not in the file: the marker says it. Without a marker the file is damaged
        where it lies (which reads as a security stop), unless it already holds one."""
        try:
            self.marker.touch()
        except OSError:
            held = self._read()
            if held is None or not (held.engaged and held.security_path):
                with contextlib.suppress(OSError):
                    self.path.write_bytes(b"a stop could not be written")

    def _log_entry(self, record: KillRecord, actor: str) -> None:
        if self._note is None:
            return
        if not record.engaged:
            action = KILL_RELEASED_ACTION
        elif record.panic:
            action = KILL_KEPT_PANIC_ACTION
        elif record.security_path:
            action = KILL_KEPT_SECURE_ACTION
        else:
            action = KILL_KEPT_ACTION
        try:
            self._note(actor, action)
        except Exception as exc:  # noqa: BLE001 - the file is still written
            log.error("security.kill_state_not_logged", error=type(exc).__name__)

    def _write(self, record: KillRecord) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=self.path.parent, prefix=".kill-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(record.model_dump_json())
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(name, self.path)
        finally:
            with contextlib.suppress(OSError):
                os.unlink(name)

    def keep(self, origin: str, reason: str, *, security_path: bool) -> None:
        """For the supervisor, whose core may hang: write an engagement without weakening one that
        is already kept. It never releases."""
        before = self.load()
        held = before if before is not None and before.engaged else None
        self.save(
            KillRecord(
                engaged=True,
                origin=origin,
                reason=reason[:200],
                security_path=security_path or (held is not None and held.security_path),
                panic=held is not None and held.panic,
                engaged_at=datetime.now(UTC).isoformat(),
            )
        )
