"""Deleting a file the way a person deletes a file: into the Recycle Bin.

`os.unlink` is the obvious implementation and the wrong one. A language model asking to tidy a
folder will occasionally be wrong about which file, and the difference between a mistake that can be
undone and one that cannot is the difference between an annoyance and a loss. So the only delete Nox
has goes through the Windows shell with `FOF_ALLOWUNDO`, and if the shell call is unavailable or
fails there is no fallback - the file stays.

`FOF_ALLOWUNDO` alone is no promise: on a network or removable drive, with the bin switched off or
for something larger than the bin, the shell deletes for good - silently, with the dialogs off.
`bin_refusal` therefore looks first, and whatever it cannot establish is a refusal.

`SHFileOperationW` is the API that puts things in the bin; `DeleteFile` and `os.unlink` do not,
whatever flags they are given. Its `pFrom` is a *double* null-terminated list, which is the detail
that silently deletes nothing when it is missed.
"""

from __future__ import annotations

import ctypes
import os
import re
import shutil
import stat
import sys
from ctypes import wintypes
from pathlib import Path
from typing import Any

from nox.core.logging import get_logger

log = get_logger(__name__)

__all__ = ["RecycleError", "available", "bin_refusal", "to_recycle_bin"]

FO_DELETE = 0x0003
FOF_SILENT = 0x0004
FOF_NOCONFIRMATION = 0x0010
FOF_ALLOWUNDO = 0x0040
FOF_NOERRORUI = 0x0400
FOF_WANTNUKEWARNING = 0x4000
#: Undo is the whole point; most of the rest keeps a background task from opening shell dialogs
#: nobody asked for and nobody would see. The exception is the second net under `bin_refusal`:
#: should Windows still be about to destroy instead of recycle, it asks first.
FLAGS = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI | FOF_WANTNUKEWARNING

DRIVE_FIXED = 3
#: The shell's file operations know no longer paths (`MAX_PATH`, with its terminator).
MAX_SHELL_PATH = 260
#: The reparse tag bit of a name surrogate: a link (junction, mount point, symbolic link) that
#: stands for another path. Cloud folders or deduplication are reparse points without it.
_NAME_SURROGATE = 0x20000000
_POLICY = r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"
_VOLUMES = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume"


class RecycleError(Exception):
    """The shell refused the delete. The file is still there."""


if sys.platform == "win32":

    class _ShFileOpStruct(ctypes.Structure):
        _fields_ = (
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", ctypes.c_void_p),
            ("pTo", ctypes.c_void_p),
            ("fFlags", ctypes.c_uint16),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", ctypes.c_wchar_p),
        )


def available() -> bool:
    return sys.platform == "win32" and hasattr(ctypes, "windll")


def _volume(path: str) -> tuple[str, str]:
    """The volume root of `path` (`D:\\`) and its GUID (`{...}`), each empty when unknown."""
    from ctypes import wintypes  # noqa: PLC0415

    k32: Any = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetVolumePathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    k32.GetVolumeNameForVolumeMountPointW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        wintypes.DWORD,
    ]
    buffer = ctypes.create_unicode_buffer(1024)
    if not k32.GetVolumePathNameW(path, buffer, 1024):
        return "", ""
    root = buffer.value
    guid = ctypes.create_unicode_buffer(128)
    if not k32.GetVolumeNameForVolumeMountPointW(root, guid, 128):
        return root, ""
    found = re.search(r"\{[0-9A-Fa-f-]{36}\}", guid.value)
    return root, found.group(0) if found else ""


def _drive_type(root: str) -> int:
    return int(ctypes.windll.kernel32.GetDriveTypeW(root))


def _drive_size(root: str) -> int:
    return shutil.disk_usage(root).total


def _registry_number(hive: str, key: str, name: str) -> int | None:
    """One DWORD of `HKCU`/`HKLM`, or None when it is not set. Raises when it cannot be told."""
    winreg: Any = __import__("winreg")
    top = winreg.HKEY_CURRENT_USER if hive == "HKCU" else winreg.HKEY_LOCAL_MACHINE
    try:
        with winreg.OpenKey(top, key) as handle:
            found, _kind = winreg.QueryValueEx(handle, name)
    except FileNotFoundError:
        return None
    if not isinstance(found, int):
        raise OSError(f"{name} is not a number")
    return found


