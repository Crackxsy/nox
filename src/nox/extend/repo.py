"""The git half of a proposal, and nothing else.

The coding session never works in the user's checkout. It gets a throwaway folder below it, holding
the committed files and an empty `.git` of its own, and afterwards only the *contents* of files are
taken from there into a new branch: no `.git`, no links, no submodules, nothing the user's checkout
ignores. A repository whose git settings or hooks could be fed from files in the checkout is refused
(`unsupported`): a merged proposal would change them. The commit is put together with git's
low-level commands, so the user's checkout - its files, its index and the branch it is on - is never
touched, and nothing the session wrote can configure a git command that Nox runs.

That is the whole surface: there is deliberately no checkout, no merge, no push, no reset and no
branch deletion. Everything destructive is left to the person who reads the diff, because the point
of proposing on a branch is that nothing is lost if the proposal is bad.

Arguments go to the subprocess as a list, never through a shell. No hook is run, and no signing
program. Files are copied out as the blobs git holds, so no filter runs.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import re
import shutil
import stat
import tempfile
from collections.abc import Callable, Iterable
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from nox.util.proc import end_process

__all__ = [
    "SESSION_DIR",
    "Diff",
    "GitError",
    "Taken",
    "branch_name",
    "current_branch",
    "diff_stat",
    "export",
    "folder_within",
    "head",
    "is_dirty",
    "is_repository",
    "keep_session_files",
    "open_session_folder",
    "remove_session_folder",
    "run_git",
    "take_over",
    "unsupported",
]

#: A branch name git will accept and a human can read. Anything else becomes a hyphen.
_UNSAFE = re.compile(r"[^a-z0-9/_-]+")
GIT_TIMEOUT_S = 60.0

#: Where the throwaway folders of the coding sessions are, below the checkout: the coding plugin
#: only works inside its configured roots. It ignores itself, so git never shows it.
SESSION_DIR = ".nox-proposals"

#: Set on every command: nothing the repository's configuration could start runs on its own.
_SAFE = tuple(
    argument
    for setting in (
        f"core.hooksPath={os.devnull}",
        "core.fsmonitor=false",
        "commit.gpgSign=false",
        "gc.auto=0",
        "maintenance.auto=false",
    )
    for argument in ("-c", setting)
)
#: Objects handed to one command at once.
_BLOBS_PER_CALL = 100
_LINK, _GITLINK = "120000", "160000"
#: Names git itself refuses inside a tree: `.git`, also the way NTFS and HFS would read it.
_GIT_NAMES = frozenset({".git", "git~1"})
_LEFT_OUT_NAMES = frozenset({".gitmodules"})


class GitError(Exception):
    """A git command that did not succeed. Carries what git said, which is usually the answer."""


async def _execute(
    command: list[str],
    *,
    timeout_s: float,
    stdin: bytes | None = None,
    env: dict[str, str] | None = None,
) -> tuple[int, bytes, bytes]:
    process = await asyncio.create_subprocess_exec(
        *command,
        stdin=asyncio.subprocess.DEVNULL if stdin is None else asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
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


async def _git_bytes(
    repository: Path,
    *arguments: str,
    timeout_s: float = GIT_TIMEOUT_S,
    stdin: bytes | None = None,
    env: dict[str, str] | None = None,
    also_ok: int = 0,
) -> bytes:
    code, out, err = await _execute(
        ["git", *_SAFE, "-C", str(repository), *arguments],
        timeout_s=timeout_s,
        stdin=stdin,
        env=env,
    )
    if code not in (0, also_ok):
        raise _failed(arguments[0], code, err)
    return out


async def run_git(repository: Path, *arguments: str, timeout_s: float = GIT_TIMEOUT_S) -> str:
    """One git command in `repository`. Returns stdout; raises `GitError` with stderr."""
    out = await _git_bytes(repository, *arguments, timeout_s=timeout_s)
    return out.decode("utf-8", errors="replace")


async def is_repository(path: Path) -> bool:
    if not await asyncio.to_thread(path.is_dir):
        return False
    try:
        return (await run_git(path, "rev-parse", "--is-inside-work-tree")).strip() == "true"
    except (GitError, OSError):
        return False


async def current_branch(repository: Path) -> str:
    return (await run_git(repository, "rev-parse", "--abbrev-ref", "HEAD")).strip()


async def head(repository: Path) -> str:
    """The commit that is checked out."""
    return (await run_git(repository, "rev-parse", "--verify", "HEAD")).strip()


async def folder_within(repository: Path) -> str:
    """Where `repository` lies below the top folder of its repository; empty at the top."""
    return (await run_git(repository, "rev-parse", "--show-prefix")).strip()


async def is_dirty(repository: Path) -> bool:
    """Whether the checkout holds work git has not committed: changed, staged or new files."""
    out = await run_git(repository, "status", "--porcelain", "--untracked-files=normal")
    return bool(out.strip())


async def _tree(repository: Path, commit: str) -> list[tuple[str, str, str]]:
    """`(mode, object, path)` of every entry of `commit`."""
    listing = await run_git(repository, "ls-tree", "-r", "-z", "--full-tree", commit)
    entries = []
    for line in listing.split("\0"):
        meta, tab, path = line.partition("\t")
        if tab:
            mode, _kind, sha = meta.split(" ")
            entries.append((mode, sha, path))
    return entries


async def unsupported(repository: Path) -> str:
    """Why this repository cannot take proposals, or an empty string."""
    entries = await _tree(repository, "HEAD")
    if any(mode == _GITLINK for mode, _sha, _path in entries):
        return "has submodules, which proposals do not support"
    if any(path.split("/")[0] == SESSION_DIR for _mode, _sha, path in entries):
        return f"has committed files in {SESSION_DIR}, which proposals need for themselves"
    listed = await run_git(
        repository, "config", "--no-includes", "--show-scope", "--name-only", "-z", "--list"
    )
    fields = listed.split("\0")
    own = [n for scope, n in zip(fields[::2], fields[1::2], strict=False) if scope != "global"]
    if any(n.startswith(("include.", "includeif.")) for n in own):
        return (
            "has include or includeIf in its git config, so files that a proposal could change "
            "may be part of its settings; put those settings into the config itself"
        )
    # Without `_SAFE`: its own `core.hooksPath` would be the answer.
    code, out, err = await _execute(
        ["git", "-C", str(repository), "rev-parse", "--git-path", "hooks"],
        timeout_s=GIT_TIMEOUT_S,
    )
    if code != 0:
        raise _failed("rev-parse", code, err)
    hooks = out.decode("utf-8", errors="replace").strip()
    if await asyncio.to_thread(_hooks_in_checkout, repository, hooks):
        return (
            "has git hooks inside the checkout (core.hooksPath or a link), where a proposal could "
            "change them; proposals need them outside"
        )
    return ""


def _hooks_in_checkout(repository: Path, hooks: str) -> bool:
    """Whether the hooks folder, or a hook in it, is or leads to a place in the checkout outside
    `.git`; as named and with links followed."""

    def inside(path: Path, top: Path) -> bool:
        return path.is_relative_to(top) and not path.is_relative_to(top / ".git")

    named = Path(os.path.abspath(repository / hooks))
    top = repository.resolve()
    if inside(named, Path(os.path.abspath(repository))) or inside(named.resolve(), top):
        return True
    return named.is_dir() and any(inside(hook.resolve(), top) for hook in named.iterdir())


# ---- the copy --------------------------------------------------------------------------------


def _git_name(name: str) -> bool:
    return name.casefold().rstrip(". ") in _GIT_NAMES


async def export(repository: Path, target: Path, commit: str = "HEAD") -> None:
    """The files of `commit`, without `.git` and without anything untracked or ignored, written
    below `target`.

    Each is the blob git holds: no filter and no conversion runs, a link becomes a plain file
    with its target as text, and a submodule is left out.
    """
    entries = [entry for entry in await _tree(repository, commit) if entry[0] != _GITLINK]
    for _mode, _sha, path in entries:
        parts = PurePosixPath(path).parts
        if PurePosixPath(path).is_absolute() or ".." in parts or any(map(_git_name, parts)):
            raise GitError(f"a committed path cannot be copied: {path!r}")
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
        try:
            with file.open("xb") as handle:  # two names this file system takes for one
                handle.write(batch[end + 1 : end + 1 + size])
        except FileExistsError as exc:
            raise GitError(f"two committed paths are one file here: {path!r}") from exc
        if mode == "100755":
            file.chmod(0o755)
        at = end + 1 + size + 1


def _is_link(path: Path) -> bool:
    return os.path.islink(path) or os.path.isjunction(path)


async def open_session_folder(repository: Path, commit: str, name: str) -> Path:
    """A new folder for one coding session: the files of `commit` and an empty `.git`, so that the
    session's tools take it, and not the checkout around it, for their project."""
    home = repository / SESSION_DIR
    if _is_link(home):
        raise GitError(f"{home} is a link; remove it")
    folder = home / name
    try:
        folder.mkdir(parents=True)
        (home / ".gitignore").write_text("*\n", encoding="utf-8")
        await _git_bytes(repository, "init", "--quiet", "--template=", str(folder))
        await export(repository, folder, commit)
    except BaseException:
        remove_session_folder(folder)
        raise
    return folder


