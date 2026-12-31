"""The boundary: turning a path a model wrote into a path that is inside a configured root.

Everything the file tools do goes through `resolve_inside`. It is deliberately the only way in, and
it is deliberately paranoid, because the input comes from a language model and the output is handed
to the filesystem.

* **Resolved first, checked second.** `Path.resolve()` follows `..`, junctions and symlinks, so the
  check is against where the path really leads, not what it looks like. Checking the text first and
  resolving afterwards is the classic way to let `roots/../../Windows` through.
* **An empty root list means nowhere.** Not "everywhere" - that inversion is how a guard meant to
  restrict ends up permitting, and this project has one of those already: a profile's
  `filesystem_roots` is skipped when empty, which is fine there because it is a *narrowing* on top
  of this list, and reads oddly until you know that.
* **Some places are never inside**, whatever the roots say: Nox's own folders (settings, database,
  secrets, the installation), key and password files, and the user's privacy-zone paths. A root
  as wide as the user profile must not reach them.
* **The error names the setting.** "Outside the folders you configured (files.roots)" is something a
  user can act on. "Permission denied" is not.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import nox
from nox.core.config.types import expand_path
from nox.core.globbing import value_matches
from nox.security.privacy import BUILTIN_ZONES

__all__ = [
    "OutsideRootsError",
    "Protection",
    "default_protection",
    "holds_env_file",
    "holds_protected",
    "off_limits",
    "resolve_inside",
    "resolved_roots",
]

#: Folders that hold keys or credentials, wherever they are.
PRIVATE_FOLDERS = frozenset({".ssh", ".gnupg", ".aws", ".azure", ".kube"})
#: File names that hold keys, tokens or passwords, wherever they are.
ENV_FILES: tuple[str, ...] = (".env", ".env.*", "*.env")
PRIVATE_FILES: tuple[str, ...] = (
    "secrets.json",
    "id_rsa*",
    "id_dsa*",
    "id_ecdsa*",
    "id_ed25519*",
    "*.pem",
    "*.key",
    "*.pfx",
    "*.p12",
    "*.ppk",
    "*.kdbx",
    ".netrc",
    ".git-credentials",
)

#: How many entries of a folder are looked through before it counts as unchecked.
MAX_CONTENT_ENTRIES = 20_000

ZoneOf = Callable[[str], str | None]


class OutsideRootsError(Exception):
    """A path the file tools may not touch. Raised before the file is read or changed."""


def _builtin_zone(path: str) -> str | None:
    """The zone of a path by the shipped patterns, for a caller without a privacy service."""
    for zone in BUILTIN_ZONES.values():
        if any(value_matches(path, pattern) for pattern in zone.paths):
            return zone.id
    return None


@dataclass(frozen=True)
class Protection:
    """What stays out of reach inside a configured root."""

    #: Folders that are never touched, with everything below them.
    folders: tuple[Path, ...] = ()
    #: Folders below a protected one that are open all the same (the vault).
    open_folders: tuple[Path, ...] = ()
    #: The privacy zone a path belongs to, or None.
    zone_of: ZoneOf = _builtin_zone


@lru_cache(maxsize=8)
def _own_folders(home: str) -> tuple[Path, ...]:
    prefix = Path(sys.prefix).resolve()
    found = [Path(home).resolve(), Path(nox.__file__).resolve().parent, prefix]
    # The installer puts the interpreter in `runtime`, next to the application.
    if prefix.name.lower() == "runtime":
        found.append(prefix.parent)
    return tuple(found)


def default_protection(
    *,
    folders: Iterable[Path] = (),
    open_folders: Iterable[Path] = (),
    zone_of: ZoneOf | None = None,
) -> Protection:
    """Nox's home and installation, plus what the caller knows about this installation."""
    return Protection(
        folders=_own_folders(str(expand_path("${NOX_HOME}")))
        + tuple(folder.resolve() for folder in folders),
        open_folders=tuple(folder.resolve() for folder in open_folders),
        zone_of=zone_of or _builtin_zone,
    )


def resolved_roots(roots: list[str]) -> list[Path]:
    """The configured roots, expanded and resolved, skipping the ones that do not exist.

    A root that is not there yet is not an error - an external drive can be unplugged - but it is
    also not a root, because a path "inside" a missing folder cannot be checked against anything.
    """
    out: list[Path] = []
    for entry in roots:
        try:
            resolved = expand_path(entry).resolve()
        except (OSError, ValueError):
            continue
        if resolved.is_dir():
            out.append(resolved)
    return out


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _private_name(path: Path, *, env_ok: bool = False) -> bool:
    # Windows ignores trailing dots and spaces, so `.env.` is `.env`.
    parts = [part.rstrip(" .").casefold() for part in path.parts[1:]]
    if any(part in PRIVATE_FOLDERS for part in parts):
        return True
    name = parts[-1] if parts else ""
    patterns = PRIVATE_FILES if env_ok else ENV_FILES + PRIVATE_FILES
    return any(value_matches(name, pattern) for pattern in patterns)


