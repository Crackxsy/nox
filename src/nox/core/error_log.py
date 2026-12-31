"""The small error log: what went wrong, kept across restarts and power cuts.

Every Nox process writes its errors a second time into `<name>.errors.log` next to its log, a
file of a fixed small size with one older copy - on a Nox-OS box the system journal is in memory
only. `recent_errors` reads them back for the dashboard, and hands on codes only: the time, the
level, the module, the event's name and the kind of exception. No message text leaves the file.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

__all__ = ["BACKUPS", "MAX_BYTES", "ErrorEntry", "errors_filename", "recent_errors"]

_SUFFIX = ".errors.log"
#: Per process: this much, plus one older file of the same size.
MAX_BYTES = 128 * 1024
BACKUPS = 1

#: A name Nox chose itself ("orchestrator.turn_failed") or a module ("nox.core.health").
_DOTTED = re.compile(r"[a-z0-9_]+(?:\.[a-z0-9_]+)+")
#: The exception class in front of `"ValueError: ..."`; a free word is not one.
_EXCEPTION = re.compile(r"([A-Za-z_][A-Za-z0-9_]{0,60}(?:Error|Exception|Timeout|Exit))(?::|$)")


@dataclass(frozen=True)
class ErrorEntry:
    ts: str
    level: str
    source: str
    event: str
    error_type: str


def errors_filename(log_filename: str) -> str:
    return Path(log_filename).stem + _SUFFIX


def _dotted(value: object) -> str:
    # The length first: an overlong value is dropped whole, never cut and passed on.
    if isinstance(value, str) and len(value) <= 120 and _DOTTED.fullmatch(value):
        return value
    return ""


def _entry(line: str) -> ErrorEntry | None:
    try:
        record = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(record, dict):
        return None
    ts, level = record.get("timestamp"), record.get("level")
    if not isinstance(ts, str) or level not in ("error", "critical"):
        return None
    error = record.get("error")
    found = _EXCEPTION.match(error) if isinstance(error, str) else None
    return ErrorEntry(
        ts=ts[:40],
        level=str(level),
        source=_dotted(record.get("logger")),
        event=_dotted(record.get("event")),
        error_type=found[1] if found else "",
    )


def recent_errors(logs_dir: Path, limit: int = 50) -> list[ErrorEntry]:
    """The newest errors of every process, newest first. A file that cannot be read is skipped."""
    entries: list[ErrorEntry] = []
    for path in logs_dir.glob(f"*{_SUFFIX}*"):
        try:
            with path.open("rb") as handle:
                data = handle.read(2 * MAX_BYTES)
        except OSError:
            continue
        for line in data.decode("utf-8", errors="replace").splitlines():
            if (entry := _entry(line)) is not None:
                entries.append(entry)
    entries.sort(key=lambda e: e.ts, reverse=True)
    return entries[:limit]
