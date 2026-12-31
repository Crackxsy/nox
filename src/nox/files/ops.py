"""The file operations themselves: list, read, write, move, delete.

Every one takes its path through `resolve_inside` first, so no code path in this module touches a
file without the boundary having agreed to it. The I/O runs off the event loop, because a read from
a sleeping external drive takes seconds and the pet has to keep breathing.

Nothing is destroyed: a file that a write or a move replaces goes to the Recycle Bin first, and
where the bin cannot take it, nothing is replaced. A new version is written next to the old one and
swapped in, so a failure halfway leaves the old file as it was.

Three refusals are worth naming, because each one is a loss a model would otherwise cause casually:

* A write never overwrites unless the call says so. "Put this in notes.md" should not silently
  replace notes.md.
* A write never creates missing parent folders. A typo in a folder name would build a tree nobody
  asked for, in a place nobody looks.
* A read refuses a file that is not text. Feeding a JPEG into a prompt produces nonsense, costs a
  fortune and teaches the model nothing. Office documents are the exception: their text is taken
  out (`nox.files.documents`).
"""

from __future__ import annotations

import asyncio
import codecs
import errno
import filecmp
import os
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from nox.core.logging import get_logger
from nox.files.documents import DocumentError, document_text, is_document
from nox.files.recycle import RecycleError, to_recycle_bin
from nox.files.roots import OutsideRootsError, Protection, holds_protected, resolve_inside
from nox.files.sensitive import looks_sensitive

log = get_logger(__name__)

__all__ = ["delete", "list_dir", "move", "read_text", "write_text"]

#: How much of the head is inspected for the "is this text" question. A text file that starts with
#: 8 KB of text and hides a null byte at the end is a text file for our purposes.
SNIFF_BYTES = 8192


def _stamp(path: Path) -> str:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, tz=UTC).isoformat(timespec="seconds")
    except OSError:  # pragma: no cover - a file that vanished between listing and stat
        return ""


def _entry(path: Path) -> dict[str, Any]:
    try:
        info = path.stat()
        is_dir = path.is_dir()
    except OSError:
        # A dead link or a locked entry must not hide the rest of the folder.
        return {"name": path.name, "kind": "unreadable", "bytes": None, "modified": ""}
    return {
        "name": path.name,
        "kind": "folder" if is_dir else "file",
        "bytes": None if is_dir else info.st_size,
        "modified": _stamp(path),
    }


def _sort_key(path: Path) -> tuple[bool, str]:
    try:
        is_dir = path.is_dir()
    except OSError:
        is_dir = False
    return (not is_dir, path.name.lower())


async def list_dir(
    target: str, roots: list[str], *, limit: int, protect: Protection | None = None
) -> dict[str, Any]:
    """The entries of one folder, folders first, capped at `limit`."""
    path = resolve_inside(target, roots, must_exist=True, protect=protect)

    def work() -> dict[str, Any]:
        if not path.is_dir():
            return {"ok": False, "error": f"{path} is a file, not a folder"}
        try:
            children = sorted(path.iterdir(), key=_sort_key)
        except OSError as exc:
            return {"ok": False, "error": f"cannot read {path}: {exc.strerror or exc}"}
        entries = [_entry(child) for child in children[:limit]]
        return {
            "ok": True,
            "path": str(path),
            "entries": entries,
            # Said plainly, so the model knows it is looking at a part and can narrow instead of
            # concluding the folder has exactly this much in it.
            "truncated": len(children) > limit,
            "total": len(children),
        }

    return await asyncio.to_thread(work)


def _ask_again(path: Path) -> dict[str, Any]:
    return {"ok": False, "error": f"{path.name} looks sensitive; ask again so the user can confirm"}


def _read_document(
    path: Path, size: int, max_chars: int, sensitive_allowed: bool
) -> dict[str, Any]:
    try:
        text, truncated = document_text(path, max_chars)
    except DocumentError as exc:
        return {"ok": False, "error": f"{path.name}: {exc}"}
    if not sensitive_allowed and looks_sensitive(path, text.encode("utf-8", errors="replace")):
        return _ask_again(path)
    return {
        "ok": True,
        "path": str(path),
        "text": text,
        "encoding": "utf-8",
        "truncated": truncated,
        "bytes": size,
    }