def remove_session_folder(folder: Path) -> None:
    """Delete one session's folder, and the folder around them once no other is left."""
    shutil.rmtree(folder, onexc=_writable_again)
    home = folder.parent
    with contextlib.suppress(OSError):
        if [entry.name for entry in home.iterdir()] == [".gitignore"]:
            (home / ".gitignore").unlink()
            home.rmdir()


def _writable_again(function: Callable[[str], object], path: str, _error: BaseException) -> None:
    """Git leaves its objects read-only, which Windows does not delete."""
    with contextlib.suppress(OSError):
        if not _is_link(Path(path)):
            os.chmod(path, os.stat(path).st_mode | stat.S_IWUSR)
        function(path)


def keep_session_files(folder: Path) -> Path:
    """Copy the plain files of a session's folder into a fresh one beside it, and delete the
    folder. For work that could not be taken over: the session may have written git settings that
    run programs for whoever opens its folder, so the copy holds no link and nothing under a git
    name, and a file named `HEAD`, which can make a folder a repository by itself, is renamed.
    """
    home = folder.parent
    if _is_link(home):
        raise GitError(f"{home} is a link; remove it")
    files, _links = _session_files(folder)
    kept = Path(tempfile.mkdtemp(prefix=f"{folder.name}-kept-", dir=home))
    try:
        # Written anew: what keeps the copy out of the checkout must not be the session's word.
        (home / ".gitignore").unlink(missing_ok=True)
        (home / ".gitignore").write_text("*\n", encoding="utf-8")
        for path, file in files.items():
            target = kept / path
            if target.name.casefold().rstrip(". ") == "head":
                target = target.with_name(f"{target.name}.kept")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(file, target)
    except BaseException:
        shutil.rmtree(kept, ignore_errors=True)
        raise
    remove_session_folder(folder)
    return kept


