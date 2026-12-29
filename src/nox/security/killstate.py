"""The stop, written down, so that a restart does not lift it.

Two records say whether the kill switch is engaged: a small file in the data folder, and the audit
log (`kill_switch.kept*` / `kill_switch.released`). Stopped if either says so, and the stricter
flags win; so neither a lost file nor an outdated "released" one lifts a stop. A file that cannot
be read or parsed and a log that cannot be asked count as a security stop (PIN where one is set).
A stop that could not be written leaves a marker saying which kind it was. Only the core's resume
releases.

A stop goes into the file first and into the log afterwards, so it never waits for the database; a
release goes into the log first. A stored stop is never deleted.
"""

from __future__ import annotations

import contextlib
import os
import stat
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
#: What the marker says about the stop it stands for, weakest first. Anything else is "secure".
_KINDS = ("user", "secure", "panic")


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


def _kind(record: KillRecord) -> str:
    return "panic" if record.panic else "secure" if record.security_path else "user"


class KillStateStore:
    """`history` answers with the newest unreleased `kept` action of the audit log, or None;
    `note` queues such an entry (actor, action) and `settle` blocks until the queue is written.
    The supervisor has none of them."""

    def __init__(
        self,
        path: Path,
        *,
        history: Callable[[], str | None] | None = None,
        note: Callable[[str, str], None] | None = None,
        settle: Callable[[], object] | None = None,
    ) -> None:
        self.path = path
        #: Says "stopped" when a stop could not be written to the file.
        self.marker = path.with_suffix(".stop")
        self._history = history
        self._note = note
        self._settle = settle

    def load(self) -> KillRecord | None:
        """What holds, or None when there never was a stop to keep. Never raises."""
        record = self._read()
        marked = self._marked()
        if marked is not None:
            held = record if record is not None and record.engaged else None
            panic = marked == "panic" or (held is not None and held.panic)
            record = KillRecord(
                engaged=True,
                origin="unwritten-state",
                reason="a stop could not be written",
                security_path=panic
                or marked != "user"
                or (held is not None and held.security_path),
                panic=panic,
            )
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

    def _marked(self) -> str | None:
        """The kind of stop the marker stands for, or None without a marker."""
        try:
            kind = self.marker.read_text(encoding="ascii")
        except FileNotFoundError:
            return None
        except (OSError, UnicodeDecodeError):
            return "secure"
        return kind if kind in _KINDS else "secure"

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
            self.log_release(actor)
            self.settle()
            self.write_release()
            return
        try:
            self._replace(record)
        finally:
            self._log_entry(record, actor)
        self._unmark()

    def log_release(self, by: str) -> None:
        """A release, step one: queue its log entry. `settle` and `write_release` follow."""
        self._log_entry(KillRecord(engaged=False), by or "system")

    def settle(self) -> None:
        """Block until the log has what was queued - never call this on the event loop."""
        if self._settle is None:
            return
        try:
            self._settle()
        except Exception as exc:  # noqa: BLE001 - then the log says "stopped", which holds
            log.error("security.kill_state_not_logged", error=type(exc).__name__)

    def write_release(self) -> None:
        self._replace(KillRecord(engaged=False))
        self._unmark()

    def _unmark(self) -> None:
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
                    self._mark_unwritten(record)
                raise

    def _mark_unwritten(self, record: KillRecord) -> None:
        """A stop that is not in the file: the marker says it. Without a marker the file is damaged
        where it lies (which reads as a security stop), unless it already holds one."""
        kind = max(_kind(record), self._marked() or "user", key=_KINDS.index)
        try:
            self.marker.write_text(kind, encoding="ascii")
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
            # Windows refuses to replace a read-only file, which would leave a release unwritable.
            with contextlib.suppress(OSError):
                os.chmod(self.path, stat.S_IREAD | stat.S_IWRITE)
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
