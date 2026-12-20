"""The private-term check (`scripts/privacy_terms.py`): it never stores or prints a term, and it
says so - never "clean" - while it cannot check anything. All terms here are made up."""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from tests.unit.scripts.privacy_support import ROOT, Repo, load_script

load_script("check_privacy.py")
terms = load_script("privacy_terms.py")

KEY = "k" * 40
OTHER_KEY = "o" * 40
TOWN, PERSON = "Quahog", "Zyx" + "andra"


@pytest.fixture(autouse=True)
def _no_ci_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("PII_GUARD_KEY", "GITHUB_ACTIONS", "GITHUB_OUTPUT"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    made = Repo(tmp_path / "repo")
    made.write("scripts/privacy_term_fingerprints.txt", "# fingerprints\n")
    return made


def listed(repo: Repo, *words: str, key: str = KEY) -> Path:
    path = repo.path / "scripts" / "privacy_term_fingerprints.txt"
    for word in words:
        terms.add_term(word, key, path)
    repo.git("add", "scripts/privacy_term_fingerprints.txt")
    return path


def run(repo: Repo, *args: str) -> int:
    return int(terms.main([*args, "--root", str(repo.path)]))


# ---- not active is never green -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("with_term", "key", "reason"),
    [
        (False, "", "no key (PII_GUARD_KEY is not set)"),
        (True, "", "no key (PII_GUARD_KEY is not set)"),
        (False, KEY, "no terms listed yet"),
    ],
)
def test_an_inactive_check_says_so_and_scan_does_not_succeed(
    repo: Repo,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    with_term: bool,
    key: str,
    reason: str,
) -> None:
    if with_term:
        listed(repo, TOWN)
    repo.write("a.txt", TOWN)
    monkeypatch.setenv("PII_GUARD_KEY", key)
    assert run(repo, "status") == 0
    assert f"NOT ACTIVE: {reason}" in capsys.readouterr().out
    assert run(repo, "scan") == 3
    out = capsys.readouterr().out
    assert "NOT ACTIVE" in out and "Nothing was checked." in out


