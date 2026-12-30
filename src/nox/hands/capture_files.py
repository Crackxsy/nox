"""Which files in a captures folder are Nox's to read and remove.

Nox deletes pictures on its own (after an hour, beyond the newest few) and restricts the folder to
the owner's account. A symlink or junction at the folder, or at a parent inside Nox's data, would
turn both onto somebody else's files. So a linked folder is not used at all, and only regular files
named the way Nox names its captures are touched.
"""

from __future__ import annotations

import contextlib
import re
import stat
from pathlib import Path

__all__ = ["capture_files", "is_linked", "trusted_folder"]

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
