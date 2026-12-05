"""Private-term check: fails when one of the maintainer's own private terms (a name, a town, a
school, an employer, a machine name, ...) appears - without the repository ever containing such a
term in readable or guessable form.

`scripts/privacy_term_fingerprints.txt` holds HMAC-SHA256 fingerprints made with a secret key
(`PII_GUARD_KEY`: a GitHub Actions secret, and a variable in the maintainer's own shell). Without
the key nobody can test guessed words against the list, which a plain or salted hash would allow.

The check is only **active** with a key and at least one term. Otherwise it says so - `status`
prints `NOT ACTIVE` with the reason and `scan` exits with 3, never with success. A key that does
not match the list (`key-check`) is an error, not an inactive check. `--expect-key` (CI, wherever
the secret must be there) turns "terms are listed but there is no key" into an error too.

Every tracked text file and file name is split into words, the camelCase parts of a word and
dotted or dashed runs; with `--range` the same happens to each commit's author, committer,
message and added lines, and with `--branch` to the branch name. Only whole tokens can match: add
each part of a name, and each spelling or derived form, as a term of its own. Findings name the
place and the entry's number, never the term.

Commands (see docs/PRIVACY_GUARD.md):
    python scripts/privacy_terms.py new-key
    python scripts/privacy_terms.py add-term          # term and key are typed, never arguments
    python scripts/privacy_terms.py status
    python scripts/privacy_terms.py scan [--range A..B] [--branch NAME] [--ci]

Standard library only, so it runs before any dependency is installed.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import hmac
import os
import re
import secrets
import subprocess
import sys
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_privacy  # noqa: E402 - the sibling script: git and file reading

ROOT = Path(__file__).resolve().parents[1]
FINGERPRINTS = Path("scripts") / "privacy_term_fingerprints.txt"
KEY_ENV = "PII_GUARD_KEY"
#: A shorter key could be guessed, and with it every listed term.
MIN_KEY_CHARS = 32
#: What `key-check` is the fingerprint of; it tells a wrong key from a clean repository. It
#: contains spaces, so no token can ever equal it.
_KEY_CHECK_MESSAGE = "privacy terms key check"
_KEY_CHECK_PREFIX = "key-check: "
EXIT_FOUND, EXIT_ERROR, EXIT_NOT_ACTIVE = 1, 2, 3

#: Letters and digits only: a path or a `snake_case` name yields its parts.
_WORD_RE = re.compile(r"[^\W_]+")
#: Runs that keep dots, dashes, plus and underscores: a mail local part, a host name.
_COMPOUND_RE = re.compile(r"[\w.+-]+")
#: camelCase parts of one word.
_CAMEL_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")
_EDGE_PUNCT = ".+-_"


class SetupError(Exception):
    """The key or the fingerprint list is unusable. Never reported as a clean result."""


def normalise(token: str) -> str:
    return unicodedata.normalize("NFKC", token).casefold()


def tokens(text: str) -> Iterator[tuple[str, int]]:
    """`(normalised token, offset)` of every word, camelCase part and compound run."""
    for match in _WORD_RE.finditer(text):
        word = match.group()
        yield normalise(word), match.start()
        for part in _CAMEL_RE.finditer(word):
            if part.group() != word:
                yield normalise(part.group()), match.start() + part.start()
    for match in _COMPOUND_RE.finditer(text):
        run = match.group().strip(_EDGE_PUNCT)
        if run and not _WORD_RE.fullmatch(run):
            yield normalise(run), match.start() + match.group().index(run[0])


def is_single_token(term: str) -> bool:
    """A term can only match if the splitting above can produce it whole."""
    wanted = normalise(term.strip())
    return bool(wanted) and any(token == wanted for token, _ in tokens(wanted))


def digest(key: str, message: str) -> str:
    return hmac.new(key.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


@dataclass(frozen=True, slots=True)
class TermList:
    key_check: str = ""
    digests: tuple[str, ...] = ()


def load_terms(path: Path) -> TermList:
    if not path.is_file():
        raise SetupError(f"{path.name} is missing")
    key_check, digests = "", []
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        is_check = line.startswith(_KEY_CHECK_PREFIX)
        value = line.removeprefix(_KEY_CHECK_PREFIX)
        if not re.fullmatch(r"[0-9a-f]{64}", value):
            # The line is not echoed: it may be a term somebody typed in readable form.
            raise SetupError(f"{path.name}:{number}: not a fingerprint")
        if is_check:
            key_check = value
        else:
            digests.append(value)
    if digests and not key_check:
        raise SetupError(f"{path.name}: terms without a `key-check` line")
    return TermList(key_check, tuple(digests))


def require_matching_key(key: str, terms: TermList) -> None:
    if len(key) < MIN_KEY_CHARS:
        raise SetupError(f"{KEY_ENV} is shorter than {MIN_KEY_CHARS} characters")
    if terms.key_check and not hmac.compare_digest(
        digest(key, _KEY_CHECK_MESSAGE), terms.key_check
    ):
        raise SetupError(f"{KEY_ENV} is not the key the fingerprints were made with")


def inactive_reason(key: str, terms: TermList, *, expect_key: bool = False) -> str:
    """Why the check cannot run, or "" when it is active. Raises `SetupError` for a state that
    must never pass as merely inactive."""
    if not key:
        if expect_key and terms.digests:
            raise SetupError(f"terms are listed but {KEY_ENV} is not set")
        return f"no key ({KEY_ENV} is not set)"
    require_matching_key(key, terms)
    return "" if terms.digests else "no terms listed yet"


@dataclass(frozen=True, slots=True)
class Hit:
    where: str
    line: int
    column: int
    entry: int  # position in the fingerprint list, from 1

    def render(self) -> str:
        place = f"{self.where}:{self.line}:{self.column}" if self.line else self.where
        return f"{place}: private term (list entry {self.entry})"


class Matcher:
    def __init__(self, key: str, terms: TermList) -> None:
        self._key = key
        self._entries = {value: number for number, value in enumerate(terms.digests, start=1)}
        self._seen: dict[str, int] = {}

    def entry(self, token: str) -> int:
        """The list entry `token` matches, or 0."""
        found = self._seen.get(token)
        if found is None:
            found = self._seen[token] = self._entries.get(digest(self._key, token), 0)
        return found

    def mask(self, text: str) -> str:
        """`text` with every matching token blanked, for naming a place in a public log."""
        spans = sorted(
            (start, start + len(token)) for token, start in tokens(text) if self.entry(token)
        )
        for start, end in reversed(spans):
            text = text[:start] + "***" + text[end:]
        return text

    def line(self, text: str, where: str, number: int) -> Iterator[Hit]:
        for token, column in tokens(text):
            if entry := self.entry(token):
                yield Hit(where, number, column + 1, entry)

    def name(self, text: str, where: str) -> Iterator[Hit]:
        for entry in sorted({e for token, _ in tokens(text) if (e := self.entry(token))}):
            yield Hit(where, 0, 0, entry)


def scan_tree(root: Path, matcher: Matcher) -> list[Hit]:
    hits: list[Hit] = []
    for rel in check_privacy.tracked_files(root):
        shown = matcher.mask(rel)
        hits.extend(matcher.name(rel, f"{shown} (file name)"))
        text = check_privacy.read_text(root / rel)
        for number, line in enumerate((text or "").splitlines(), start=1):
            hits.extend(matcher.line(line, shown, number))
    return hits


def scan_commits(root: Path, revisions: list[str], matcher: Matcher) -> list[Hit]:
    hits: list[Hit] = []
    for commit in check_privacy.commits(root, revisions):
        short = commit.sha[:12]
        for role, value in (
            ("author", f"{commit.author_name} {commit.author_email}"),
            ("committer", f"{commit.committer_name} {commit.committer_email}"),
        ):
            hits.extend(matcher.name(value, f"commit {short} ({role})"))
        for number, line in enumerate(commit.message.splitlines(), start=1):
            hits.extend(matcher.line(line, f"commit {short} message", number))
        for path, number, line in check_privacy.added_lines(root, commit.sha):
            hits.extend(matcher.line(line, f"commit {short} {matcher.mask(path)}", number))
    return hits


def add_term(term: str, key: str, path: Path) -> bool:
    """Append the term's fingerprint; False if it is listed already."""
    if not is_single_token(term):
        raise SetupError(
            "not a single token (the check splits at spaces, `@`, `/`, ...) - add its parts one "
            "by one; of a mail address, the part before the `@`"
        )
    terms = load_terms(path)
    require_matching_key(key, terms)
    fingerprint = digest(key, normalise(term.strip()))
    if fingerprint in terms.digests:
        return False
    lines = [path.read_text(encoding="utf-8").rstrip("\n")]
    if not terms.key_check:
        lines.append(_KEY_CHECK_PREFIX + digest(key, _KEY_CHECK_MESSAGE))
    lines.append(fingerprint)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return True


