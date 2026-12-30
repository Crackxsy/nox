"""The captures folder: how it is protected, and which files in it are Nox's to read and remove.

Nox deletes pictures on its own (after an hour, beyond the newest few) and restricts the folder to
the owner's account. A symlink or junction at the folder, or at a parent inside Nox's data, would
turn both onto somebody else's files. So a linked folder is not used at all, and only regular files
named the way Nox names its captures are touched.
"""

from __future__ import annotations

import contextlib
import re
import stat
from collections.abc import Callable
from pathlib import Path

from nox.ipc.tokens import restrict_to_owner

__all__ = [
    "CaptureFolderError",
    "capture_files",
    "is_linked",
    "protect_root",
    "protected_folder",
    "trusted_folder",
]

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