def _refusal(path: Path, protection: Protection, *, env_ok: bool = False) -> str | None:
    """Why `path` (resolved) is off limits although it is inside a root, or None."""
    if any(":" in part for part in path.parts[1:]):
        return "names a data stream of a file"
    for folder in protection.folders:
        if not _inside(path, folder):
            continue
        opened = any(
            folder in open_folder.parents and _inside(path, open_folder)
            for open_folder in protection.open_folders
        )
        if not opened:
            return "belongs to Nox's own settings, data or installation"
    if _private_name(path, env_ok=env_ok):
        return "holds keys or passwords"
    text = path.as_posix()
    zone = protection.zone_of(text) or protection.zone_of(f"{text}/")
    if zone is not None:
        return f"is in your privacy zone {zone!r}"
    return None


def off_limits(path: Path, protection: Protection) -> str | None:
    """Why `path` (resolved, inside a root) is not to be touched or named, or None."""
    return _refusal(path, protection)


def holds_protected(path: Path, roots: list[str], protect: Protection | None = None) -> str | None:
    """Why the whole of `path` must not be moved or deleted, or None."""
    protection = protect or default_protection()
    if any(_inside(root, path) for root in resolved_roots(roots)):
        return "it is, or holds, one of the folders you configured (files.roots)"
    if any(path in folder.parents for folder in protection.folders):
        return "it holds Nox's own settings, data or installation"
    return _content_refusal(path, protection) if path.is_dir() else None


def _contents(folder: Path) -> Iterator[Path]:
    """Everything below `folder`; a link or junction is named but not followed. Raises `OSError`
    where it cannot be read and past `MAX_CONTENT_ENTRIES`."""
    seen = 0
    pending = [str(folder)]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                seen += 1
                if seen > MAX_CONTENT_ENTRIES:
                    raise OSError("too many entries")
                if entry.is_dir(follow_symlinks=False) and not os.path.isjunction(entry.path):
                    pending.append(entry.path)
                yield Path(entry.path)


def _content_refusal(folder: Path, protection: Protection) -> str | None:
    """Why something below `folder` keeps the whole of it where it is, or None. Environment
    files do not (`holds_env_file` makes the call ask)."""
    try:
        for path in _contents(folder):
            reason = _refusal(path, protection, env_ok=True)
            if reason is not None:
                return f"it holds {path.name}, which {reason}"
    except OSError:
        return "its contents cannot be checked (too many entries, or not readable)"
    return None


def holds_env_file(folder: Path) -> bool:
    """Whether a folder has an environment file in it; True when that cannot be told."""
    if not folder.is_dir():
        return False
    try:
        return any(
            value_matches(path.name.rstrip(" ."), pattern)
            for path in _contents(folder)
            for pattern in ENV_FILES
        )
    except OSError:
        return True


def resolve_inside(
    candidate: str,
    roots: list[str],
    *,
    must_exist: bool = False,
    protect: Protection | None = None,
) -> Path:
    """The resolved path, guaranteed to be inside one configured root and not protected.

    `must_exist` is for reads and moves-from; a write or a move-to may name something that is not
    there yet. Either way the *parent* has to resolve inside a root, which is what stops a write
    from creating a file through a junction that leads out.
    """
    available = resolved_roots(roots)
    if not available:
        raise OutsideRootsError(
            "no folder is configured for file access; add one to files.roots in the settings"
        )
    text = candidate.strip()
    if not text:
        raise OutsideRootsError("no path was given")
    try:
        # `strict=False`: a path that does not exist yet still resolves, and its parents are what
        # the containment check needs.
        path = expand_path(text).resolve()
    except (OSError, ValueError) as exc:
        raise OutsideRootsError(f"{candidate!r} is not a usable path") from exc

    if not any(_inside(path, root) for root in available):
        names = ", ".join(str(root) for root in available)
        raise OutsideRootsError(f"{path} is outside the folders you configured ({names})")
    reason = _refusal(path, protect or default_protection())
    if reason is not None:
        raise OutsideRootsError(f"{path} {reason}; Nox does not touch it")
    if must_exist and not path.exists():
        raise OutsideRootsError(f"{path} does not exist")
    return path
