"""The notes and settings next to a database backup: the vault, `user.yaml` and own profiles.

One zip per database backup, named after it, so both rotate and are purged together
(`nox.data.backup`). Like the database copy it is readable by the current account only. Secrets are
not in it: they live in the keyring, not in these files.

What it leaves out: hidden files and folders (`.trash`, `.git`, `.obsidian`), Nox's own data
folders should they lie inside the vault, and - counted as skipped, so health can say the copy is
incomplete - a missing vault, linked files and folders, what cannot be read and what exceeds
`backup.files_max_mb`.

Restoring never writes over the user's files: the zip is unpacked into a new folder.
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath

from nox.core.config import NoxConfig
from nox.core.logging import get_logger
from nox.data.backup import PRIVATE_DIR_MODE, BackupError, BackupProblem, archive_of
from nox.ipc.tokens import restrict_to_owner
from nox.paths import user_config_path

__all__ = [
    "FileSources",
    "FilesSummary",
    "archive_files",
    "archive_of",
    "extract_files",
    "is_complete",
    "read_summary",
    "sources_for",
]

log = get_logger(__name__)

_MANIFEST = "manifest.json"
_PARTIAL_SUFFIX = ".partial"
#: Everything a damaged or foreign zip raises when it is read. `RuntimeError` covers an encrypted
#: member and (`NotImplementedError`) an unknown compression method.
_UNREADABLE = (OSError, zipfile.BadZipFile, zlib.error, RuntimeError, EOFError)


@dataclass(frozen=True, slots=True)
class FileSources:
    vault_dir: Path
    user_config: Path
    #: Folders that are never copied, even when they lie inside the vault.
    exclude: tuple[Path, ...] = ()


@dataclass(frozen=True, slots=True)
class FilesSummary:
    files: int
    skipped: int
    #: Nothing of the vault is in it (missing or unreadable), as opposed to single files left out.
    no_vault: bool = False


def sources_for(config: NoxConfig) -> FileSources:
    """What an installation copies; its own data folders stay out."""
    paths = config.paths
    own = (paths.backups_dir, paths.database_dir, paths.index_dir, paths.cache_dir)
    return FileSources(
        vault_dir=Path(paths.vault_dir),
        user_config=user_config_path(),
        exclude=tuple(Path(folder) for folder in (*own, paths.logs_dir, paths.runtime_dir)),
    )


def _is_link(path: str) -> bool:
    return os.path.islink(path) or os.path.isjunction(path)


def _vault_files(sources: FileSources, skipped: list[str]) -> Iterator[tuple[Path, str]]:
    root = sources.vault_dir
    if not root.is_dir():
        skipped.append("no_vault")
        return
    excluded = {os.path.normcase(folder.resolve()) for folder in sources.exclude}

    def failed(exc: OSError) -> None:
        skipped.append(type(exc).__name__)

    for folder, directories, files in os.walk(root, onerror=failed):
        kept: list[str] = []
        for name in sorted(directories):
            path = os.path.join(folder, name)
            if name.startswith(".") or os.path.normcase(Path(path).resolve()) in excluded:
                continue
            if _is_link(path):
                skipped.append("link")
                continue
            kept.append(name)
        directories[:] = kept
        for name in sorted(files):
            if name.startswith("."):
                continue
            path = os.path.join(folder, name)
            if _is_link(path):
                skipped.append("link")
                continue
            yield Path(path), f"vault/{Path(path).relative_to(root).as_posix()}"


def _members(sources: FileSources, skipped: list[str]) -> Iterator[tuple[Path, str]]:
    """Settings first: they are small, and must not lose their place to a large vault."""
    if sources.user_config.is_file():
        yield sources.user_config, "settings/user.yaml"
    profiles = sources.user_config.parent / "profiles"
    if profiles.is_dir():
        for file in sorted(profiles.glob("*.yaml")):
            yield file, f"settings/profiles/{file.name}"
    yield from _vault_files(sources, skipped)


def _write(sources: FileSources, target: Path, max_bytes: int) -> FilesSummary:
    skipped: list[str] = []
    count = 0
    from_vault = 0
    left = max_bytes
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path, name in _members(sources, skipped):
            try:
                if path.stat().st_size > left:
                    skipped.append("too_large")
                    continue
                data = path.read_bytes()
            except OSError as exc:  # locked, gone, or a cloud file that is not on this disk
                skipped.append(type(exc).__name__)
                continue
            try:
                archive.writestr(name, data)
            except UnicodeError as exc:  # a name a zip cannot hold
                skipped.append(type(exc).__name__)
                continue
            left -= len(data)
            count += 1
            from_vault += name.startswith("vault/")
        no_vault = "no_vault" in skipped or (not from_vault and bool(skipped))
        summary = FilesSummary(count, len(skipped), no_vault)
        archive.writestr(_MANIFEST, json.dumps(asdict(summary)))
    return summary


def archive_files(sources: FileSources, destination: Path, *, max_bytes: int) -> FilesSummary:
    """Write the zip at `destination`. It gets that name only when it reads back intact."""
    partial = destination.with_name(destination.name + _PARTIAL_SUFFIX)
    try:
        partial.unlink(missing_ok=True)
        os.close(os.open(partial, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        if not restrict_to_owner(partial, strict=False):
            raise BackupError(
                "the copy could not be made readable by this account only", "not_private"
            )
        summary = _write(sources, partial, max_bytes)
        with zipfile.ZipFile(partial) as archive:
            if archive.testzip() is not None:
                raise BackupError("the copy of the files failed its check")
        os.replace(partial, destination)
    except BackupError:
        raise
    except _UNREADABLE as exc:
        problem: BackupProblem = (
            "no_space" if isinstance(exc, OSError) and exc.errno == errno.ENOSPC else "failed"
        )
        raise BackupError(
            f"copying the files failed: {type(exc).__name__}: {exc}", problem
        ) from exc
    finally:
        with contextlib.suppress(OSError):
            partial.unlink(missing_ok=True)
    if summary.skipped:
        log.warning("backup.files_skipped", skipped=summary.skipped, files=summary.files)
    return summary


def read_summary(archive: Path) -> FilesSummary | None:
    """What the zip says it holds, or None when there is none or it cannot be read."""
    try:
        with zipfile.ZipFile(archive) as opened:
            raw = json.loads(opened.read(_MANIFEST))
        no_vault = bool(raw.get("no_vault", False))
        return FilesSummary(int(raw["files"]), int(raw["skipped"]), no_vault)
    except (*_UNREADABLE, KeyError, ValueError, TypeError, AttributeError):
        return None


def is_complete(archive: Path) -> bool:
    """Whether the zip reads and nothing was left out of it."""
    summary = read_summary(archive)
    return summary is not None and not summary.skipped


def _require_empty_folder(folder: Path) -> None:
    if _is_link(str(folder)) or (folder.exists() and not folder.is_dir()):
        raise BackupError(f"{folder} is not a folder of its own; nothing was written")
    if folder.exists() and any(folder.iterdir()):
        raise BackupError(f"{folder} is not an empty folder; nothing was written")


def _restricted_folder(folder: Path) -> None:
    """Create `folder`, or take the empty one there, and close it to everyone else before anything
    is written into it."""
    folder.mkdir(parents=True, exist_ok=True, mode=PRIVATE_DIR_MODE)
    if not restrict_to_owner(folder, directory=True, strict=False):
        raise BackupError(
            f"{folder} could not be made readable by this account only; nothing was written",
            "not_private",
        )
    # Until it was closed, others may have changed it.
    _require_empty_folder(folder)


def _safe(name: str) -> PurePosixPath:
    path = PurePosixPath(name)
    if path.is_absolute() or "\\" in name or ":" in name or ".." in path.parts:
        raise BackupError("the copy holds a file name that leaves the folder; nothing was written")
    return path


def extract_files(archive: Path, target: Path) -> int:
    """Unpack into `target`, which must be new or empty. Returns how many files were written."""
    try:
        _require_empty_folder(target)
        with zipfile.ZipFile(archive) as opened:
            names = [(name, _safe(name)) for name in opened.namelist() if name != _MANIFEST]
            _restricted_folder(target)
            made: set[Path] = set()
            for name, relative in names:
                folder = target
                for part in relative.parts[:-1]:
                    folder = folder / part
                    if folder not in made:  # one that is there already is not ours
                        folder.mkdir(mode=PRIVATE_DIR_MODE)
                        made.add(folder)
                flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
                with os.fdopen(os.open(folder / relative.name, flags, 0o600), "wb") as out:
                    out.write(opened.read(name))
    except BackupError:
        raise
    except _UNREADABLE as exc:
        raise BackupError(f"unpacking failed: {type(exc).__name__}: {exc}") from exc
    return len(names)