async def read_text(
    target: str,
    roots: list[str],
    *,
    max_bytes: int,
    protect: Protection | None = None,
    sensitive_allowed: bool = True,
) -> dict[str, Any]:
    """The text of one file, or a refusal that says why.

    `sensitive_allowed=False` holds back content that looks like a secret, for a call that was
    not confirmed as one.
    """
    path = resolve_inside(target, roots, must_exist=True, protect=protect)

    def work() -> dict[str, Any]:
        if path.is_dir():
            return {"ok": False, "error": f"{path} is a folder; use file.list"}
        size = path.stat().st_size
        if is_document(path):
            return _read_document(path, size, max_bytes, sensitive_allowed)
        try:
            with path.open("rb") as handle:
                head = handle.read(max_bytes)
                beyond = handle.read(3)  # the rest of a character the limit cut through
        except OSError as exc:
            return {"ok": False, "error": f"cannot read {path}: {exc.strerror or exc}"}
        if b"\x00" in head[:SNIFF_BYTES]:
            return {"ok": False, "error": f"{path.name} is not a text file"}
        if not sensitive_allowed and looks_sensitive(path, head):
            return _ask_again(path)
        try:
            decoder = codecs.getincrementaldecoder("utf-8")()
            text = decoder.decode(head, final=not beyond)
            decoder.decode(beyond)  # raises when those bytes do not continue it: not UTF-8
        except UnicodeDecodeError:
            # Windows editors still write cp1252; try it before giving up, and say which was used.
            try:
                text = head.decode("cp1252")
            except UnicodeDecodeError:
                return {"ok": False, "error": f"{path.name} is not readable as text"}
            return {
                "ok": True,
                "path": str(path),
                "text": text,
                "encoding": "cp1252",
                "truncated": size > max_bytes,
                "bytes": size,
            }
        return {
            "ok": True,
            "path": str(path),
            "text": text,
            "encoding": "utf-8",
            "truncated": size > max_bytes,
            "bytes": size,
        }

    return await asyncio.to_thread(work)


