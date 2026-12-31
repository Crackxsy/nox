"""The git operations a proposal needs, and the ones it is never given.

A few verbs: read the current branch and whether anything is uncommitted, start a new branch,
commit, copy the committed files out, describe what changed, and go back - and read the
repository's git settings, to see whether they changed and to put them back. That is
the whole surface, and the absences are the point - there is no merge here, no push, no reset
--hard, no branch deletion and no tag. Nox writes a branch and stops; what happens to that branch is
a decision a person makes with their own git.

Every call names the repository explicitly (`-C`) rather than relying on a working directory, and
nothing here is ever handed a string a model wrote: the branch name is built from an identifier the
core generated, and the only free text is the commit message, which is passed as an argument rather
than through a shell. There is no shell at all - `create_subprocess_exec`, never `_shell`.

The coding session writes into the checkout, `.git` included, so what is in there is not trusted:
no hook, no filter, no signing program and no diff driver is run, whatever the settings name, and
files are copied out as the blobs git holds. `read_settings` and `restore_settings` take back what
a session changed in the settings, so that the user's own git does not run it later either.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from nox.core.logging import get_logger
from nox.util.proc import end_process

log = get_logger(__name__)

__all__ = [
    "Diff",
    "GitError",
    "Settings",
    "back_to",
    "branch_name",
    "commit_all",
    "current_branch",
    "diff_stat",
    "export",
    "filtered",
    "folder_within",
    "ignored",
    "is_dirty",
    "is_repository",
    "read_settings",
    "restore_settings",
    "run_git",
    "settings_changed",
    "start_branch",
]

#: What a proposal identifier may look like once it is part of a ref. Belt and braces: the id is
#: generated, but a ref is not a place to find out that an assumption was wrong.
SAFE_ID = re.compile(r"^[a-z0-9]{6,32}$")

GIT_TIMEOUT_S = 60.0

#: Set on every command: nothing the repository's configuration could start runs on its own, and
#: nothing is looked at inside a submodule, which has settings of its own.
_SAFE = tuple(
    argument
    for setting in (
        f"core.hooksPath={os.devnull}",
        "core.fsmonitor=false",
        "commit.gpgSign=false",
        "gc.auto=0",
        "maintenance.auto=false",
        "submodule.recurse=false",
        "diff.ignoreSubmodules=dirty",
    )
    for argument in ("-c", setting)
)
#: Paths or objects handed to one command at once.
_PATHS_PER_CALL = 50
_BLOBS_PER_CALL = 100


class GitError(Exception):
    """A git command that did not succeed. Carries what git said, which is usually the answer."""


async def _execute(
    command: list[str], *, timeout_s: float, stdin: bytes | None = None
) -> tuple[int, bytes, bytes]:
    process = await asyncio.create_subprocess_exec(
        *command,
        stdin=asyncio.subprocess.DEVNULL if stdin is None else asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(process.communicate(stdin), timeout=timeout_s)
    except TimeoutError as exc:
        raise GitError(f"git took longer than {timeout_s:.0f}s") from exc
    finally:
        await end_process(process)  # over time or cancelled: git goes with what it started
    return int(process.returncode or 0), out, err


def _failed(verb: str, code: int, err: bytes) -> GitError:
    message = err.decode("utf-8", errors="replace").strip() or f"exit {code}"
    return GitError(f"git {verb}: {message}")


async def _filter_names(repository: Path, timeout_s: float) -> list[str]:
    """The filter drivers the settings define. Reading them runs nothing."""
    code, out, err = await _execute(
        ["git", *_SAFE, "-C", str(repository), "config", "--null", "--name-only"]
        + ["--get-regexp", r"^filter\."],
        timeout_s=timeout_s,
    )
    if code == 1:  # none
        return []
    if code != 0:
        raise _failed("config", code, err)
    keys = out.decode("utf-8", errors="replace").split("\0")
    names = sorted({key[len("filter.") : key.rfind(".")] for key in keys if key.count(".") >= 2})
    if any("=" in name or "\n" in name for name in names):
        raise GitError("a git filter has a name that cannot be switched off")
    return names


async def _git_bytes(
    repository: Path,
    *arguments: str,
    timeout_s: float = GIT_TIMEOUT_S,
    stdin: bytes | None = None,
) -> bytes:
    off: list[str] = []
    for name in await _filter_names(repository, timeout_s):
        for setting in ("clean=", "smudge=", "process=", "required=false"):
            off += ["-c", f"filter.{name}.{setting}"]
    code, out, err = await _execute(
        ["git", *_SAFE, *off, "-C", str(repository), *arguments],
        timeout_s=timeout_s,
        stdin=stdin,
    )
    if code != 0:
        raise _failed(arguments[0], code, err)
    return out


async def run_git(repository: Path, *arguments: str, timeout_s: float = GIT_TIMEOUT_S) -> str:
    """One git command in `repository`. Returns stdout; raises `GitError` with stderr."""
    out = await _git_bytes(repository, *arguments, timeout_s=timeout_s)
    return out.decode("utf-8", errors="replace")


async def is_repository(repository: Path) -> bool:
    try:
        return (await run_git(repository, "rev-parse", "--is-inside-work-tree")).strip() == "true"
    except (GitError, OSError):
        return False


async def current_branch(repository: Path) -> str:
    return (await run_git(repository, "rev-parse", "--abbrev-ref", "HEAD")).strip()


async def is_dirty(repository: Path) -> bool:
    """Whether anything is changed, staged or new and not ignored."""
    status = await run_git(repository, "status", "--porcelain", "--untracked-files=normal")
    return bool(status.strip())


async def ignored(repository: Path) -> frozenset[str]:
    """What git ignores now; a folder as one entry ending in "/"."""
    listed = await run_git(
        repository, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory"
    )
    return frozenset(path for path in listed.split("\0") if path)


async def folder_within(repository: Path) -> str:
    """Where `repository` lies below the top folder of its repository; empty at the top."""
    return (await run_git(repository, "rev-parse", "--show-prefix")).strip()


async def filtered(repository: Path) -> list[str]:
    """Committed files that go through a filter. Without it (it is never run) they would be
    committed and checked out wrong, so such a checkout is not for proposals."""
    names = set(await _filter_names(repository, GIT_TIMEOUT_S))
    if not names:
        return []
    listed = await _git_bytes(repository, "ls-files", "-z")
    if not listed:
        return []
    out = await _git_bytes(repository, "check-attr", "-z", "--stdin", "filter", stdin=listed)
    fields = out.decode("utf-8", errors="replace").split("\0")
    return [path for path, value in zip(fields[::3], fields[2::3], strict=False) if value in names]


async def export(repository: Path, target: Path) -> None:
    """The committed files as they are in the index, without `.git` and without anything
    untracked or ignored, written below `target`.

    Each is the blob git holds: no filter and no conversion runs, a link becomes a plain file
    with its target as text, and a submodule is left out.
    """
    listing = await run_git(repository, "ls-files", "--stage", "-z")
    entries: list[tuple[str, str, str]] = []
    for line in listing.split("\0"):
        meta, tab, path = line.partition("\t")
        if not tab:
            continue
        mode, sha, _stage = meta.split(" ")
        if mode == "160000":
            continue
        parts = PurePosixPath(path).parts
        if PurePosixPath(path).is_absolute() or {"..", ".git"} & {p.lower() for p in parts}:
            raise GitError(f"a committed path cannot be copied: {path!r}")
        entries.append((mode, sha, path))
    for start in range(0, len(entries), _BLOBS_PER_CALL):
        chunk = entries[start : start + _BLOBS_PER_CALL]
        wanted = "".join(f"{sha}\n" for _mode, sha, _path in chunk).encode("ascii")
        out = await _git_bytes(repository, "cat-file", "--batch", stdin=wanted)
        await asyncio.to_thread(_write_blobs, target, chunk, out)


def _write_blobs(target: Path, entries: list[tuple[str, str, str]], batch: bytes) -> None:
    """`batch` is what `cat-file --batch` answered: per object a header line, then its bytes."""
    at = 0
    for mode, _sha, path in entries:
        end = batch.index(b"\n", at)
        header = batch[at:end].split(b" ")
        if len(header) != 3 or header[1] != b"blob":
            raise GitError(f"git has no file content for {path!r}")
        size = int(header[2])
        file = target / path
        if not file.resolve().is_relative_to(target.resolve()):
            raise GitError(f"a committed path cannot be copied: {path!r}")
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(batch[end + 1 : end + 1 + size])
        if mode == "100755":
            file.chmod(0o755)
        at = end + 1 + size + 1


class Settings(NamedTuple):
    """A repository's git settings at one moment."""

    repository: Path
    #: Every effective setting with where it comes from, includes followed.
    effective: tuple[str, ...]
    #: The settings files and hooks of the repository itself; None where there is none.
    files: dict[Path, bytes | None]
    hooks: Path


