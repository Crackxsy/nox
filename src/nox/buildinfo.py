"""Which build is running: the version and the commit it was made from.

The commit is stamped into `nox/_commit.txt` when a copy of Nox is made, so nothing ever runs
git to find it out:

* `git archive` fills in the file's placeholder itself (`.gitattributes`, `export-subst`) - the
  Linux and macOS installers, node installs and the Nox-OS image take their code that way;
* `installer/build.py` (the Windows installer) and `scripts/build_app_bundle.py` (a node's
  update) copy files and write it themselves.

In a source checkout the placeholder is still there. Then, and only then - the package sits in
`src/` of a folder with a `.git` - the checkout's own files are read (the commit it is on;
changes that are not committed are not visible in it). Everything else is said as it is:
"unknown". No folder or file name ever becomes part of what is shown.
"""

from __future__ import annotations

import contextlib
import functools
import re
from pathlib import Path

import nox

__all__ = ["SHORT", "STAMP_NAME", "UNKNOWN", "commit", "describe", "short_commit"]

STAMP_NAME = "_commit.txt"
UNKNOWN = "unknown"
#: How many characters of the commit are shown (the length the installers name releases with).
SHORT = 12
_PACKAGE = Path(__file__).resolve().parent
_COMMIT = re.compile(r"[0-9a-f]{40}")


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""


def _commit_or_none(text: str) -> str | None:
    return text if _COMMIT.fullmatch(text) else None


def _checkout_commit(package: Path) -> str | None:
    """The commit of the source checkout `package` is `src/nox` of, read from `.git`."""
    if package.parent.name != "src":
        return None  # an installed copy: never look around it
    git = package.parent.parent / ".git"
    if git.is_file():  # a linked worktree: ".git" names the folder
        pointer = _read(git)
        if not pointer.startswith("gitdir:"):
            return None
        git = git.parent / pointer.removeprefix("gitdir:").strip()
    head = _read(git / "HEAD")
    if not head.startswith("ref: "):
        return _commit_or_none(head)  # detached
    ref = head.removeprefix("ref: ")
    if not ref.startswith("refs/") or ".." in ref:
        return None
    shared = git
    if common := _read(git / "commondir"):
        shared = git / common
    for folder in (git, shared):
        if found := _commit_or_none(_read(folder / ref)):
            return found
    with contextlib.suppress(ValueError):
        for line in _read(shared / "packed-refs").splitlines():
            value, _, name = line.partition(" ")
            if name == ref:
                return _commit_or_none(value)
    return None


def find_commit(package: Path) -> str | None:
    """The 40-character commit of the copy of Nox in `package`, or None when it cannot be said."""
    stamp = _read(package / STAMP_NAME)
    return _commit_or_none(stamp) or _checkout_commit(package)


@functools.cache
def commit() -> str | None:
    """This copy's commit, looked up once: the code that is loaded stays the same."""
    return find_commit(_PACKAGE)


def short_commit() -> str:
    found = commit()
    return found[:SHORT] if found else UNKNOWN


def describe() -> str:
    """`0.7.0.dev0 (commit 1a2b3c4d5e6f)` - what `nox --version` and `nox doctor` show."""
    return f"{nox.__version__} (commit {short_commit()})"