def _write_beside(path: Path, text: str) -> Path:
    """The new content, complete and flushed, in a temporary file next to `path`."""
    temporary = path.with_name(f".{uuid.uuid4().hex}.nox-new")
    try:
        with temporary.open("x", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError:
        temporary.unlink(missing_ok=True)
        raise
    return temporary


def _binned(reason: str | None, replaced: Path) -> str:
    """A failure after the old file went to the bin has to say where it is."""
    return f"{reason}; the old {replaced.name} is in the Recycle Bin"


def _replace_with(temporary: Path, path: Path) -> None:
    """Put the finished temporary file at `path`; an existing version goes to the bin first."""
    try:
        replaces = path.exists()
        if replaces:
            to_recycle_bin(path)
        try:
            os.rename(temporary, path)
        except OSError as exc:
            if not replaces:
                raise
            raise OSError(exc.errno, _binned(exc.strerror, path)) from exc
    finally:
        temporary.unlink(missing_ok=True)


async def write_text(
    target: str,
    text: str,
    roots: list[str],
    *,
    max_bytes: int,
    append: bool = False,
    overwrite: bool = False,
    protect: Protection | None = None,
) -> dict[str, Any]:
    """Write or append text to one file inside a root."""
    path = resolve_inside(target, roots, protect=protect)
    payload = text.encode("utf-8")
    if len(payload) > max_bytes:
        return {"ok": False, "error": f"that is {len(payload)} bytes; the limit is {max_bytes}"}

    def work() -> dict[str, Any]:
        if path.is_dir():
            return {"ok": False, "error": f"{path} is a folder"}
        if not path.parent.is_dir():
            # Creating it would build a tree from a typo, somewhere nobody looks.
            return {"ok": False, "error": f"the folder {path.parent} does not exist"}
        if path.exists() and not (append or overwrite):
            return {
                "ok": False,
                "error": f"{path.name} already exists; say so explicitly to replace it",
            }
        try:
            if append:
                with path.open("a", encoding="utf-8", newline="") as handle:
                    handle.write(text)
            else:
                _replace_with(_write_beside(path, text), path)
        except RecycleError as exc:
            return {"ok": False, "error": str(exc)}
        except OSError as exc:
            return {"ok": False, "error": f"cannot write {path}: {exc.strerror or exc}"}
        log.info("files.written", path=str(path), bytes=len(payload), append=append)
        return {"ok": True, "path": str(path), "bytes": len(payload), "appended": append}

    return await asyncio.to_thread(work)


def _copy_across(source: Path, copy: Path) -> None:
    """A complete, compared copy of one file on another volume, or nothing."""
    if source.is_dir():
        # A folder may hold links that a copy would follow out of the configured roots.
        raise RecycleError("a folder cannot be moved to another drive; move it in Explorer")
    try:
        shutil.copy2(source, copy)
        if not filecmp.cmp(source, copy, shallow=False):
            raise OSError("the copy differs from the original")
    except OSError:
        copy.unlink(missing_ok=True)
        raise


def _stage(source: Path, staged: Path) -> bool:
    """Bring `source` next to its destination; True when that took a copy to another volume."""
    try:
        os.rename(source, staged)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        _copy_across(source, staged)
        return True
    return False


def _unstage(source: Path, staged: Path, copied: bool) -> None:
    if copied:
        staged.unlink(missing_ok=True)
    else:
        os.rename(staged, source)


def _move_one(source: Path, target: Path, *, replaces: bool = False) -> None:
    """Move `source` to `target`. All or nothing, except that a replaced `target` goes to the
    bin - and only once the new content is already beside it."""
    staged = target.with_name(f".{uuid.uuid4().hex}.nox-new")
    copied = _stage(source, staged)
    try:
        if replaces:
            to_recycle_bin(target)
        os.rename(staged, target)
    except RecycleError:
        _unstage(source, staged, copied)
        raise
    except OSError as exc:
        gone = replaces and not target.exists()
        _unstage(source, staged, copied)
        if not gone:
            raise
        raise OSError(exc.errno, _binned(exc.strerror, target)) from exc
    if not copied:
        return
    try:
        to_recycle_bin(source)
    except RecycleError as exc:
        if not replaces:
            target.unlink()  # the copy made a moment ago; the source is untouched
            raise
        # Removing the copy would leave the destination empty: both stay.
        raise RecycleError(
            f"{exc} The new {target.name} is in place; the old one is in the Recycle Bin."
        ) from exc


async def move(
    source: str,
    destination: str,
    roots: list[str],
    *,
    overwrite: bool = False,
    create_folders: bool = False,
    protect: Protection | None = None,
    checked_target: str | None = None,
) -> dict[str, Any]:
    """Move or rename, with both ends inside a configured root.

    `checked_target` is the destination the permission check saw; a different one is refused.

    A missing destination folder is created only on request (`create_folders`): sorting files
    into new folders is a common ask, but a folder tree grown from a typo is not.
    """
    from_path = resolve_inside(source, roots, must_exist=True, protect=protect)
    to_path = resolve_inside(destination, roots, protect=protect)

    def work() -> dict[str, Any]:
        target = to_path / from_path.name if to_path.is_dir() else to_path
        if checked_target is not None and str(target) != checked_target:
            return {"ok": False, "error": f"the destination {target} changed since it was checked"}
        try:
            # The composed name is a path of its own, and may be protected where the folder is not.
            resolve_inside(str(target), roots, protect=protect)
        except OutsideRootsError as exc:
            return {"ok": False, "error": str(exc)}
        refusal = holds_protected(from_path, roots, protect)
        if refusal is not None:
            return {"ok": False, "error": f"cannot move {from_path}: {refusal}"}
        if not target.parent.is_dir():
            if not create_folders:
                return {
                    "ok": False,
                    "error": f"the folder {target.parent} does not exist "
                    "(pass create_folders to create it)",
                }
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                return {"ok": False, "error": f"cannot create {target.parent}: {exc}"}
        replaces = target.exists() and not os.path.samefile(from_path, target)
        if target.exists() and not overwrite:
            return {"ok": False, "error": f"{target} already exists"}
        if from_path in target.parents:
            return {"ok": False, "error": f"cannot move {from_path} into itself"}
        try:
            if replaces:
                refusal = holds_protected(target, roots, protect)
                if refusal is None and target in from_path.parents:
                    refusal = "it holds what is being moved"
                if refusal is not None:
                    return {"ok": False, "error": f"cannot replace {target}: {refusal}"}
            _move_one(from_path, target, replaces=replaces)
        except RecycleError as exc:
            return {"ok": False, "error": str(exc)}
        except OSError as exc:
            return {"ok": False, "error": f"cannot move {from_path}: {exc.strerror or exc}"}
        log.info("files.moved", source=str(from_path), target=str(target))
        return {"ok": True, "from": str(from_path), "to": str(target)}

    return await asyncio.to_thread(work)


async def delete(
    target: str, roots: list[str], *, protect: Protection | None = None
) -> dict[str, Any]:
    """Move one file or folder to the Recycle Bin. Never an unlink."""
    path = resolve_inside(target, roots, must_exist=True, protect=protect)

    def work() -> dict[str, Any]:
        refusal = holds_protected(path, roots, protect)
        if refusal is not None:
            return {"ok": False, "error": f"cannot delete {path}: {refusal}"}
        try:
            to_recycle_bin(path)
        except RecycleError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "path": str(path), "recoverable": True}

    return await asyncio.to_thread(work)
