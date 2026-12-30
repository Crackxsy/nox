"""The captures folder: how it is protected, and which files in it are Nox's to read and remove.

Nox deletes pictures on its own (after an hour, beyond the newest few) and restricts the folder to
the owner's account. A symlink or junction at the folder, or at a parent inside Nox's data, would
turn both onto somebody else's files. So a linked folder is not used at all, and only regular files
named the way Nox names its captures are touched.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import stat
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from nox.core.logging import get_logger
from nox.ipc.tokens import restrict_to_owner

__all__ = [
    "KINDS",
    "MAX_AGE_S",
    "CaptureFolderError",
    "CaptureKind",
    "CaptureRetention",
    "capture_files",
    "delete_captures",
    "is_linked",
    "protect_root",
    "protected_folder",
    "trusted_folder",
]

log = get_logger(__name__)

CaptureKind = Literal["screen", "camera", "browser"]
KINDS: tuple[CaptureKind, ...] = ("screen", "camera", "browser")

#: How long a picture is kept.
MAX_AGE_S = 3600.0
_SWEEP_S = 60.0

#: The bit of a Windows reparse tag that marks a stand-in for another path (symlink, junction).
#: Other reparse points (cloud placeholders, deduplication) hold their own content.
_NAME_SURROGATE = 0x20000000


def _is_link(path: Path) -> bool:
    try:
        found = path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True  # what cannot be looked at is not trusted
    return stat.S_ISLNK(found.st_mode) or bool(
        getattr(found, "st_reparse_tag", 0) & _NAME_SURROGATE
    )


def trusted_folder(paths: object) -> Path:
    """The folder below which no link is accepted: the data folder, or a runtime folder that
    was configured outside it (the owner may well reach either of them through a link)."""
    runtime = Path(getattr(paths, "runtime_dir"))  # noqa: B009 - any object with the paths
    data = getattr(paths, "data_dir", None)
    return Path(data) if data is not None and runtime.is_relative_to(data) else runtime


def is_linked(folder: Path, within: Path) -> bool:
    """Whether `folder`, or a parent of it below `within`, is a symlink or junction."""
    if not folder.is_relative_to(within):
        return True
    below = folder.relative_to(within).parts
    return any(_is_link(within.joinpath(*below[: end + 1])) for end in range(len(below)))


class CaptureFolderError(OSError):
    """No picture may be written to the captures folder. The message names no path."""


def protect_root(root: Path, within: Path, restrict: Callable[..., bool] | None = None) -> None:
    """Create the captures folder `root` and make it the owner's alone; what is created in it
    inherits that. Done on every call: the folder may have been deleted and created anew since.
    Raises `OSError` when that is not possible."""
    if is_linked(root, within):
        # Restricting it would change the rights of the link's target.
        raise CaptureFolderError("the captures folder is a link")
    root.mkdir(parents=True, exist_ok=True)
    if not (restrict or restrict_to_owner)(root, directory=True, strict=False):
        raise CaptureFolderError("the captures folder could not be protected")


def protected_folder(
    root: Path, kind: str, within: Path, restrict: Callable[..., bool] | None = None
) -> Path:
    """`root/kind`, ready for a picture, below a protected `root`. Raises `OSError` otherwise."""
    folder = root / kind
    if is_linked(folder, within):
        raise CaptureFolderError("the captures folder is a link")
    protect_root(root, within, restrict)
    # Without parents: a root that just vanished is not created again unprotected.
    folder.mkdir(exist_ok=True)
    return folder


def capture_files(folder: Path, kind: str, within: Path) -> list[tuple[float, Path]]:
    """Nox's own `kind` pictures in `folder` as (modified, path), newest first. Empty for a
    linked folder; links and files with other names are left out."""
    if is_linked(folder, within):
        return []
    own = re.compile(rf"{re.escape(kind)}-\d+-[0-9a-f]{{8}}\.png")
    found: list[tuple[float, Path]] = []
    for path in folder.glob(f"{kind}-*.png"):
        with contextlib.suppress(OSError):
            info = path.lstat()
            if stat.S_ISREG(info.st_mode) and own.fullmatch(path.name):
                found.append((info.st_mtime, path))
    return sorted(found, key=lambda item: item[0], reverse=True)


def delete_captures(root: Path, within: Path, kind: str = "", older_than_s: float = 0.0) -> int:
    """Delete Nox's pictures below `root` of `kind` (all kinds when empty) older than
    `older_than_s`. Returns how many are gone."""
    before = time.time() - older_than_s
    deleted = 0
    for found in KINDS:
        if kind and found != kind:
            continue
        for modified, path in capture_files(root / found, found, within):
            if older_than_s and modified > before:
                continue
            try:
                path.unlink()
            except OSError as exc:
                log.warning("captures.not_deleted", error=type(exc).__name__)
            else:
                deleted += 1
    return deleted


@dataclass(slots=True)
class CaptureRetention:
    """Enforces the age limit in the background, whichever tools are switched on."""

    root: Path
    within: Path
    max_age_s: float = MAX_AGE_S
    restrict: Callable[..., bool] | None = None
    _task: asyncio.Task[None] | None = field(default=None, init=False)

    def start(self) -> None:
        """Needs a running event loop; does nothing without one."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._task is None:
            self._task = loop.create_task(self._sweep(), name="captures-retention")

    def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    async def _sweep(self) -> None:
        try:
            if self.root.is_dir():  # pictures an earlier version left readable
                await asyncio.to_thread(protect_root, self.root, self.within, self.restrict)
        except OSError as exc:
            log.warning("captures.folder_not_protected", error=type(exc).__name__)
        while True:
            try:
                await asyncio.to_thread(delete_captures, self.root, self.within, "", self.max_age_s)
            except OSError as exc:
                log.warning("captures.sweep_failed", error=type(exc).__name__)
            await asyncio.sleep(_SWEEP_S)