# ---- taking the session's work over ------------------------------------------------------------


class Taken(NamedTuple):
    """What came of a session's folder."""

    #: The new commit on the new branch; None when there was nothing to take.
    commit: str | None
    #: Paths that were changed or made in the folder and are not on the branch, with the reason.
    left_out: tuple[str, ...]


def _session_files(folder: Path) -> tuple[dict[str, Path], list[str]]:
    """The plain files of a session's folder by their path, and the links in it (not followed)."""
    if _is_link(folder) or not folder.is_dir():
        raise GitError("the folder the session worked in is gone")
    files: dict[str, Path] = {}
    links: list[str] = []
    for root, folders, names in os.walk(folder, followlinks=False):
        here = Path(root)
        for name in [*folders, *names]:
            path = here / name
            if _git_name(name):
                pass
            elif _is_link(path):
                links.append(path.relative_to(folder).as_posix())
            elif name in names and path.is_file():
                files[path.relative_to(folder).as_posix()] = path
        folders[:] = [n for n in folders if not _git_name(n) and not _is_link(here / n)]
    return files, links


def _blob_id(data: bytes, like: str) -> str:
    kind = hashlib.sha1 if len(like) == 40 else hashlib.sha256
    return kind(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def _compare(
    folder: Path, tree: dict[str, tuple[str, str]], commit: str
) -> tuple[dict[str, bytes], list[str], list[str]]:
    """What the folder holds that `tree` does not: new bytes by path, removed paths, links."""
    files, links = _session_files(folder)
    changed = {}
    for path, file in files.items():
        data = file.read_bytes()
        if path not in tree or _blob_id(data, commit) != tree[path][1]:
            changed[path] = data
    under_link = tuple(f"{link}/" for link in links)
    removed = [
        path
        for path in tree
        if path not in files and path not in links and not path.startswith(under_link)
    ]
    return changed, removed, links


async def _filtered(repository: Path, paths: Iterable[str]) -> set[str]:
    """Those of `paths` that the checkout's attributes send through a configured filter."""
    out = await _git_bytes(
        repository, "config", "--null", "--name-only", "--get-regexp", r"^filter\.", also_ok=1
    )
    keys = out.decode("utf-8", errors="replace").split("\0")
    names = {key[len("filter.") : key.rfind(".")] for key in keys if key.count(".") >= 2}
    wanted = "".join(f"{path}\0" for path in paths).encode("utf-8")
    if not names or not wanted:
        return set()
    out = await _git_bytes(repository, "check-attr", "-z", "--stdin", "filter", stdin=wanted)
    fields = out.decode("utf-8", errors="replace").split("\0")
    return {path for path, value in zip(fields[::3], fields[2::3], strict=False) if value in names}


async def _ignored(repository: Path, paths: list[str]) -> set[str]:
    """Those of `paths` that the checkout's ignore rules cover."""
    if not paths:
        return set()
    wanted = "".join(f"{path}\0" for path in paths).encode("utf-8")
    out = await _git_bytes(
        repository, "check-ignore", "--no-index", "-z", "--stdin", stdin=wanted, also_ok=1
    )
    return set(out.decode("utf-8", errors="replace").split("\0")) - {""}


async def take_over(repository: Path, folder: Path, base: str, branch: str, message: str) -> Taken:
    """Put what differs between `folder` and commit `base` on a new branch `branch`, as one commit
    on top of `base`. Reads the folder and writes objects and one new ref; nothing else.
    """
    tree = {path: (mode, sha) for mode, sha, path in await _tree(repository, base)}
    changed, removed, links = await asyncio.to_thread(_compare, folder, tree, base)

    why: dict[str, str] = dict.fromkeys(links, "a link")
    for path in [*changed, *removed]:
        if path in tree and tree[path][0] == _LINK and path in changed:
            why[path] = "a link"
        elif PurePosixPath(path).name.casefold() in _LEFT_OUT_NAMES:
            why[path] = "submodules"
    new = [path for path in changed if path not in tree and path not in why]
    why.update(dict.fromkeys(await _ignored(repository, new), "ignored"))
    why.update(dict.fromkeys(await _filtered(repository, changed), "goes through a git filter"))
    # A file where a folder was drops everything below it from the tree, what is held back too.
    held = [path.casefold() for path in why]
    for path in changed:
        if any(other.startswith(f"{path.casefold()}/") for other in held):
            why.setdefault(path, "would replace a folder that holds something left as it is")

    zero = "0" * len(base)
    index = [f"0 {zero}\t{path}" for path in removed if path not in why]
    for path, data in changed.items():
        if path in why:
            continue
        # `--path`: line endings as the checkout's own attributes want them.
        stored = await _git_bytes(
            repository, "hash-object", "-w", f"--path={path}", "--stdin", stdin=data
        )
        sha = stored.decode("ascii").strip()
        mode, old = tree.get(path, ("", ""))
        if sha != old:
            index.append(f"{mode or _mode_of(folder / path)} {sha}\t{path}")

    left_out = tuple(f"{path} ({reason})" for path, reason in sorted(why.items()))
    if not index:
        return Taken(None, left_out)
    commit = await _commit(repository, base, index, message)
    if commit is not None:
        # The empty old value: only ever a new branch, never a move of one that is there.
        await _git_bytes(repository, "update-ref", f"refs/heads/{branch}", commit, "")
    return Taken(commit, left_out)


def _mode_of(file: Path) -> str:
    return "100755" if os.name != "nt" and file.stat().st_mode & 0o111 else "100644"


async def _commit(repository: Path, base: str, index: list[str], message: str) -> str | None:
    """A commit of `base`'s tree with the `index` lines applied, made in an index of its own."""
    lines = "".join(f"{line}\0" for line in index).encode("utf-8")
    with tempfile.TemporaryDirectory(prefix="nox-index-") as scratch:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(scratch) / "index")}
        await _git_bytes(repository, "read-tree", base, env=env)
        await _git_bytes(repository, "update-index", "-z", "--index-info", env=env, stdin=lines)
        tree = (await _git_bytes(repository, "write-tree", env=env)).decode("ascii").strip()
    if tree == (await run_git(repository, "rev-parse", f"{base}^{{tree}}")).strip():
        return None
    made = await _git_bytes(
        repository, "commit-tree", tree, "-p", base, "-F", "-", stdin=message.encode("utf-8")
    )
    return made.decode("ascii").strip()


def branch_name(prefix: str, proposal_id: str) -> str:
    cleaned = _UNSAFE.sub("-", f"{prefix}{proposal_id}".lower()).strip("-/")
    return cleaned or f"nox/proposal/{proposal_id}"


class Diff(NamedTuple):
    """What a proposal actually changed, small enough to read in a dashboard."""

    files: list[dict[str, str]]
    summary: str


async def diff_stat(repository: Path, base: str, commit: str) -> Diff:
    """Name-status plus the short stat line between `base` and `commit`."""
    plain = ("diff", "--no-ext-diff", "--no-textconv")
    names = await run_git(repository, *plain, "--name-status", base, commit)
    stat = await run_git(repository, *plain, "--shortstat", base, commit)
    files = []
    for line in names.splitlines():
        status, _, path = line.partition("\t")
        if path:
            files.append({"change": status, "path": path})
    return Diff(files=files, summary=stat.strip())
