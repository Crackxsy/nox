"""`file.search`: files by name, date and content, inside the configured folders.

The boundary of `nox.files.roots` holds for every entry: a protected folder is not entered and a
protected file is not named. The answer holds paths, sizes and dates, never a line of a file, and
a file that looks sensitive is not searched inside, so that a search cannot be used to read what
`file.read` would first ask about. Time, entries and bytes are bounded; a search that reaches a
limit says that it is incomplete.
"""

from __future__ import annotations

import fnmatch
import os
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

from nox.core.logging import get_logger
from nox.files.documents import DocumentError, document_text, is_document
from nox.files.roots import Protection, off_limits
from nox.files.sensitive import looks_sensitive

log = get_logger(__name__)

__all__ = ["Query", "search"]

TIME_BUDGET_S = 10.0
MAX_ENTRIES = 200_000
#: Bytes of content read by one search, all files together.
MAX_CONTENT_BYTES = 256 * 1024 * 1024
MAX_RESULTS = 50


@dataclass(frozen=True, slots=True)
class Query:
    name: str = ""
    text: str = ""
    since: date | None = None
    until: date | None = None


def _named(name: str, wanted: str) -> bool:
    """A pattern when it has `*` or `?`, else every word somewhere in the name."""
    name, wanted = name.casefold(), wanted.casefold()
    if "*" in wanted or "?" in wanted:
        return fnmatch.fnmatchcase(name, wanted)
    return all(word in name for word in wanted.split())


def holds_text(path: Path, wanted: str, max_bytes: int) -> tuple[bool | None, int]:
    """Whether the file holds `wanted` (None: it looks sensitive and was not searched), and how
    many bytes that took."""
    try:
        if is_document(path):
            text, _ = document_text(path, max_bytes)
            head = text.encode("utf-8", errors="replace")
        else:
            with path.open("rb") as handle:
                head = handle.read(max_bytes)
            if b"\x00" in head[:8192]:
                return False, len(head)
            try:
                text = head.decode("utf-8")
            except UnicodeDecodeError:
                text = head.decode("cp1252", errors="replace")
    except (OSError, DocumentError):
        return False, 0
    except Exception as exc:  # noqa: BLE001 - one file never ends the search
        log.info("files.search_unreadable", error=type(exc).__name__)
        return False, 0
    if looks_sensitive(path, head):
        return None, len(head)
    return wanted.casefold() in text.casefold(), len(head)


def search(
    folders: list[Path],
    query: Query,
    *,
    protection: Protection,
    max_read_bytes: int,
    cancelled: threading.Event,
) -> dict[str, Any]:
    deadline = time.monotonic() + TIME_BUDGET_S
    found: list[tuple[float, str, int]] = []
    pending = [str(folder) for folder in folders]
    seen_folders: set[str] = set()
    entries_seen = bytes_read = sensitive = 0
    incomplete = False

    while pending and not incomplete:
        folder = pending.pop()
        if folder in seen_folders:  # one configured folder inside another
            continue
        seen_folders.add(folder)
        try:
            with os.scandir(folder) as listing:
                entries = list(listing)
        except OSError:
            continue
        for entry in entries:
            entries_seen += 1
            over = entries_seen > MAX_ENTRIES or bytes_read > MAX_CONTENT_BYTES
            if cancelled.is_set() or over or time.monotonic() > deadline:
                incomplete = True
                break
            path = Path(entry.path)
            try:
                if entry.is_dir(follow_symlinks=False):
                    if not os.path.isjunction(entry.path) and off_limits(path, protection) is None:
                        pending.append(entry.path)
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue  # a link leads where the boundary has not looked
                if query.name and not _named(entry.name, query.name):
                    continue
                info = entry.stat(follow_symlinks=False)
                changed = datetime.fromtimestamp(info.st_mtime).date()
            except (OSError, ValueError, OverflowError):
                continue
            if query.since and changed < query.since or query.until and changed > query.until:
                continue
            if off_limits(path, protection) is not None:
                continue
            if query.text:
                holds, size = holds_text(path, query.text, max_read_bytes)
                bytes_read += size
                if holds is None:
                    sensitive += 1
                if not holds:
                    continue
            found.append((info.st_mtime, entry.path, info.st_size))

    found.sort(key=lambda row: (-row[0], row[1]))
    return {
        "ok": True,
        "files": [
            {
                "path": path,
                "bytes": size,
                "modified": datetime.fromtimestamp(stamp).isoformat(timespec="seconds"),
            }
            for stamp, path, size in found[:MAX_RESULTS]
        ],
        "total": len(found),
        "incomplete": incomplete,
        "sensitive_skipped": sensitive,
    }