def test_in_github_actions_an_inactive_check_warns_and_switches_the_term_job_off(
    repo: Repo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = tmp_path / "step-output"
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    assert run(repo, "status") == 0
    assert "::warning title=Private-term check is not active::" in capsys.readouterr().out
    assert output.read_text(encoding="utf-8") == "active=false\n"


def test_an_active_check_switches_the_term_job_on_without_a_warning(
    repo: Repo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    listed(repo, TOWN, PERSON)
    output = tmp_path / "step-output"
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("PII_GUARD_KEY", KEY)
    assert run(repo, "status") == 0
    out = capsys.readouterr().out
    assert "active (2 terms)" in out and "::warning" not in out
    assert output.read_text(encoding="utf-8") == "active=true\n"


def test_listed_terms_without_the_expected_key_are_an_error(
    repo: Repo, capsys: pytest.CaptureFixture[str]
) -> None:
    listed(repo, TOWN)
    assert run(repo, "status", "--expect-key") == 2
    assert "terms are listed but PII_GUARD_KEY is not set" in capsys.readouterr().out


def test_expecting_a_key_changes_nothing_before_the_first_term(repo: Repo) -> None:
    assert run(repo, "status", "--expect-key") == 0


@pytest.mark.parametrize(
    ("key", "message"),
    [("short", "shorter than 32"), ("a" * 31, "shorter than 32"), (OTHER_KEY, "not the key")],
)
@pytest.mark.parametrize("command", ["status", "scan"])
def test_a_weak_or_wrong_key_is_an_error_not_a_clean_result(
    repo: Repo,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: str,
    key: str,
    message: str,
) -> None:
    listed(repo, TOWN)
    monkeypatch.setenv("PII_GUARD_KEY", key)
    assert run(repo, command) == 2
    assert message in capsys.readouterr().out


# ---- the list ------------------------------------------------------------------------------------


def test_the_list_never_holds_a_term_or_the_key(repo: Repo) -> None:
    text = listed(repo, TOWN, PERSON).read_text(encoding="utf-8")
    lowered = text.lower()
    assert TOWN.lower() not in lowered and PERSON.lower() not in lowered and KEY not in text
    loaded = terms.load_terms(repo.path / "scripts" / "privacy_term_fingerprints.txt")
    assert len(loaded.digests) == 2 and loaded.key_check
    assert text.count("key-check: ") == 1


def test_adding_a_term_twice_lists_it_once(repo: Repo) -> None:
    path = listed(repo, TOWN)
    assert terms.add_term(f"  {TOWN.upper()} ", KEY, path) is False
    assert len(terms.load_terms(path).digests) == 1


@pytest.mark.parametrize("term", ["Two Words", f"a{chr(64)}b", "a/b", "   "])
def test_a_term_that_could_never_match_is_refused(repo: Repo, term: str) -> None:
    path = repo.path / "scripts" / "privacy_term_fingerprints.txt"
    with pytest.raises(terms.SetupError, match="single token"):
        terms.add_term(term, KEY, path)


def test_a_term_is_not_added_with_another_key(repo: Repo) -> None:
    path = listed(repo, TOWN)
    before = path.read_text(encoding="utf-8")
    with pytest.raises(terms.SetupError, match="not the key"):
        terms.add_term(PERSON, OTHER_KEY, path)
    assert path.read_text(encoding="utf-8") == before


def test_add_term_reads_key_and_term_from_input(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(f"{KEY}\n{TOWN}\n"))
    assert run(repo, "add-term") == 0
    assert TOWN not in capsys.readouterr().out
    assert len(terms.load_terms(repo.path / terms.FINGERPRINTS).digests) == 1


@pytest.mark.parametrize(
    ("content", "message"),
    [(f"{TOWN}\n", "not a fingerprint"), ("a" * 64 + "\n", "without a `key-check` line")],
)
def test_a_damaged_list_is_an_error_that_does_not_echo_it(
    repo: Repo, capsys: pytest.CaptureFixture[str], content: str, message: str
) -> None:
    repo.write("scripts/privacy_term_fingerprints.txt", content)
    assert run(repo, "status") == 2
    out = capsys.readouterr().out
    assert message in out and TOWN not in out


def test_a_missing_list_is_an_error(repo: Repo) -> None:
    (repo.path / "scripts" / "privacy_term_fingerprints.txt").unlink()
    assert run(repo, "status") == 2


def test_a_new_key_is_long_enough_and_new(capsys: pytest.CaptureFixture[str]) -> None:
    assert terms.main(["new-key"]) == 0
    assert terms.main(["new-key"]) == 0
    first, second = capsys.readouterr().out.split()
    assert len(first) >= terms.MIN_KEY_CHARS and first != second


def test_the_shipped_list_is_readable() -> None:
    terms.load_terms(ROOT / terms.FINGERPRINTS)


# ---- what is checked -----------------------------------------------------------------------------


def scan(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *args: str
) -> tuple[int, str]:
    monkeypatch.setenv("PII_GUARD_KEY", KEY)
    code = run(repo, "scan", *args)
    out = capsys.readouterr().out
    assert TOWN.lower() not in out.lower() and PERSON.lower() not in out.lower()
    return code, out


@pytest.mark.parametrize(
    "text",
    [
        f"lives in {TOWN}.",
        f"{TOWN.upper()}",
        f"def test_{TOWN.lower()}_weather():",
        f"my{TOWN}Town = 1",
        f"C:{chr(92)}x{chr(92)}{TOWN}{chr(92)}y",
    ],
)
def test_a_listed_term_in_a_file(
    repo: Repo,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    text: str,
) -> None:
    listed(repo, TOWN)
    repo.write("a.txt", f"line\n{text}\n")
    code, out = scan(repo, monkeypatch, capsys)
    assert code == 1 and "a.txt:2:" in out and "list entry 1" in out


def test_a_clean_tree_with_terms_passes(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    listed(repo, TOWN)
    repo.write("a.txt", "Springfield\n")
    repo.commit()
    code, out = scan(repo, monkeypatch, capsys, "--range", "HEAD", "--branch", "feat/a")
    assert code == 0 and "0 finding(s), 1 terms checked" in out


def test_a_listed_term_as_a_file_name(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    listed(repo, TOWN)
    repo.write(f"notes-{TOWN}.txt", "x")
    code, out = scan(repo, monkeypatch, capsys)
    assert code == 1 and "notes-***.txt (file name)" in out


@pytest.mark.parametrize(
    ("variable", "place"),
    [("GIT_AUTHOR_NAME", "(author)"), ("GIT_COMMITTER_NAME", "(committer)")],
)
def test_a_listed_name_on_a_commit(
    repo: Repo,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    variable: str,
    place: str,
) -> None:
    listed(repo, PERSON)
    repo.commit(**{variable: f"{PERSON} Example"})
    code, out = scan(repo, monkeypatch, capsys, "--range", "HEAD")
    assert code == 1 and f"{place}: private term" in out


def test_a_listed_term_in_a_message_a_removed_line_and_the_branch(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    listed(repo, TOWN)
    repo.commit()
    repo.write("a.txt", f"{TOWN}\n")
    repo.commit(f"weather for {TOWN}")
    repo.write("a.txt", "Springfield\n")
    repo.commit()
    assert scan(repo, monkeypatch, capsys)[0] == 0  # the tree is clean again
    code, out = scan(
        repo, monkeypatch, capsys, "--range", "HEAD", "--branch", f"fix/{TOWN.lower()}"
    )
    assert code == 1 and "3 finding(s)" in out
    assert " message:1:" in out and " a.txt:1:1:" in out and "branch name: private term" in out
