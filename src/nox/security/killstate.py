"""The stop, written down, so that a restart does not lift it.

One small file in the data folder says whether the kill switch is engaged. Only the owner's resume
writes "released". Everything that cannot be told counts as engaged: a file that cannot be read or
parsed, and a missing file when the audit log says a stop was never released. Such a stop takes the
security path, so leaving it needs the PIN where one is set.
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
    """`history` answers, for a missing file, whether a stop was engaged and never released."""

    def __init__(self, path: Path, *, history: Callable[[], bool] | None = None) -> None:
        self.path = path
        self._history = history

    def load(self) -> KillRecord | None:
        """The record, or None when there never was a stop to keep. Never raises."""
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return self._from_history()
        except (OSError, UnicodeDecodeError) as exc:
            log.error("security.kill_state_unreadable", error=type(exc).__name__)
            return _closed("unreadable-state", "the stored stop cannot be read")
        try:
            return KillRecord.model_validate_json(text)
        except ValidationError:
            log.error("security.kill_state_damaged")
            return _closed("unreadable-state", "the stored stop is damaged")

    def _from_history(self) -> KillRecord | None:
        if self._history is None:
            return None
        try:
            stopped = self._history()
        except Exception as exc:  # noqa: BLE001 - a history that cannot be asked is a stop
            log.error("security.kill_history_unreadable", error=type(exc).__name__)
            stopped = True
        return _closed("missing-state", "the stored stop is gone") if stopped else None

    def save(self, record: KillRecord) -> None:
        """Atomically. When it cannot be written, the outdated file is removed (a missing file is
        judged by the history, an old "released" would be believed) and `OSError` is raised."""
        for attempt in range(_ATTEMPTS):
            try:
                self._write(record)
                return
            except OSError:
                if attempt + 1 < _ATTEMPTS:
                    time.sleep(0.02)
                    continue
                with contextlib.suppress(OSError):
                    self.path.unlink()
                raise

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

    # ---- for the supervisor, which stops and resumes a core it cannot ask ------------------------

    def keep(self, origin: str, reason: str, *, security_path: bool) -> None:
        """Write an engagement without weakening one that is already kept."""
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

    def release_user_stop(self) -> bool:
        """Release a stop that needs no PIN. A security stop or panic stays: False."""
        record = self.load()
        if record is None or not record.engaged or record.security_path or record.panic:
            return False
        self.save(KillRecord(engaged=False))
        return True
