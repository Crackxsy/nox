"""Work folders of sandbox runs that could not be removed: noted, reported, tried again.

The list is `<nox home>/sandbox/leftovers.json`. Only folders that look like a run's own work folder
(`nox-sbx-*` directly in the temp folder) are ever removed from it, whatever the file says.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import tempfile
from collections.abc import Iterable
from pathlib import Path

from nox.core.logging import get_logger
from nox.paths import nox_home
from nox.util.filelock import locked_file

__all__ = ["note", "pending", "remove_work_folder", "sweep"]

log = get_logger(__name__)

_PREFIX = "nox-sbx-"


def _file() -> Path:
    return nox_home() / "sandbox" / "leftovers.json"


def pending() -> list[str]:
    """The folders still waiting to be removed."""
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [str(item) for item in data] if isinstance(data, list) else []


def _update(add: Iterable[str] = (), drop: Iterable[str] = ()) -> None:
    path = _file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with locked_file(path.with_suffix(".lock")):
            kept = sorted((set(pending()) | set(add)) - set(drop))
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps(kept), encoding="utf-8")
            os.replace(temporary, path)
    except OSError as exc:
        log.warning("sandbox.leftovers_not_saved", error=type(exc).__name__)


def note(folders: Iterable[str]) -> None:
    _update(add=folders)


def _make_writable(folder: Path) -> None:
    """Lift read-only marks inside `folder`. A link or junction is neither entered nor touched,
    nor is a file with a second name, whose rights that other name shares."""
    waiting = [str(folder)]
    while waiting:
        path = waiting.pop()
        try:
            info = os.lstat(path)
            if stat.S_ISLNK(info.st_mode) or os.path.isjunction(path):
                continue
            if stat.S_ISDIR(info.st_mode):
                os.chmod(path, info.st_mode | stat.S_IRWXU)
                with os.scandir(path) as entries:
                    waiting.extend(entry.path for entry in entries)
            elif info.st_nlink == 1:
                os.chmod(path, info.st_mode | stat.S_IWRITE)
        except OSError:
            continue  # what stays is noted and tried again


def _remove(folder: Path) -> bool:
    shutil.rmtree(folder, ignore_errors=True)
    if os.path.lexists(folder):
        _make_writable(folder)
        shutil.rmtree(folder, ignore_errors=True)
    return not os.path.lexists(folder)


def remove_work_folder(folder: Path) -> None:
    """Remove a run's work folder; what stays is noted for the next `sweep`."""
    if not _remove(folder):
        log.warning("sandbox.work_folder_left_behind", folder=folder.name)
        note([str(folder)])


def _is_work_folder(folder: Path) -> bool:
    try:
        temp = Path(tempfile.gettempdir()).resolve()
        return folder.name.startswith(_PREFIX) and folder.resolve().parent == temp
    except OSError:
        return False


def sweep() -> int:
    """Try the noted folders again; returns how many are still there."""
    noted = pending()
    if not noted:
        return 0
    done = [item for item in noted if not _is_work_folder(Path(item)) or _remove(Path(item))]
    if done:
        _update(drop=done)
    left = len(noted) - len(done)
    if left:
        log.warning("sandbox.work_folders_left_behind", count=left)
    return left