def _read_secret(prompt: str) -> str:
    if sys.stdin.isatty():
        return getpass.getpass(prompt)
    return sys.stdin.readline().rstrip("\r\n")


def _report_status(active: bool, text: str) -> None:
    """One honest line; in GitHub Actions also an annotation and the step output the term job
    depends on, so an inactive check shows as skipped instead of green."""
    print(f"privacy_terms: {text}")
    if os.environ.get("GITHUB_ACTIONS") == "true" and not active:
        print(f"::warning title=Private-term check is not active::{text}")
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"active={'true' if active else 'false'}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n", 1)[0])
    parser.add_argument("command", choices=["new-key", "add-term", "status", "scan"])
    parser.add_argument("--root", type=Path, default=ROOT, help="repository to check")
    parser.add_argument("--range", action="append", default=[], dest="revisions")
    parser.add_argument("--branch", default="")
    parser.add_argument(
        "--ci", action="store_true", help="take --range and --branch from the CI environment"
    )
    parser.add_argument(
        "--expect-key", action="store_true", help="fail when terms are listed but no key is set"
    )
    args = parser.parse_args(argv)
    if args.command == "new-key":
        print(secrets.token_hex(32))
        return 0
    path = args.root / FINGERPRINTS
    key = os.environ.get(KEY_ENV, "").strip()
    try:
        if args.command == "add-term":
            key = key or _read_secret(f"{KEY_ENV} (not echoed): ").strip()
            added = add_term(_read_secret("Term (not echoed): "), key, path)
            print("privacy_terms: added." if added else "privacy_terms: already listed.")
            return 0
        terms = load_terms(path)
        reason = inactive_reason(key, terms, expect_key=args.expect_key)
        if args.command == "status":
            text = f"NOT ACTIVE: {reason}" if reason else f"active ({len(terms.digests)} terms)"
            _report_status(not reason, text)
            return 0
        if reason:
            print(f"privacy_terms: NOT ACTIVE: {reason}. Nothing was checked.")
            return EXIT_NOT_ACTIVE
        if args.ci:
            args.revisions, args.branch = check_privacy.ci_revisions(
                os.environ, lambda sha: check_privacy.has_commit(args.root, sha)
            )
        matcher = Matcher(key, terms)
        hits = scan_tree(args.root, matcher)
        if args.revisions:
            hits += scan_commits(args.root, args.revisions, matcher)
        hits += matcher.name(args.branch, "branch name")
    except (SetupError, subprocess.CalledProcessError) as exc:
        reason = "git failed" if isinstance(exc, subprocess.CalledProcessError) else str(exc)
        print(f"privacy_terms: error: {reason}")
        return EXIT_ERROR
    for hit in hits:
        print(hit.render())
    print(f"privacy_terms: {len(hits)} finding(s), {len(terms.digests)} terms checked.")
    return EXIT_FOUND if hits else 0


if __name__ == "__main__":
    sys.exit(main())
