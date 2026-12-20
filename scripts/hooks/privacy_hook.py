"""Optional local git hook: stop personal data before it leaves the machine.

CI can only complain after a push has made something public. This hook checks the same generic
rules (`scripts/check_privacy.py`) and, in addition, a **private block list** that lives outside
every repository: one regular expression per line, case-insensitive, `#` starts a comment. Its
path is read from `NOX_PRIVATE_TERMS_FILE`. Without a usable list the hook refuses to go on - a
guard that silently does nothing is worse than none.

Nothing installs it. docs/PRIVACY_GUARD.md says how to switch it on and off.

    privacy_hook.py pre-commit                  staged lines, file names, branch, identity
    privacy_hook.py commit-msg <message file>   the commit message
    privacy_hook.py pre-push <remote> <url>     every commit and ref about to be pushed (stdin)

Findings name the place and the list line, never the matched text.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_privacy  # noqa: E402 - the sibling script with the generic rules

LIST_ENV = "NOX_PRIVATE_TERMS_FILE"
EXIT_FOUND, EXIT_SETUP = 1, 2
_NO_OBJECT = re.compile(r"0+")
_IDENTITY = re.compile(r"^(?P<name>.*?) <(?P<email>[^>]*)>")


class SetupError(Exception):
    """The block list is unusable; the git operation is aborted."""


def load_patterns(root: Path, environ: dict[str, str]) -> list[tuple[int, re.Pattern[str]]]:
    configured = environ.get(LIST_ENV, "").strip()
    if not configured:
        raise SetupError(
            f"{LIST_ENV} is not set. Point it at your private block list, a file outside every "
            "repository (docs/PRIVACY_GUARD.md)."
        )
    path = Path(configured).expanduser().resolve()
    if path.is_relative_to(root.resolve()):
        raise SetupError("the block list must live outside the repository, or it gets committed")
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise SetupError(f"the block list cannot be read ({type(exc).__name__})") from exc
    patterns: list[tuple[int, re.Pattern[str]]] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            pattern = re.compile(line, re.IGNORECASE)
        except re.error:
            raise SetupError(f"block list line {number} is not a regular expression") from None
        if pattern.search(""):
            raise SetupError(f"block list line {number} matches everything")
        patterns.append((number, pattern))
    if not patterns:
        raise SetupError("the block list has no entries")
    return patterns


class Checker:
    """Collects the findings of one hook run, already rendered without any value."""

    def __init__(self, root: Path, patterns: list[tuple[int, re.Pattern[str]]]) -> None:
        self.root = root
        self.patterns = patterns
        allowlist = root / "scripts" / check_privacy.ALLOWLIST.name
        self.allowed = check_privacy.load_allowlist(allowlist)
        self.exceptions = check_privacy.ExceptionFile(
            f"scripts/{allowlist.name}",
            frozenset((e.rule, e.path, e.value) for e in self.allowed),
        )
        self.found: list[str] = []

    def mask(self, text: str) -> str:
        for _number, pattern in self.patterns:
            text = pattern.sub("***", text)
        return check_privacy.mask_path(text)

    def private(self, text: str, where: str) -> None:
        self.found.extend(
            f"{where}: private term (block list line {number})"
            for number, pattern in self.patterns
            if pattern.search(text)
        )

    def generic(self, findings: Iterable[check_privacy.Finding]) -> None:
        left, _used = check_privacy.apply_allowlist(findings, self.allowed)
        self.found.extend(finding.render() for finding in left)

    def text(self, text: str, where: str) -> None:
        """Free text that is no file: a message or a name."""
        for number, line in enumerate(text.splitlines(), start=1):
            self.private(line, f"{where}:{number}")
        self.generic(check_privacy.scan_text(text, where=where))

    def additions(self, additions: Iterator[tuple[str, int, str]], where: str) -> None:
        named: set[str] = set()
        for path, number, line in additions:
            shown = f"{where}{self.mask(path)}"
            if path not in named:
                named.add(path)
                self.private(path, f"{shown} (file name)")
            self.private(line, f"{shown}:{number}")
            self.generic(
                check_privacy.Finding(m.rule, shown, path, number, m.column, m.value)
                for m in check_privacy.scan_line(self.exceptions.readable(path, line))
            )

    def branch(self, name: str) -> None:
        self.private(name, "branch name")
        self.generic(check_privacy.scan_branch(name))

    def identity(self, role: str, name: str, email: str, label: str) -> None:
        self.private(f"{name} <{email}>", f"{label} ({role} identity)")
        self.generic(check_privacy.check_identity(label, role, email))

    # ---- the hooks -------------------------------------------------------------------------------

    def pre_commit(self) -> None:
        for role in ("author", "committer"):
            ident = check_privacy.git(self.root, "var", f"GIT_{role.upper()}_IDENT")
            match = _IDENTITY.match(ident)
            name, email = (match.group("name"), match.group("email")) if match else (ident, "")
            self.identity(role, name, email, "next")
        patch = check_privacy.git(self.root, "diff", "--cached", *check_privacy.PATCH_OPTIONS, "--")
        self.additions(check_privacy.patch_additions(patch), "")
        # Renames and empty or binary files add no line, so every staged name is read too.
        staged = check_privacy.git(
            self.root, "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z"
        )
        for path in filter(None, staged.split("\0")):
            self.private(path, f"{self.mask(path)} (staged file name)")
        self.branch(check_privacy.git(self.root, "branch", "--show-current").strip())

    def commit_message(self, message_file: Path) -> None:
        text = message_file.read_text(encoding="utf-8", errors="replace")
        # Below the scissors line git shows the diff; comment lines never become the message.
        text = text.split("\n# ------------------------ >8 ------------------------")[0]
        kept = [line for line in text.splitlines() if not line.startswith("#")]
        self.text("\n".join(kept), "commit message")

    def pre_push(self, refs: Iterable[str]) -> None:
        for update in refs:
            parts = update.split()
            if len(parts) != 4 or _NO_OBJECT.fullmatch(parts[1]):
                continue  # nothing pushed: a deletion
            _local_ref, local_sha, remote_ref, remote_sha = parts
            self.branch(remote_ref.removeprefix("refs/heads/").removeprefix("refs/tags/"))
            if check_privacy.git(self.root, "cat-file", "-t", local_sha).strip() == "tag":
                self.text(check_privacy.git(self.root, "cat-file", "tag", local_sha), "tag object")
            known = not _NO_OBJECT.fullmatch(remote_sha) and self._exists(remote_sha)
            revisions = (
                [f"{remote_sha}..{local_sha}"] if known else [local_sha, "--not", "--remotes"]
            )
            for commit in check_privacy.commits(self.root, revisions):
                label = f"commit {commit.sha[:12]}"
                self.identity("author", commit.author_name, commit.author_email, label)
                self.identity("committer", commit.committer_name, commit.committer_email, label)
                self.text(commit.message, f"{label} message")
                self.additions(check_privacy.added_lines(self.root, commit.sha), f"{label} ")

    def _exists(self, sha: str) -> bool:
        try:
            check_privacy.git(self.root, "cat-file", "-e", f"{sha}^{{commit}}")
        except subprocess.CalledProcessError:
            return False
        return True


def main(argv: list[str] | None = None, *, root: Path | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    mode = arguments[0] if arguments else ""
    if mode not in ("pre-commit", "commit-msg", "pre-push") or (
        mode == "commit-msg" and len(arguments) < 2
    ):
        print("usage: privacy_hook.py pre-commit | commit-msg <file> | pre-push <remote> <url>")
        return EXIT_SETUP
    try:
        top = root or Path(check_privacy.git(Path.cwd(), "rev-parse", "--show-toplevel").strip())
        checker = Checker(top, load_patterns(top, dict(os.environ)))
        if mode == "pre-commit":
            checker.pre_commit()
        elif mode == "commit-msg":
            checker.commit_message(Path(arguments[1]).resolve())
        else:
            checker.pre_push(sys.stdin.read().splitlines())
    except (SetupError, OSError, ValueError, subprocess.CalledProcessError) as exc:
        reason = "git failed" if isinstance(exc, subprocess.CalledProcessError) else str(exc)
        print(f"privacy hook: aborted: {reason}", file=sys.stderr)
        return EXIT_SETUP
    for line in dict.fromkeys(checker.found):
        print(line, file=sys.stderr)
    if checker.found:
        print("privacy hook: blocked. Nothing was committed or pushed.", file=sys.stderr)
        return EXIT_FOUND
    return 0


if __name__ == "__main__":
    sys.exit(main())
