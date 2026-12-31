"""`nox backup` and `nox restore`: the database backups from a terminal.

The commands work on the files directly, with or without a running Nox - except restoring, which
needs Nox stopped. Output goes through `say`, questions through `confirm`, so tests need no
console.

`python -m nox.data.backup_cli uninstall-data` is the uninstaller's: what Nox made on this
computer (`--report FILE`) and, when the user chose so, removing it (`--remove`). An allow list
decides: Nox's own folders and the files it names. The vault and the clips are never touched,
links are never followed, and whatever else lies around stays.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import stat
import sys
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from nox.core.config import ConfigError, NoxConfig, load_config
from nox.data.backup import (
    BackupError,
    BackupInfo,
    archive_of,
    backup_files,
    database_in_use,
    is_valid_backup,
    list_archives,
    purge_backups,
)
from nox.data.backup_files import extract_files, is_complete, read_summary, sources_for
from nox.data.backup_service import MIN_KEPT, BackupManager
from nox.data.recovery import (
    DAMAGED_DIR,
    DELETIONS_FILE,
    NOTICE_FILE,
    acknowledge,
    discard_staging,
    purge_set_aside,
    restore_backup,
    set_aside_files,
    staging_files,
)
from nox.paths import nox_home, resolve_config_paths
from nox.security.secrets import KEYRING_SERVICE

__all__ = [
    "SET_ASIDE_FOLDERS",
    "CredentialStore",
    "acknowledge_notice",
    "create_now",
    "main",
    "manager_for",
    "purge",
    "remove_data",
    "restore",
    "show_list",
    "show_status",
    "unpack_files",
]

Say = Callable[[str], None]
Confirm = Callable[[str], bool]

#: Folders next to the database that hold databases Nox moved out of the way.
SET_ASIDE_FOLDERS = (DAMAGED_DIR, "replaced")


def manager_for(config: NoxConfig) -> BackupManager:
    return BackupManager(
        Path(config.paths.database_dir) / "nox.db",
        Path(config.paths.backups_dir),
        config.backup,
        files=sources_for(config),
    )


def _line(info: BackupInfo) -> str:
    when = info.created_at.astimezone().strftime("%Y-%m-%d %H:%M")
    return f"{info.name}  {when}  {info.kind}  {info.size / 1_000_000:.1f} MB  {_holds(info)}"


def _holds(info: BackupInfo) -> str:
    summary = read_summary(archive_of(info.path))
    if summary is None:
        return "database only"
    missing = f", {summary.skipped} left out" if summary.skipped else ""
    return f"+ {summary.files} files{missing}"


def create_now(manager: BackupManager, say: Say) -> int:
    try:
        info = manager.create("manual")
    except BackupError as exc:
        say(f"No backup: {exc}")
        return 1
    say(f"Backup made: {info.path}")
    say(f"Holds: {_holds(info)}")
    return 0


def _kept_archives(manager: BackupManager) -> list[Path]:
    """Zips whose database copy has rotated away."""
    paired = {archive_of(info.path) for info in manager.backups()}
    return [zip_ for zip_ in list_archives(manager.backups_dir) if zip_ not in paired]


def show_list(manager: BackupManager, say: Say) -> int:
    backups = manager.backups()
    kept = _kept_archives(manager)
    if not backups and not kept:
        say(f"No backups in {manager.backups_dir}")
        return 0
    for info in backups:
        say(_line(info))
    for zip_ in kept:
        say(f"{zip_.name}  notes and settings only, no database copy")
    return 0


def _pick_archive(manager: BackupManager, name: str) -> Path:
    """`latest` is the newest complete zip, or the newest one when none is complete. A name is
    that of the database copy or of the zip."""
    archives = list_archives(manager.backups_dir)
    if name == "latest":
        if not archives:
            raise BackupError("there is no backup with notes and settings")
        return next((zip_ for zip_ in archives if is_complete(zip_)), archives[0])
    for zip_ in archives:
        if name in (zip_.name, zip_.name.removesuffix(".files.zip") + ".db"):
            return zip_
    raise BackupError(f"there are no notes and settings for {name!r} (see: nox backup list)")


def unpack_files(manager: BackupManager, name: str, target: Path, *, say: Say) -> int:
    """Unpack the notes and settings of a backup into a new folder; the user's own stay as they
    are."""
    try:
        archive = _pick_archive(manager, name)
        count = extract_files(archive, target)
    except BackupError as exc:
        say(f"Not unpacked: {exc}")
        return 1
    say(f"Unpacked {count} files from {archive.name} into {target}")
    say("Copy back what you need. This folder is not rotated or purged: delete it afterwards.")
    return 0


def _set_aside(manager: BackupManager) -> list[Path]:
    found: list[Path] = []
    for name in SET_ASIDE_FOLDERS:
        folder = manager.db_path.parent / name
        if folder.is_dir():
            found.extend(sorted(entry for entry in folder.iterdir() if entry.is_dir()))
    return found


def _expiry(manager: BackupManager) -> str:
    """Which copies stay past the age limit, in words."""
    policy = manager.policy
    if not policy.enabled:
        return "only the newest one you made yourself stays"
    own = min(MIN_KEPT, policy.keep_count)
    return f"the newest {own} automatic ones and the newest one you made yourself stay"


def show_status(manager: BackupManager, say: Say) -> int:
    policy = manager.policy
    say(f"Backup folder: {manager.backups_dir}")
    say(
        f"Automatic: {'on' if policy.enabled else 'off'}, every {policy.interval_hours} h, "
        f"at most {policy.keep_count} kept, deleted after {policy.max_age_days} days "
        f"({_expiry(manager)})"
    )
    backups = manager.backups()
    say(f"Backups: {len(backups)}" + (f", newest {_line(backups[0])}" if backups else ""))
    expired = manager.kept_past_age()
    if expired is not None:
        say(
            f"Kept past {policy.max_age_days} days: {expired.name} - the last complete notes and "
            "settings, until a newer zip holds the vault again"
        )
    if manager.unreadable():
        say(
            f"{NOTICE_FILE} cannot be read: no backups and no rotation until "
            "nox backup acknowledge (the file is kept aside)"
        )
    notice = manager.notice()
    if notice is not None:
        when = notice.at.astimezone().strftime("%Y-%m-%d %H:%M")
        seen = "unread" if notice.pending else "acknowledged"
        say(f"Last recovery ({seen}): {when}, database {notice.cause} -> {notice.outcome}")
        if notice.restored_from:
            say(f"  restored from {notice.restored_from}")
        if notice.set_aside:
            say(f"  the previous files are kept in {notice.set_aside}")
        if notice.pending:
            say("  read it? then: nox backup acknowledge")
    for folder in _set_aside(manager):
        say(f"Kept, never deleted automatically: {folder}")
    return 0


def acknowledge_notice(manager: BackupManager, say: Say) -> int:
    try:
        done = acknowledge(manager.db_path.parent)
    except OSError as exc:
        say(f"Not acknowledged: {type(exc).__name__}: {exc}")
        return 1
    say("Acknowledged." if done else "There is no unread notice.")
    return 0


def _pick(manager: BackupManager, name: str) -> BackupInfo:
    backups = manager.backups()
    if name == "latest":
        # Not the copy a restore itself made of the data it replaced.
        notice = manager.notice()
        # While the database is an empty stand-in, nothing made since then is "the latest".
        before = notice.at if notice is not None and notice.holds_backups else None
        for info in backups:
            if before is not None and info.created_at >= before:
                continue
            if info.kind != "pre-restore" and is_valid_backup(info.path):
                return info
        raise BackupError("there is no usable backup")
    for info in backups:
        if info.name == name:
            return info
    raise BackupError(f"there is no backup called {name!r} (see: nox backup list)")


def restore(
    manager: BackupManager, name: str, *, say: Say, confirm: Confirm, assume_yes: bool = False
) -> int:
    try:
        info = _pick(manager, name)
        say(_line(info))
        say(
            "Restoring replaces the database with this copy. What came after it is not in it; "
            "the current database is backed up first. Paired devices, nodes and recording "
            "consents have to be set up again. Notes and settings stay as they are "
            "(nox backup files unpacks them). Stop Nox before you go on."
        )
        if not assume_yes and not confirm("Restore this backup?"):
            say("Nothing was changed.")
            return 1
        notice = restore_backup(manager.db_path, manager.backups_dir, info.path)
    except BackupError as exc:
        say(f"Not restored: {exc}")
        return 1
    say(f"Restored from {info.name}. Start Nox again.")
    if notice.set_aside:
        say(f"The previous, damaged files are kept in {notice.set_aside}")
    return 0


def purge(
    manager: BackupManager,
    *,
    damaged: bool,
    say: Say,
    confirm: Confirm,
    assume_yes: bool = False,
) -> int:
    """Delete every backup - the part of "forget everything" the data folder alone may miss."""
    count = len(manager.backups())
    kept = _set_aside(manager)
    what = f"Delete all {count} backups in {manager.backups_dir}"
    if damaged and kept:
        what += f" and the {len(kept)} set-aside databases"
    if not assume_yes and not confirm(f"{what}? This cannot be undone."):
        say("Nothing was changed.")
        return 1
    try:
        removed = purge_backups(manager.backups_dir)
        discard_staging(manager.db_path)  # a copy an interrupted restore left behind
        if damaged:
            purge_set_aside(manager.db_path)
    except OSError as exc:
        say(f"Not everything was deleted: {type(exc).__name__}: {exc}")
        return 1
    say(f"Deleted {removed} backup files.")
    if kept and not damaged:
        say(f"{len(kept)} set-aside databases are still there; --damaged deletes them too.")
    elif kept:
        say(f"Deleted {len(kept)} set-aside databases.")
    if manager.policy.enabled:
        say("While Nox runs, new backups of the current database follow.")
    return 0


# ---- what the uninstaller removes ----------------------------------------------------------------

#: Folders in Nox's own home that hold only what Nox made or downloaded.
_OWN_FOLDERS = (
    "logs",
    "cache",
    "index",
    "models",
    "tls",
    "runtime",
    "browser",
    "plugins",
    "skills",
    "mcp",
    "sandbox",
    "rl",
    "config-backups",
)
#: Files Nox names itself.
_OWN_FILES = (
    "user.yaml",
    "personality.md",
    "secrets.json",
    "secrets.lock",
    "secret_backend",
    "overlay_tokens.json",
    "privacy.json",
    "kill_switch.json",
    "voice_patience.json",
    "noxos-reclaim.json",
)
_DATABASE_FILES = (
    "nox.db",
    "nox.db-wal",
    "nox.db-shm",
    "nox.db-journal",
    NOTICE_FILE,
    f"{NOTICE_FILE}.tmp",
    DELETIONS_FILE,
    f"{DELETIONS_FILE}.tmp",
    "transcripts.json",
)


class CredentialStore(Protocol):
    """The system's password store, as far as removing Nox's entries needs it."""

    def entries(self) -> list[tuple[str, str]]:
        """`(target, user name)` of every generic entry."""

    def delete(self, target: str) -> None: ...


def _saved_entries() -> dict[str, tuple[str, ...]]:
    """Service -> the name prefixes Nox saves under it. The node's entries only while its folder
    goes too: a node kept elsewhere (`NOX_NODE_HOME`) keeps its key."""
    from nox.node.device.cli.runtime import KEYRING_SERVICE as NODE_SERVICE  # noqa: PLC0415
    from nox.node.device.home import HOME_ENV  # noqa: PLC0415
    from nox.node.device.obs import OBS_SECRET  # noqa: PLC0415

    services: dict[str, tuple[str, ...]] = {KEYRING_SERVICE: (f"{KEYRING_SERVICE}/",)}
    if not os.environ.get(HOME_ENV, "").strip():
        obs = OBS_SECRET.split("/", 1)[0] + "/"
        services[NODE_SERVICE] = (f"{KEYRING_SERVICE}/", obs)
    return services


def _is_noxs(target: str, user: str, services: dict[str, tuple[str, ...]]) -> bool:
    """An entry `KeyringSecretStore` wrote: the target is the service, or `<name>@<service>` for
    the second and later names of one service."""
    return any(
        user.startswith(prefixes) and target in (service, f"{user}@{service}")
        for service, prefixes in services.items()
    )


class _WindowsCredentials:
    """Credential Manager through `advapi32`."""

    def __init__(self) -> None:
        import ctypes  # noqa: PLC0415
        from ctypes import wintypes  # noqa: PLC0415

        class Credential(ctypes.Structure):
            _fields_ = (
                ("flags", wintypes.DWORD),
                ("type", wintypes.DWORD),
                ("target", wintypes.LPWSTR),
                ("comment", wintypes.LPWSTR),
                ("written", wintypes.FILETIME),
                ("size", wintypes.DWORD),
                ("blob", ctypes.c_void_p),
                ("persist", wintypes.DWORD),
                ("attribute_count", wintypes.DWORD),
                ("attributes", ctypes.c_void_p),
                ("alias", wintypes.LPWSTR),
                ("user", wintypes.LPWSTR),
            )

        self._ctypes = ctypes
        self._credential = ctypes.POINTER(Credential)
        self._api: Any = ctypes.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined,unused-ignore]

    def entries(self) -> list[tuple[str, str]]:
        ctypes = self._ctypes
        count = ctypes.c_uint32()
        found = ctypes.POINTER(self._credential)()
        if not self._api.CredEnumerateW(None, 0, ctypes.byref(count), ctypes.byref(found)):
            error = ctypes.get_last_error()  # type: ignore[attr-defined,unused-ignore]
            if error == 1168:  # nothing stored at all
                return []
            raise OSError(error, "the password store cannot be read")
        try:
            return [
                (found[i].contents.target or "", found[i].contents.user or "")
                for i in range(count.value)
                if found[i].contents.type == 1  # generic
            ]
        finally:
            self._api.CredFree(found)

    def delete(self, target: str) -> None:
        if not self._api.CredDeleteW(target, 1, 0):
            raise OSError(self._ctypes.get_last_error(), "the entry cannot be deleted")  # type: ignore[attr-defined,unused-ignore]


def _credential_store() -> CredentialStore | None:
    return _WindowsCredentials() if sys.platform == "win32" else None


def _default_home() -> Path:
    """Where Nox lives when nobody chose a folder: only what is inside goes as a whole folder."""
    appdata = os.environ.get("APPDATA", "").strip()
    return Path(appdata) / "Nox" if appdata else nox_home()


def _local_dir() -> Path | None:
    base = os.environ.get("LOCALAPPDATA", "").strip()
    return Path(base) / "Nox" if base else None


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _inside(path: Path, parent: Path) -> bool:
    return path.resolve().is_relative_to(parent.resolve())


@dataclass(frozen=True)
class _Targets:
    #: Removed with all they hold.
    folders: tuple[Path, ...]
    #: Single files with a name Nox gave them.
    files: tuple[Path, ...]
    #: The user's own: the vault and the clips.
    protected: tuple[Path, ...]
    #: Folders of Nox's that are somewhere else, and so stay.
    elsewhere: tuple[Path, ...]
    #: Removed when nothing is left in them.
    emptied: tuple[Path, ...]

    def files_to_remove(self) -> Iterator[Path]:
        """Every file that would go: links and protected places are passed over."""
        stack = [*self.folders, *self.files]
        while stack:
            path = stack.pop()
            if _is_link(path) or any(_inside(path, p) for p in self.protected):
                continue
            if path.is_dir():
                with contextlib.suppress(OSError):
                    stack.extend(path.iterdir())
            elif path.is_file():
                yield path


def _targets(
    config: NoxConfig, *, home: Path, default_home: Path, local_dir: Path | None
) -> _Targets:
    paths = config.paths
    data, database = Path(paths.data_dir), Path(paths.database_dir)
    backups_dir = Path(paths.backups_dir)
    bases = list(dict.fromkeys((home, data)))
    named = [base / name for base in bases for name in _OWN_FOLDERS]
    named += [Path(p) for p in (paths.logs_dir, paths.cache_dir, paths.index_dir)]
    folders: list[Path] = []
    elsewhere: list[Path] = []
    for folder in dict.fromkeys(named):
        if folder.is_dir():
            whole = _inside(folder, default_home) and folder.resolve() != default_home.resolve()
            (folders if whole else elsewhere).append(folder)
    if local_dir is not None and not os.environ.get("NOX_NODE_HOME", "").strip():
        folders.append(local_dir / "node")

    files = [base / name for base in bases for name in _OWN_FILES]
    files += [database / name for name in _DATABASE_FILES]
    files += database.glob(f"{NOTICE_FILE}.unreadable-*")
    files += database.glob(f"{DELETIONS_FILE}.unreadable-*")
    files += backup_files(backups_dir)
    files += staging_files(database / "nox.db")
    files += set_aside_files(database / "nox.db")
    if local_dir is not None:
        files.append(local_dir / "startup-error.log")

    clips = config.clips
    protected = [
        Path(paths.vault_dir),
        Path(clips.library_root),
        Path(clips.export_root),
        Path(clips.quarantine_root),
        Path(clips.watch_dir),
        *(base / "vault" for base in bases),
        *(base / "data" for base in bases),
    ]
    emptied = [database, backups_dir, *bases]
    if local_dir is not None:
        emptied.append(local_dir)
    return _Targets(
        folders=tuple(folders),
        files=tuple(files),
        protected=tuple(protected),
        elsewhere=tuple(elsewhere),
        emptied=tuple(
            p for p in emptied if _inside(p, default_home) or (local_dir and _inside(p, local_dir))
        ),
    )


def _unlink(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except PermissionError:
        os.chmod(path, stat.S_IWRITE)  # read-only, as version control leaves its files
        path.unlink(missing_ok=True)


def _remove_empty(folder: Path) -> None:
    """`folder` and everything in it that holds nothing any more."""
    if _is_link(folder) or not folder.is_dir():
        return
    with contextlib.suppress(OSError):
        for child in folder.iterdir():
            _remove_empty(child)
        folder.rmdir()


def remove_data(
    config: NoxConfig,
    *,
    home: Path,
    default_home: Path,
    local_dir: Path | None,
    credentials: CredentialStore | None,
    say: Say,
) -> int:
    """Remove what Nox made. 0: all of it, 1: not all of it, 2: nothing (Nox is running)."""
    database = Path(config.paths.database_dir) / "nox.db"
    if database.is_file():
        with contextlib.suppress(BackupError):  # a damaged file is not one that is open
            if database_in_use(database):
                say("Nox is still running. Quit it first; nothing was removed.")
                return 2
    targets = _targets(config, home=home, default_home=default_home, local_dir=local_dir)
    failed: list[str] = []
    for file in list(targets.files_to_remove()):
        try:
            _unlink(file)
        except OSError as exc:
            failed.append(f"{file}: {type(exc).__name__}")
    for folder in targets.folders:
        _remove_empty(folder)
    with contextlib.suppress(OSError):
        purge_set_aside(database)  # the set-aside folders that are empty now
    for folder in targets.emptied:
        with contextlib.suppress(OSError):  # something is still in it
            folder.rmdir()
    if credentials is not None:
        try:
            services = _saved_entries()
            for target, user in credentials.entries():
                if _is_noxs(target, user, services):
                    credentials.delete(target)
        except OSError as exc:
            failed.append(f"password store: {exc}")
    for folder in targets.elsewhere:
        say(f"Kept, because it is outside Nox's own folder: {folder}")
    for line in failed:
        say(f"Not removed: {line}")
    return 1 if failed else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m nox.data.backup_cli")
    parser.add_argument("command", choices=["uninstall-data"])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--report", type=Path, help="write size and place of the data to this file")
    mode.add_argument("--remove", action="store_true")
    args = parser.parse_args(argv)

    def say(line: str) -> None:
        print(line)  # noqa: T201 - the terminal and the uninstaller's log

    try:
        config = load_config(*resolve_config_paths())
    except (ConfigError, OSError) as exc:
        say(f"The settings cannot be read, so nothing is removed: {exc}")
        return 2
    # Where the folders are has to be known, or the vault might not be where it is protected.
    if any(
        w.layer == "user" and (w.kind == "unreadable" or w.key.startswith("paths"))
        for w in config.warnings
    ):
        say("The settings cannot be read completely, so nothing is removed.")
        return 2
    home, default_home, local_dir = nox_home(), _default_home(), _local_dir()
    if args.remove:
        return remove_data(
            config,
            home=home,
            default_home=default_home,
            local_dir=local_dir,
            credentials=_credential_store(),
            say=say,
        )
    targets = _targets(config, home=home, default_home=default_home, local_dir=local_dir)
    size = 0
    for file in targets.files_to_remove():
        with contextlib.suppress(OSError):
            size += file.stat().st_size
    args.report.write_text(f"{size / 1_000_000:.1f} MB\n{home}\n", encoding="utf-8-sig")
    return 0


if __name__ == "__main__":
    sys.exit(main())