async def _effective(repository: Path) -> tuple[str, ...]:
    code, out, err = await _execute(
        ["git", *_SAFE, "-C", str(repository), "config", "--list", "--show-origin", "--null"],
        timeout_s=GIT_TIMEOUT_S,
    )
    if code != 0:
        raise _failed("config", code, err)
    fields = out.decode("utf-8", errors="replace").split("\0")
    # `branch.*` is left out: editors write notes there while a branch is checked out, and no
    # command here runs anything named by it.
    return tuple(
        f"{origin}\0{setting}"
        for origin, setting in zip(fields[::2], fields[1::2], strict=False)
        if not setting.startswith("branch.")
    )


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        return None


def _hook_files(hooks: Path) -> list[Path]:
    if not hooks.is_dir():
        return []
    return [p for p in hooks.iterdir() if p.is_file() and not p.name.endswith(_ASIDE)]


#: A changed settings file is not thrown away but kept beside the original under this ending.
_ASIDE = ".nox-changed"


async def read_settings(repository: Path) -> Settings:
    """What to compare against after somebody else wrote into the checkout."""
    answer = await run_git(repository, "rev-parse", "--git-dir", "--git-common-dir")
    own, common = (repository / line for line in answer.splitlines()[:2])
    hooks = common / "hooks"
    paths = [
        common / "config",
        own / "config.worktree",
        common / "info" / "attributes",
        own / "commondir",
        *_hook_files(hooks),
    ]
    if (repository / ".git").is_file():
        paths.append(repository / ".git")
    files = {path: _read(path) for path in paths}
    return Settings(repository, await _effective(repository), files, hooks)


