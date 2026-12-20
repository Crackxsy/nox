"""Privacy guard: fails when personal-looking data would become public.

This repository is public, so nothing in it may describe a real person or a real machine. The
guard looks for the *shapes* such data takes - it holds no list of anybody's names or places:

- `user-path`: a home folder that names an account (`C:\\Users\\<name>`, `/home/<name>`,
  `/Users/<name>`), unless the name is a placeholder (`<user>`, `%USERNAME%`) or one of the
  obviously made-up accounts in `PLACEHOLDER_USERS`;
- `drive-path`: an absolute Windows path outside the folders every installation has;
- `private-ip`: an address of a private home or office network;
- `email`: an e-mail address that is not a documentation, noreply or bot address;
- `author-email` / `committer-email`: a commit signed with anything but a noreply or bot address.

It checks every tracked text file and path. With `--range` (CI does this) it also checks each
commit of that range - author, committer, message and the lines the commit adds, because a value
added and removed again stays public - and with `--branch` the branch name.

A hit that is not personal data (a made-up address in a network test, upstream licence texts)
goes into `scripts/privacy_allowlist.txt`: rule, one file, the exact value pattern and a reason.
An entry that no longer matches anything fails the check, so the list stays reviewed.

Findings name the rule and the place, never the value: the CI log of a public repository is
public too. `--show` prints values for a local run.

Standard library only, so it runs before any dependency is installed.

Usage:
    python scripts/check_privacy.py
    python scripts/check_privacy.py --range origin/develop..HEAD --branch my-branch
    python scripts/check_privacy.py --ci
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import re
import subprocess
import sys
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[1]
ALLOWLIST = ROOT / "scripts" / "privacy_allowlist.txt"
#: Formats that are not text. A file of one of these is not read when it holds NUL bytes; every
#: other file is read, whatever it contains.
BINARY_SUFFIXES = frozenset(
    {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".icns", ".wav", ".mp3", ".ogg", ".mp4",
     ".woff", ".woff2", ".ttf", ".otf", ".onnx", ".bin", ".zip", ".gz", ".xz", ".pdf"}
)  # fmt: skip

#: Account names that are obviously made up or belong to a service, not to a person.
PLACEHOLDER_USERS = frozenset(
    {
        "alex", "beispiel", "default", "example", "me", "mila", "name", "nox", "nox-node", "pi",
        "public", "runner", "runneradmin", "shared", "someone", "u", "user", "username", "x",
        "you",
    }
)  # fmt: skip

#: How a path says "put your own name here": `<user>`, `{user}`, `$USER`, `%USERNAME%`, `...`.
_PLACEHOLDER_START = ("<", "{", "$", "%", "*", "[", "(", "...", "\u2026")

#: First folder below a drive that exists on every Windows installation, or plainly says that it
#: is an example.
GENERIC_DRIVE_FOLDERS = frozenset(
    {
        "example", "path", "program files", "program files (x86)", "programdata", "redacted",
        "temp", "tmp", "users", "windows",
    }
)  # fmt: skip

_SEP = r"(?:\\|/|%5[Cc]|%2[Ff])"
_NAME = r"""[^\\/\s"'`|:,;<>(){}\[\]*?%$=&#!+^~]+"""
_WINDOWS_HOME = re.compile(rf"(?i:(?<![A-Za-z])[a-z](?::|%3a){_SEP}+users{_SEP}+)")
_POSIX_HOME = re.compile(r"(?<![\w.~-])/(?:home|Users)/")
#: The same Windows home folder as WSL, Git Bash and Cygwin spell it (`/mnt/c/Users/`).
_MOUNTED_HOME = re.compile(r"(?<![\w.~-])(?:/mnt|/cygdrive)?/[A-Za-z]/(?i:users)/")
_USER_NAME = re.compile(_NAME)

_DRIVE_PATH = re.compile(
    r"""(?<![A-Za-z0-9_])[A-Za-z]:(?:\\+|/(?!/))(?P<folder>[^\\/"'`<>|*?:,;\r\n\t]*)"""
)

_OCTET = r"(?:25[0-5]|2[0-4]\d|1?\d?\d)"
_PRIVATE_IP = re.compile(
    rf"(?<![\d.])(?:10\.{_OCTET}|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.{_OCTET}\.{_OCTET}"
    r"(?![\d]|\.\d)"
)
#: The three private ranges themselves, as code that classifies addresses has to name them.
_PRIVATE_RANGES = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")

_EMAIL = re.compile(
    r"(?<![A-Za-z0-9._%+-])(?P<local>[A-Za-z0-9._%+-]+)@"
    r"(?P<domain>(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})(?![A-Za-z0-9-])"
)
#: What looks like a top-level domain but is a file or unit suffix (`icon@2x.png`).
_NOT_A_TLD = frozenset(
    {
        "css", "gif", "jpg", "js", "json", "md", "mount", "path", "png", "py", "service", "sh",
        "slice", "socket", "svg", "target", "timer", "ts", "tsx", "webp", "yaml", "yml",
    }
)  # fmt: skip
#: Domains reserved for documentation and tests (RFC 2606 and RFC 6761), and GitHub's noreply.
_PUBLIC_DOMAINS = ("example.com", "example.net", "example.org", "users.noreply.github.com")
_PUBLIC_TLDS = ("example", "invalid", "localhost", "test")
#: Addresses of services, not of people. `git@github.com` is the SSH clone URL.
_SERVICE_ADDRESSES = frozenset({"git@github.com", "support@github.com"})
_NOREPLY_LOCALS = frozenset({"noreply", "no-reply"})

#: Who may sign a commit: GitHub's noreply forms (which include every bot account), GitHub's own
#: web committer and the AI co-author address.
_COMMIT_ADDRESS = re.compile(
    r"(?i)^(?:[^@\s]+@users\.noreply\.github\.com|noreply@github\.com|noreply@anthropic\.com)$"
)


@dataclass(frozen=True, slots=True)
class Finding:
    rule: str
    where: str
    path: str  # what the allowlist matches; empty for commit metadata and branch names
    line: int
    column: int
    value: str

    def render(self, *, show: bool = False) -> str:
        place = self.where
        if self.line:
            place += f":{self.line}:{self.column}"
        return f"{place}: {self.rule}" + (f": {self.value}" if show else "")


class Match(NamedTuple):
    rule: str
    column: int
    value: str


def _user_paths(line: str) -> Iterator[Match]:
    seen: set[int] = set()
    for pattern in (_WINDOWS_HOME, _MOUNTED_HOME, _POSIX_HOME):
        for home in pattern.finditer(line):
            start = home.end()
            if start in seen or line.startswith(_PLACEHOLDER_START, start):
                continue
            name = _USER_NAME.match(line, start)
            if name is None:
                continue
            seen.add(start)
            account = name.group().rstrip(".")
            if account and account.lower() not in PLACEHOLDER_USERS:
                yield Match("user-path", home.start() + 1, line[home.start() : name.end()])


def _drive_paths(line: str) -> Iterator[Match]:
    for match in _DRIVE_PATH.finditer(line):
        folder = match.group("folder").strip().rstrip(".").lower()
        if not folder or folder.startswith(_PLACEHOLDER_START):
            continue
        if any(
            folder == known or folder.startswith(known + " ") for known in GENERIC_DRIVE_FOLDERS
        ):
            continue
        yield Match("drive-path", match.start() + 1, match.group())


def _private_ips(line: str) -> Iterator[Match]:
    for match in _PRIVATE_IP.finditer(line):
        if line[match.start() :].startswith(_PRIVATE_RANGES):
            continue
        yield Match("private-ip", match.start() + 1, match.group())


def is_public_address(local: str, domain: str) -> bool:
    """A documentation, test, noreply or service address - not somebody's mailbox."""
    domain = domain.lower()
    if domain.rsplit(".", 1)[-1] in _PUBLIC_TLDS:
        return True
    if any(domain == known or domain.endswith("." + known) for known in _PUBLIC_DOMAINS):
        return True
    if domain == "openssh.com" and local.lower().startswith("sk-"):
        return True  # the name of an OpenSSH key algorithm, not a mailbox
    return local.lower() in _NOREPLY_LOCALS or f"{local}@{domain}".lower() in _SERVICE_ADDRESSES


def _emails(line: str) -> Iterator[Match]:
    for match in _EMAIL.finditer(line):
        local, domain = match.group("local"), match.group("domain")
        if domain.rsplit(".", 1)[-1].lower() in _NOT_A_TLD or is_public_address(local, domain):
            continue
        yield Match("email", match.start() + 1, match.group())


#: The rules for text: file contents, file names, commit messages and branch names.
TEXT_RULES = (_user_paths, _drive_paths, _private_ips, _emails)


def scan_line(line: str) -> Iterator[Match]:
    for rule in TEXT_RULES:
        yield from rule(line)


def scan_text(text: str, *, where: str, path: str = "") -> list[Finding]:
    return [
        Finding(m.rule, where, path, number, m.column, m.value)
        for number, line in enumerate(text.splitlines(), start=1)
        for m in scan_line(line)
    ]


# ---- the working tree ----------------------------------------------------------------------------


def git(root: Path, *args: str) -> str:
    command = ["git", "-c", "core.quotepath=off", *args]
    done = subprocess.run(command, cwd=root, check=True, capture_output=True)  # noqa: S603
    return done.stdout.decode("utf-8", errors="replace")


def tracked_files(root: Path) -> list[str]:
    return [p for p in git(root, "ls-files", "-z").split("\0") if p]


def read_text(file: Path) -> str | None:
    """The file's text, or None for a known binary format or a file that is not there.

    NUL bytes carry no text, so they are dropped: that reads UTF-16 and UTF-32 as well, and
    leaves no way to hide a line from the guard by putting a NUL next to it."""
    try:
        data = file.read_bytes()
    except OSError:
        return None
    if b"\0" in data and file.suffix.lower() in BINARY_SUFFIXES:
        return None
    return data.replace(b"\0", b"").decode("utf-8", errors="replace")


def mask_path(path: str) -> str:
    """A file name with every hit blanked, so naming the place does not repeat the value."""
    for match in list(scan_line(path)):
        path = path.replace(match.value, "***")
    return path


class ExceptionFile(NamedTuple):
    """The exception list as a scanned file. It has to spell out the values it accepts, so the
    value column of an entry that is in force is not read again; its comments and reasons are,
    and an entry that covers nothing else in the repository fails as stale."""

    path: str = ""
    accepted: frozenset[tuple[str, str, str]] = frozenset()

    def readable(self, path: str, line: str) -> str:
        parts = line.split(" :: ")
        if path != self.path or len(parts) != 4:
            return line
        if tuple(part.strip() for part in parts[:3]) in self.accepted:
            parts[2] = ""
        return " :: ".join(parts)


NO_EXCEPTION_FILE = ExceptionFile()


def scan_tree(
    root: Path,
    files: Iterable[str] | None = None,
    exceptions: ExceptionFile = NO_EXCEPTION_FILE,
) -> list[Finding]:
    findings: list[Finding] = []
    for rel in tracked_files(root) if files is None else files:
        shown = mask_path(rel)
        findings.extend(
            Finding(m.rule, f"{shown} (file name)", rel, 0, 0, m.value) for m in scan_line(rel)
        )
        text = read_text(root / rel)
        if text is not None:
            if rel == exceptions.path:
                text = "\n".join(exceptions.readable(rel, li) for li in text.splitlines())
            findings.extend(scan_text(text, where=shown, path=rel))
    return findings


# ---- commits and branch names --------------------------------------------------------------------


class Commit(NamedTuple):
    sha: str
    author_name: str
    author_email: str
    committer_name: str
    committer_email: str
    message: str


def commits(root: Path, revisions: Iterable[str]) -> list[Commit]:
    """The commits `git log <revisions>` lists."""
    out = git(root, "log", "-z", "--format=%H%n%an%n%ae%n%cn%n%ce%n%B", *revisions, "--")
    found: list[Commit] = []
    for record in out.split("\0"):
        if record.strip():
            parts = record.split("\n", 5)
            found.append(Commit(*parts[:5], parts[5] if len(parts) > 5 else ""))
    return found


#: The `git diff` options `patch_additions` reads.
PATCH_OPTIONS = (
    "--unified=0", "--no-color", "--no-ext-diff", "--no-renames", "--src-prefix=a/",
    "--dst-prefix=b/", "--text",
)  # fmt: skip


def added_lines(root: Path, sha: str) -> Iterator[tuple[str, int, str]]:
    """`(path, line number, line)` of everything one commit adds. For a merge commit that is its
    combined diff: the files that match none of the parents, with what was written while
    resolving a conflict. `--cc` is said out loud so that no `log.diffMerges` setting of the
    machine can switch it off."""
    return patch_additions(git(root, "show", "--format=", "--cc", *PATCH_OPTIONS, sha, "--"))


#: git's C-style escapes in a quoted file name.
_C_ESCAPE = re.compile(rb"\\([0-7]{3}|.)")
_C_CHARS = {
    b"a": b"\a",
    b"b": b"\b",
    b"f": b"\f",
    b"n": b"\n",
    b"r": b"\r",
    b"t": b"\t",
    b"v": b"\v",
}


def _unescape(match: re.Match[bytes]) -> bytes:
    code = match.group(1)
    return bytes([int(code, 8) & 0xFF]) if len(code) == 3 else _C_CHARS.get(code, code)


def patch_path(name: str) -> str:
    """The file a `+++ ` line names, "" only for `/dev/null`. git puts a name with a quote, a
    backslash or a control character in C-style quotes. A name in any other shape is kept as it
    is, so that the file's lines are read in any case."""
    name = name.rstrip("\t")
    if name == "/dev/null":
        return ""
    if len(name) > 1 and name[0] == name[-1] == '"':
        name = _C_ESCAPE.sub(_unescape, name[1:-1].encode()).decode("utf-8", errors="replace")
    return name.removeprefix("b/") or name


def _text_only(held: list[tuple[str, int, str]]) -> list[tuple[str, int, str]]:
    """The added lines of a file with a binary suffix: read like any text unless they hold a NUL
    byte, the rule `read_text` applies to the tree."""
    return [] if any("\0" in line for _, _, line in held) else held


def patch_additions(patch: str) -> Iterator[tuple[str, int, str]]:
    """`(path, line number, line)` of every line a unified or combined diff adds.

    A combined diff (a merge) starts every line with one marker per parent and its hunk header
    with one `@` more than that. All markers are cut off, and a line counts as added when any of
    them says so. For a merge the file's name is read too (line 0), and its lines are read
    whatever the suffix says."""
    path, number, columns, combined = "", 0, 0, False
    held: list[tuple[str, int, str]] = []
    for line in patch.split("\n"):
        if line.startswith(("diff --git ", "diff --cc ", "diff --combined ")):
            yield from _text_only(held)
            path, columns, held = "", 0, []
            combined = not line.startswith("diff --git ")
        elif not columns and line.startswith("+++ "):
            path = patch_path(line[4:])
            if combined and path:
                yield path, 0, path
        elif line.startswith("@@"):
            header = re.match(r"(@@+) (?:-\S+ )+\+(\d+)", line)
            columns = len(header.group(1)) - 1 if header else 1
            number = int(header.group(2)) if header else 0
        elif columns:
            marks = line[:columns]
            if len(marks) < columns or marks.strip(" +"):
                continue  # a removed line, "\ No newline at end of file", the end of the patch
            if path and "+" in marks:
                text = line[columns:]
                if not combined and Path(path).suffix.lower() in BINARY_SUFFIXES:
                    held.append((path, number, text))
                else:
                    yield path, number, text.replace("\0", "")
            number += 1
    yield from _text_only(held)


def check_identity(commit_label: str, role: str, email: str) -> list[Finding]:
    if _COMMIT_ADDRESS.match(email.strip()):
        return []
    return [Finding(f"{role}-email", f"commit {commit_label} ({role})", "", 0, 0, email)]


def scan_commits(
    root: Path, revisions: Iterable[str], exceptions: ExceptionFile = NO_EXCEPTION_FILE
) -> list[Finding]:
    findings: list[Finding] = []
    for commit in commits(root, revisions):
        short = commit.sha[:12]
        findings.extend(check_identity(short, "author", commit.author_email))
        findings.extend(check_identity(short, "committer", commit.committer_email))
        findings.extend(scan_text(commit.message, where=f"commit {short} message"))
        for path, number, line in added_lines(root, commit.sha):
            place = f"commit {short} {mask_path(path)}"
            findings.extend(
                Finding(m.rule, place, path, number, m.column, m.value)
                for m in scan_line(exceptions.readable(path, line))
            )
    return findings


def scan_branch(name: str) -> list[Finding]:
    # With a leading slash a branch such as `home/<name>` reads like the path it spells.
    return [
        Finding(m.rule, "branch name", "", 0, 0, m.value)
        for m in (*scan_line(name), *_user_paths(f"/{name}"))
    ]


def has_commit(root: Path, sha: str) -> bool:
    try:
        git(root, "cat-file", "-e", f"{sha}^{{commit}}")
    except subprocess.CalledProcessError:
        return False
    return True


def ci_revisions(
    environ: Mapping[str, str], exists: Callable[[str], bool]
) -> tuple[list[str], str]:
    """What a CI run has to look at beyond the tree: the `git log` revisions that are new, and
    the branch name.

    - A pull request: the commits of its head that its base does not have. GitHub's own merge
      commit is not one of them. Towards another base than `develop` (a release) what is already
      public on `develop` is not new either.
    - A push to `develop` or a merge queue entry: the commits since the state before it.
    - A push to `main`, or no usable earlier state: the newest commit.
    """
    head = environ.get("PRIVACY_HEAD_SHA") or "HEAD"
    base = environ.get("GITHUB_BASE_REF", "")
    if base:
        released = [] if base == "develop" else ["^origin/develop"]
        return [head, f"^origin/{base}", *released], environ.get("GITHUB_HEAD_REF", "")
    branch = environ.get("GITHUB_REF_NAME", "")
    before = environ.get("PRIVACY_BEFORE_SHA", "")
    if branch != "main" and before.strip("0") and exists(before):
        return [f"{before}..{head}"], branch
    return ["-1", head], branch


# ---- exceptions ----------------------------------------------------------------------------------


class Allowed(NamedTuple):
    """One exception: which rule, in which one file, for which values, and why."""

    rule: str
    path: str
    value: str  # a glob over the found value
    reason: str


def load_allowlist(path: Path = ALLOWLIST) -> list[Allowed]:
    if not path.is_file():
        return []
    entries: list[Allowed] = []
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [part.strip() for part in line.split(" :: ")]
        if len(parts) != 4 or not all(parts):
            raise ValueError(f"{path.name}:{number}: expected `rule :: file :: value :: reason`")
        entry = Allowed(*parts)
        if any(sign in entry.path for sign in "*?["):
            raise ValueError(f"{path.name}:{number}: an exception names exactly one file")
        entries.append(entry)
    return entries


def _covers(entry: Allowed, finding: Finding) -> bool:
    return (
        entry.rule == finding.rule
        and entry.path == finding.path
        and fnmatch.fnmatchcase(finding.value, entry.value)
    )


def apply_allowlist(
    findings: Iterable[Finding], entries: list[Allowed]
) -> tuple[list[Finding], set[Allowed]]:
    """The findings no entry covers, and the entries that covered one."""
    left: list[Finding] = []
    used: set[Allowed] = set()
    for finding in findings:
        covering = [entry for entry in entries if _covers(entry, finding)]
        if covering:
            used.update(covering)
        else:
            left.append(finding)
    return left, used


def _relative(file: Path, root: Path) -> str:
    try:
        return file.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n", 1)[0])
    parser.add_argument("--root", type=Path, default=ROOT, help="repository to check")
    parser.add_argument("--allowlist", type=Path, default=None, help="exception list")
    parser.add_argument(
        "--range",
        action="append",
        default=[],
        dest="revisions",
        help="revisions for `git log` whose commits are checked too (repeatable)",
    )
    parser.add_argument("--branch", default="", help="a branch name to check")
    parser.add_argument(
        "--ci", action="store_true", help="take --range and --branch from the CI environment"
    )
    parser.add_argument("--show", action="store_true", help="print the values (never in CI)")
    args = parser.parse_args(argv)
    allowlist = args.allowlist or args.root / "scripts" / ALLOWLIST.name
    if args.ci:
        args.revisions, args.branch = ci_revisions(
            os.environ, lambda sha: has_commit(args.root, sha)
        )

    entries = load_allowlist(allowlist)
    exceptions = ExceptionFile(
        _relative(allowlist, args.root), frozenset((e.rule, e.path, e.value) for e in entries)
    )
    tree, used_by_tree = apply_allowlist(scan_tree(args.root, exceptions=exceptions), entries)
    try:
        history = scan_commits(args.root, args.revisions, exceptions) if args.revisions else []
    except subprocess.CalledProcessError:
        print("check_privacy: the commit range cannot be read - is the history fetched?")
        return 2
    history, used_by_history = apply_allowlist(history, entries)
    findings = [*tree, *history, *scan_branch(args.branch)]
    stale = [entry for entry in entries if entry not in used_by_tree | used_by_history]

    for finding in findings:
        print(finding.render(show=args.show))
    for entry in stale:
        print(f"{allowlist.name}: no longer matches anything: {entry.rule} :: {entry.path}")
    if findings or stale:
        print(
            f"check_privacy: {len(findings)} finding(s), {len(stale)} stale exception(s). "
            "Use made-up data (Alex, Springfield, example.invalid); see docs/PRIVACY_GUARD.md."
        )
        return 1
    print("check_privacy: clean.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