def _capacity(root: str, guid: str) -> int:
    """How many bytes the bin of this volume surely holds."""
    stored = _registry_number("HKCU", rf"{_VOLUMES}\{guid}", "MaxCapacity")
    # Nothing stored: Windows' default is at least 5 % of the drive, so count on no more.
    limit = stored * 1024 * 1024 if stored is not None else _drive_size(root) // 20
    for hive in ("HKCU", "HKLM"):
        percent = _registry_number(hive, _POLICY, "RecycleBinSize")
        if percent is not None:
            limit = min(limit, _drive_size(root) * percent // 100)
    return limit


def _content_refusal(path: str, limit: int) -> str | None:
    """`path` and everything in it: short enough for the shell and no larger than `limit`."""
    total = 0
    pending = [path]
    while pending:
        current = pending.pop()
        # Windows counts UTF-16 units: a character beyond U+FFFF takes two.
        if len(current.encode("utf-16-le", "surrogatepass")) // 2 >= MAX_SHELL_PATH:
            return "a path in it is too long for the Recycle Bin"
        info = os.lstat(current)
        # A link or junction is recycled as itself; what it points at is not part of it. Any
        # other reparse point holds its own contents and is looked through like any folder.
        is_link = stat.S_ISLNK(info.st_mode)
        if (
            not is_link
            and getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            tag = getattr(info, "st_reparse_tag", 0)
            if not tag:
                return "its contents cannot be checked for the Recycle Bin"
            is_link = bool(tag & _NAME_SURROGATE)
        if stat.S_ISDIR(info.st_mode) and not is_link:
            with os.scandir(current) as children:
                pending.extend(child.path for child in children)
        else:
            total += info.st_size
            if total > limit:
                return "it is too large for this drive's Recycle Bin"
    return None


def _is_root_or_bin(path: str, root: str) -> bool:
    """Whether `path` names a drive, the Recycle Bin or something in it, however it is spelled."""
    full = os.path.abspath(path)
    parent, name = os.path.split(full)
    if name:
        full = os.path.join(os.path.realpath(parent), name)  # long names, parents' links followed
    try:
        info = os.lstat(full)
        is_link = stat.S_ISLNK(info.st_mode) or bool(
            getattr(info, "st_reparse_tag", 0) & _NAME_SURROGATE
        )
    except FileNotFoundError:
        is_link = False
    if not is_link:  # a link is recycled as itself, whatever it points at
        full = os.path.realpath(full)
    if os.path.dirname(full) == full:
        return True
    if os.path.normcase(full).rstrip("\\/") == os.path.normcase(root).rstrip("\\/"):
        return True
    # The file system ignores trailing dots and spaces, and `name::$INDEX_ALLOCATION` is `name`.
    return any(
        part.split(":")[0].rstrip(" .").casefold() == "$recycle.bin"
        for part in full.replace("/", "\\").split("\\")
    )


def bin_refusal(path: str) -> str | None:
    """Why the Recycle Bin would not keep `path` (Windows would delete it for good), or None.

    A drive root or the bin itself, not a fixed drive, "delete immediately" (`NoRecycleFiles`
    policy, `NukeOnDelete`), larger than the bin, a path the shell cannot handle - or any of these
    that cannot be read."""
    try:
        root, guid = _volume(path)
        if not root or _drive_type(root) != DRIVE_FIXED:
            return "the drive has no Recycle Bin"
        if not guid:
            return "the Recycle Bin of this drive cannot be checked"
        for hive in ("HKCU", "HKLM"):
            if _registry_number(hive, _POLICY, "NoRecycleFiles") not in (None, 0):
                return "the Recycle Bin is switched off by policy"
        if _registry_number("HKCU", rf"{_VOLUMES}\{guid}", "NukeOnDelete") not in (None, 0):
            return "the Recycle Bin of this drive deletes files immediately"
        limit = _capacity(root, guid)
    except OSError:
        return "the settings of the Recycle Bin cannot be read"
    try:
        if _is_root_or_bin(path, root):
            return "it is a drive or the Recycle Bin itself"
        return _content_refusal(path, limit)
    except OSError:
        return "its contents cannot be checked for the Recycle Bin"


def to_recycle_bin(path: Path) -> None:
    """Move one existing file or folder to the Recycle Bin. Raises `RecycleError` on any failure."""
    if not available():  # pragma: no cover - the target platform is Windows
        raise RecycleError("the Recycle Bin is only available on Windows")
    if not path.exists():
        raise RecycleError(f"{path} does not exist")
    refusal = bin_refusal(str(path))
    if refusal is not None:
        raise RecycleError(
            f"not deleted: {refusal}, so deleting would be for good. "
            f"{path.name or path} is still there."
        )

    # Double null terminator: the API reads pFrom as a list of paths and stops at an empty one.
    buffer = ctypes.create_unicode_buffer(f"{path}\0")
    operation = _ShFileOpStruct(
        hwnd=None,
        wFunc=FO_DELETE,
        pFrom=ctypes.cast(buffer, ctypes.c_void_p),
        pTo=None,
        fFlags=FLAGS,
        fAnyOperationsAborted=False,
        hNameMappings=None,
        lpszProgressTitle=None,
    )
    code = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(operation))
    if code != 0:
        raise RecycleError(f"the shell refused to delete {path} (SHFileOperation returned {code})")
    if operation.fAnyOperationsAborted:
        raise RecycleError(f"the delete of {path} was aborted")
    if path.exists():
        # It returned success and the file is still there. Report that rather than the return code.
        raise RecycleError(f"{path} is still there after the shell reported success")
    log.info("files.recycled", path=str(path))