def _differing(before: Settings) -> list[Path]:
    paths = {*before.files, *_hook_files(before.hooks)}
    found = []
    for path in sorted(paths):
        try:
            same = _read(path) == before.files.get(path)
        except OSError:
            same = False
        if not same:
            found.append(path)
    return found


async def settings_changed(before: Settings) -> bool:
    """Whether any setting, attribute file or hook is not what it was. Unreadable counts."""
    try:
        if await _effective(before.repository) != before.effective:
            return True
    except (GitError, OSError):
        return True
    # `config` is judged by what it means (above); its bytes may differ in `branch.*` alone.
    return any(path.name != "config" for path in _differing(before))


def restore_settings(before: Settings) -> None:
    """Put the repository's own settings files and hooks back; what was there is kept beside."""
    for path in _differing(before):
        original = before.files.get(path)
        with contextlib.suppress(OSError):
            if path.exists():
                path.replace(path.with_name(f"{path.name}{_ASIDE}"))
            if original is not None:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(original)


def branch_name(prefix: str, proposal_id: str) -> str:
    if not SAFE_ID.match(proposal_id):
        raise GitError(f"{proposal_id!r} is not a usable proposal id")
    return f"{prefix}{proposal_id}"


async def start_branch(repository: Path, prefix: str, proposal_id: str) -> str:
    """A new branch at the current HEAD, checked out. Never force, never over an existing one."""
    name = branch_name(prefix, proposal_id)
    await run_git(repository, "checkout", "-b", name)
    log.info("extend.branch_started", branch=name)
    return name


async def commit_all(
    repository: Path, message: str, *, never: frozenset[str] = frozenset()
) -> bool:
    """Commit whatever the session wrote. False when it wrote nothing, which is not an error.

    `never` names what was ignored before the session (`ignored`): it is the user's, and stays
    uncommitted even when the session changed what is ignored.
    """
    await run_git(repository, "add", "-A")
    if never:
        await _unstage(repository, never)
    staged = await run_git(repository, "diff", "--cached", "--name-only", "--no-renames")
    if not staged.strip():
        return False
    await run_git(repository, "commit", "--no-verify", "--no-gpg-sign", "-m", message)
    return True


async def _unstage(repository: Path, never: frozenset[str]) -> None:
    folders = tuple(path for path in never if path.endswith("/"))
    # Without rename detection: a file taken for a renamed one would not be listed as new.
    staged = await run_git(repository, "diff", "--cached", "--name-only", "--no-renames", "-z")
    theirs = [
        path
        for path in staged.split("\0")
        if path and (path in never or (folders and path.startswith(folders)))
    ]
    for start in range(0, len(theirs), _PATHS_PER_CALL):
        chunk = theirs[start : start + _PATHS_PER_CALL]
        await run_git(repository, "--literal-pathspecs", "rm", "--cached", "--quiet", "--", *chunk)


class Diff(NamedTuple):
    """What a branch changed, as data rather than a wall of text."""

    files: list[dict[str, str]]
    #: git's own one-line count: "3 files changed, 41 insertions(+), 2 deletions(-)".
    summary: str


async def diff_stat(repository: Path, against: str) -> Diff:
    """What this branch changed relative to where it started, as data rather than a wall of text."""
    plain = ("diff", "--no-ext-diff", "--no-textconv")
    names = await run_git(repository, *plain, "--name-status", f"{against}...HEAD")
    stat = await run_git(repository, *plain, "--shortstat", f"{against}...HEAD")
    files: list[dict[str, str]] = []
    for line in names.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            files.append({"change": parts[0].strip(), "path": parts[-1].strip()})
    return Diff(files=files, summary=stat.strip())


async def back_to(repository: Path, branch: str) -> None:
    """Return to where we started. Used on every path out, including the failures."""
    try:
        await run_git(repository, "checkout", branch)
    except GitError as exc:
        # Leaving the user's checkout on a proposal branch would be a surprise with consequences,
        # so this is loud even though there is nothing left to do about it here.
        log.error("extend.checkout_not_restored", branch=branch, error=str(exc))
