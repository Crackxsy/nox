"""The release train's small tools (docs/RELEASES.md, "Release train"). Standard library only,
so the release workflow runs it before anything is installed (`python -I`).

    python scripts/release_train.py show
    python scripts/release_train.py set 0.7.0rc1
    python scripts/release_train.py check-tag v0.7.0-rc1 --prerelease true
    python scripts/release_train.py rehearsal-version
    python scripts/release_train.py tag-of 0.7.0rc1
    python scripts/release_train.py cut-changelog --date 2026-12-14

Nox's version is written in one place, `src/nox/__init__.py`, in one of three stages:

    development       X.Y.Z.devN   on develop; never tagged, never released
    release candidate X.Y.ZrcN     tag vX.Y.Z-rcN, published as a GitHub pre-release
    release           X.Y.Z        tag vX.Y.Z

Nothing here creates a tag, publishes or signs anything: it reads and writes two files of the
checkout (`__init__.py` and `CHANGELOG.md`).
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
_NUMBER = r"(?:0|[1-9]\d{0,5})"
_CORE = rf"{_NUMBER}\.{_NUMBER}\.{_NUMBER}"
_VERSION = re.compile(rf"^({_CORE})(?:(?:rc({_NUMBER}))|(?:\.dev({_NUMBER})))?$")
_TAG = re.compile(rf"^v({_CORE})(?:-rc({_NUMBER}))?$")
_ASSIGNMENT = re.compile(r'^__version__\s*=\s*"([^"]*)"', re.MULTILINE)
#: The candidate number a rehearsal (the release workflow's dry run) uses. A real one starts at 1.
REHEARSAL_CANDIDATE = 0


class TrainError(Exception):
    """Stop with this message."""


def stage_of(version: str) -> str:
    """`development`, `candidate` or `release`; TrainError for any other spelling."""
    match = _VERSION.match(version)
    if match is None:
        raise TrainError(f"{version[:40]!r} is not X.Y.Z, X.Y.ZrcN or X.Y.Z.devN")
    if match[3] is not None:
        return "development"
    return "candidate" if match[2] is not None else "release"


def base_of(version: str) -> str:
    stage_of(version)
    return _VERSION.match(version)[1]  # type: ignore[index]


def tag_of(version: str) -> str:
    """The tag a candidate or a release gets. A development version has none."""
    stage = stage_of(version)
    if stage == "development":
        raise TrainError(f"{version} is a development version: it is never tagged or released")
    match = _VERSION.match(version)
    assert match is not None
    return f"v{match[1]}-rc{match[2]}" if stage == "candidate" else f"v{match[1]}"


def _init_file(repo: Path) -> Path:
    return repo / "src" / "nox" / "__init__.py"


def read_version(repo: Path) -> str:
    found = _ASSIGNMENT.search(_init_file(repo).read_text(encoding="utf-8"))
    if found is None:
        raise TrainError("src/nox/__init__.py has no __version__")
    return found[1]


def set_version(repo: Path, version: str) -> None:
    stage_of(version)
    path = _init_file(repo)
    text, count = _ASSIGNMENT.subn(f'__version__ = "{version}"', path.read_text(encoding="utf-8"))
    if count != 1:
        raise TrainError("src/nox/__init__.py must assign __version__ exactly once")
    path.write_bytes(text.encode("utf-8"))


def check_tag(repo: Path, tag: str, prerelease: bool) -> str:
    """A tag may be released only when it names exactly the version in the checkout, in one of
    the two released stages, and is marked on GitHub as what it is: a candidate that is not
    marked "pre-release" would become `releases/latest`, which every installation follows."""
    match = _TAG.match(tag)
    if match is None:
        raise TrainError(f"{tag[:40]!r} is not a release tag (vX.Y.Z or vX.Y.Z-rcN)")
    candidate = match[2]
    if candidate is not None and int(candidate) == REHEARSAL_CANDIDATE:
        raise TrainError(f"{tag} is the rehearsal's number; real candidates start at 1")
    version = read_version(repo)
    if tag != tag_of(version):
        raise TrainError(
            f"tag {tag} does not match src/nox/__init__.py ({version}, tag {tag_of(version)})"
        )
    if prerelease != (candidate is not None):
        wanted = "must" if candidate is not None else "must not"
        raise TrainError(f"{tag} {wanted} be marked as a pre-release on GitHub")
    return version


def rehearsal_version(version: str) -> str:
    """What the dry run pretends to cut: a development version becomes a candidate `rc0` (no
    real one is numbered 0); a candidate or a release stays as it is."""
    if stage_of(version) == "development":
        return f"{base_of(version)}rc{REHEARSAL_CANDIDATE}"
    return version


# ---- the changelog -------------------------------------------------------------------------------

_UNRELEASED = "## [Unreleased]\n"
_SECTION = re.compile(rf"^## \[({_CORE})\]", re.MULTILINE)
_UNRELEASED_LINK = re.compile(r"^\[Unreleased\]: (\S+)/compare/\S+\.\.\.HEAD$", re.MULTILINE)


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def changelog_is_due(text: str, version: str) -> bool:
    """Whether there is something to cut: no section for `version` yet, and entries under
    Unreleased (right after a release there are none)."""
    if re.search(rf"^## \[{re.escape(version)}\]", text, re.MULTILINE):
        return False
    rest = text.partition(_UNRELEASED)[2]
    following = _SECTION.search(rest)
    return bool(re.search(r"^\s*[-*] ", rest[: following.start() if following else None], re.M))


def cut_changelog(text: str, version: str, date: str) -> str:
    """`text` with everything under `## [Unreleased]` moved to `## [version] - date`, an empty
    Unreleased section above it, and the two comparison links updated. Done once per release,
    for the release itself; its candidates carry the entries under Unreleased."""
    if stage_of(version) != "release":
        raise TrainError(f"the changelog is cut for a release, not for {version}")
    try:
        dt.date.fromisoformat(date)
    except ValueError:
        raise TrainError(f"{date[:20]!r} is not a date YYYY-MM-DD") from None
    if text.count(_UNRELEASED) != 1:
        raise TrainError("CHANGELOG.md needs exactly one '## [Unreleased]' heading")
    if re.search(rf"^## \[{re.escape(version)}\]", text, re.MULTILINE):
        raise TrainError(f"CHANGELOG.md already has a section for {version}")
    head, rest = text.split(_UNRELEASED)
    following = _SECTION.search(rest)
    if following is None:
        raise TrainError("CHANGELOG.md has no earlier release to compare with")
    previous = following[1]
    if _numbers(version) <= _numbers(previous):
        raise TrainError(f"{version} is not newer than {previous}")
    entries = rest[: following.start()].strip("\n")
    if not re.search(r"^\s*[-*] ", entries, re.MULTILINE):
        raise TrainError("there is nothing under Unreleased to release")
    link = _UNRELEASED_LINK.search(rest)
    if link is None:
        raise TrainError("CHANGELOG.md has no '[Unreleased]: .../compare/...HEAD' link")
    base = link[1]
    links = (
        f"[Unreleased]: {base}/compare/v{version}...HEAD\n"
        f"[{version}]: {base}/compare/v{previous}...v{version}"
    )
    tail = rest[following.start() :]
    tail = _UNRELEASED_LINK.sub(lambda _match: links, tail, count=1)
    return f"{head}{_UNRELEASED}\n## [{version}] - {date}\n\n{entries}\n\n{tail}"


# ---- the command line ----------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Nox's release train (docs/RELEASES.md).")
    parser.add_argument("--repo", type=Path, default=REPO, help="the checkout to work on")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("show", help="the version, its stage and its tag")
    commands.add_parser("set", help="write the version").add_argument("version")
    check = commands.add_parser("check-tag", help="refuse a tag that must not be released")
    check.add_argument("tag")
    check.add_argument("--prerelease", required=True, choices=("true", "false"))
    commands.add_parser("rehearsal-version", help="what the dry run pretends to cut")
    commands.add_parser("tag-of", help="the tag of a version").add_argument("version")
    cut = commands.add_parser("cut-changelog", help="move Unreleased to a release section")
    cut.add_argument("--version", help="default: the checkout's version")
    cut.add_argument("--date", help="default: today (UTC)")
    cut.add_argument(
        "--if-due",
        action="store_true",
        help="do nothing, successfully, when there is nothing to cut (for the dry run)",
    )
    return parser


def _run(args: argparse.Namespace) -> str:
    repo: Path = args.repo
    if args.command == "show":
        version = read_version(repo)
        stage = stage_of(version)
        tag = "none" if stage == "development" else tag_of(version)
        return f"version={version}\nstage={stage}\ntag={tag}"
    if args.command == "set":
        set_version(repo, args.version)
        return f"src/nox/__init__.py: {args.version} ({stage_of(args.version)})"
    if args.command == "check-tag":
        version = check_tag(repo, args.tag, args.prerelease == "true")
        return f"{args.tag} matches {version}"
    if args.command == "rehearsal-version":
        return rehearsal_version(read_version(repo))
    if args.command == "tag-of":
        return tag_of(args.version)
    version = args.version or read_version(repo)
    date = args.date or dt.datetime.now(dt.UTC).date().isoformat()
    path = repo / "CHANGELOG.md"
    text = path.read_text(encoding="utf-8")
    if args.if_due and not changelog_is_due(text, version):
        return f"CHANGELOG.md: nothing to cut for {version}"
    path.write_bytes(cut_changelog(text, version, date).encode("utf-8"))
    return f"CHANGELOG.md: [{version}] - {date}"


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        print(_run(args))
    except (TrainError, OSError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
