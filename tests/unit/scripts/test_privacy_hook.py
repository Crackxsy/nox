"""The optional local hook (`scripts/hooks/privacy_hook.py`): it needs a block list outside the
repository, aborts without one, and names places without repeating what it found. Nothing here
installs a hook; the script is called directly."""

from __future__ import annotations

import io
import os
from pathlib import Path

import pytest

from tests.unit.scripts.privacy_support import (
    LAN_ADDRESS,
    PRIVATE_MAIL,
    ROOT,
    Repo,
    load_script,
)

load_script("check_privacy.py")
hook = load_script("hooks/privacy_hook.py")

SECRET_WORD = "Qua" + "hog"
NO_OBJECT = "0" * 40


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Repo:
    made = Repo(tmp_path / "repo")
    made.write("a.txt", "Springfield\n")
    made.commit()
    block_list = tmp_path / "private" / "terms.txt"
    block_list.parent.mkdir()
    block_list.write_text(f"# my own words\n\n{SECRET_WORD[:3]}h?og\n", encoding="utf-8")
    monkeypatch.setenv("NOX_PRIVATE_TERMS_FILE", str(block_list))
    for name in list(os.environ):
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)
    for name, value in made.env.items():
        if name.startswith("GIT_"):
            monkeypatch.setenv(name, value)
    return made


def call(repo: Repo, capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str]:
    code = int(hook.main(list(args), root=repo.path))
    captured = capsys.readouterr()
    out = captured.out + captured.err
    assert SECRET_WORD.lower() not in out.lower()
    assert LAN_ADDRESS not in out and PRIVATE_MAIL not in out
    return code, out


# ---- no list, no commit --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (None, "cannot be read"),
        ("# only a comment\n", "has no entries"),
        ("fine\n(\n", "line 2 is not a regular expression"),
        ("x*\n", "line 1 matches everything"),
    ],
)
def test_an_unusable_list_aborts(
    repo: Repo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    content: str | None,
    message: str,
) -> None:
    path = tmp_path / "other-terms.txt"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    monkeypatch.setenv("NOX_PRIVATE_TERMS_FILE", str(path))
    code, out = call(repo, capsys, "pre-commit")
    assert code == 2 and message in out


@pytest.mark.parametrize("mode", [["pre-commit"], ["commit-msg", "m"], ["pre-push", "o", "u"]])
def test_without_a_list_every_hook_aborts_with_a_hint(
    repo: Repo,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: list[str],
) -> None:
    monkeypatch.delenv("NOX_PRIVATE_TERMS_FILE")
    code, out = call(repo, capsys, *mode)
    assert code == 2 and "NOX_PRIVATE_TERMS_FILE is not set" in out


def test_a_list_inside_the_repository_is_refused(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    inside = repo.path / "terms.txt"
    inside.write_text("word\n", encoding="utf-8")
    monkeypatch.setenv("NOX_PRIVATE_TERMS_FILE", str(inside))
    code, out = call(repo, capsys, "pre-commit")
    assert code == 2 and "outside the repository" in out


@pytest.mark.parametrize("args", [[], ["post-commit"], ["commit-msg"]])
def test_a_wrong_call_does_not_pass(
    repo: Repo, capsys: pytest.CaptureFixture[str], args: list[str]
) -> None:
    assert call(repo, capsys, *args)[0] == 2


# ---- pre-commit ----------------------------------------------------------------------------------


def test_a_clean_staged_change_passes(repo: Repo, capsys: pytest.CaptureFixture[str]) -> None:
    repo.write("a.txt", "Springfield\nShelbyville\n")
    assert call(repo, capsys, "pre-commit") == (0, "")


@pytest.mark.parametrize(
    ("sample", "expected"),
    [
        (SECRET_WORD.upper(), "private term (block list line 3)"),
        (LAN_ADDRESS, "private-ip"),
    ],
)
def test_a_staged_line_blocks(
    repo: Repo, capsys: pytest.CaptureFixture[str], sample: str, expected: str
) -> None:
    repo.write("a.txt", f"Springfield\nnear {sample}\n")
    code, out = call(repo, capsys, "pre-commit")
    assert code == 1 and "a.txt:2" in out and expected in out


def test_what_is_not_staged_is_not_this_commits_business(
    repo: Repo, capsys: pytest.CaptureFixture[str]
) -> None:
    (repo.path / "a.txt").write_text(SECRET_WORD, encoding="utf-8")
    assert call(repo, capsys, "pre-commit")[0] == 0


def test_a_staged_empty_file_with_a_private_name_blocks(
    repo: Repo, capsys: pytest.CaptureFixture[str]
) -> None:
    repo.write(f"{SECRET_WORD}.txt", "")
    code, out = call(repo, capsys, "pre-commit")
    assert code == 1 and "***.txt (staged file name)" in out


@pytest.mark.parametrize(
    ("variable", "value", "expected"),
    [
        ("GIT_AUTHOR_EMAIL", PRIVATE_MAIL, "author-email"),
        ("GIT_COMMITTER_EMAIL", PRIVATE_MAIL, "committer-email"),
        ("GIT_AUTHOR_NAME", SECRET_WORD, "(author identity): private term"),
    ],
)
def test_the_identity_of_the_next_commit(
    repo: Repo,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    variable: str,
    value: str,
    expected: str,
) -> None:
    monkeypatch.setenv(variable, value)
    code, out = call(repo, capsys, "pre-commit")
    assert code == 1 and expected in out


def test_the_current_branch_name(repo: Repo, capsys: pytest.CaptureFixture[str]) -> None:
    repo.git("switch", "-q", "-c", f"fix/{SECRET_WORD.lower()}")
    code, out = call(repo, capsys, "pre-commit")
    assert code == 1 and "branch name: private term" in out


def test_the_repositorys_exceptions_apply(repo: Repo, capsys: pytest.CaptureFixture[str]) -> None:
    repo.write("net.txt", LAN_ADDRESS)
    repo.write(
        "scripts/privacy_allowlist.txt",
        f"private-ip :: net.txt :: {LAN_ADDRESS} :: a made-up address\n",
    )
    assert call(repo, capsys, "pre-commit") == (0, "")


# ---- commit-msg ----------------------------------------------------------------------------------


@pytest.mark.parametrize("sample", [SECRET_WORD, LAN_ADDRESS])
def test_a_commit_message_blocks(
    repo: Repo, tmp_path: Path, capsys: pytest.CaptureFixture[str], sample: str
) -> None:
    message = tmp_path / "COMMIT_EDITMSG"
    message.write_text(f"fix: it\n\nseen on {sample}\n", encoding="utf-8")
    code, out = call(repo, capsys, "commit-msg", str(message))
    assert code == 1 and "commit message" in out


def test_comments_and_the_diff_below_the_scissors_are_not_the_message(
    repo: Repo, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    message = tmp_path / "COMMIT_EDITMSG"
    message.write_text(
        f"fix: it\n# on branch {SECRET_WORD}\n"
        f"# ------------------------ >8 ------------------------\n-{SECRET_WORD}\n",
        encoding="utf-8",
    )
    assert call(repo, capsys, "commit-msg", str(message)) == (0, "")


# ---- pre-push ------------------------------------------------------------------------------------


def push(
    repo: Repo,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    local: str,
    remote: str = NO_OBJECT,
    ref: str = "refs/heads/feat/a",
) -> tuple[int, str]:
    monkeypatch.setattr("sys.stdin", io.StringIO(f"{ref} {local} {ref} {remote}\n"))
    return call(repo, capsys, "pre-push", "origin", "url")


def test_a_clean_push_passes(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert push(repo, monkeypatch, capsys, repo.git("rev-parse", "HEAD")) == (0, "")


@pytest.mark.parametrize(
    ("env", "message", "expected"),
    [
        ({"GIT_AUTHOR_EMAIL": PRIVATE_MAIL}, "ok", "author-email"),
        ({"GIT_COMMITTER_EMAIL": PRIVATE_MAIL}, "ok", "committer-email"),
        ({}, f"about {SECRET_WORD}", "message:1: private term"),
    ],
)
def test_a_commit_about_to_be_pushed_blocks(
    repo: Repo,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    env: dict[str, str],
    message: str,
    expected: str,
) -> None:
    head = repo.commit(message, **env)
    code, out = push(repo, monkeypatch, capsys, head)
    assert code == 1 and expected in out


def test_a_line_removed_before_the_push_still_blocks_and_old_commits_do_not(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo.write("a.txt", f"{SECRET_WORD}\n")
    dirty = repo.commit()
    repo.write("a.txt", "Springfield\n")
    head = repo.commit()
    base = repo.git("rev-parse", f"{dirty}~1")
    code, out = push(repo, monkeypatch, capsys, head, base)
    assert code == 1 and f"commit {dirty[:12]} a.txt:1: private term" in out
    assert push(repo, monkeypatch, capsys, head, dirty) == (0, "")


def test_an_unknown_remote_state_checks_everything_not_on_a_remote(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    head = repo.commit(f"about {SECRET_WORD}")
    assert push(repo, monkeypatch, capsys, head, "1" * 40)[0] == 1
    repo.git("update-ref", "refs/remotes/origin/develop", head)
    assert push(repo, monkeypatch, capsys, head)[0] == 0


def test_the_pushed_branch_name_and_an_annotated_tag(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    head = repo.git("rev-parse", "HEAD")
    repo.git("update-ref", "refs/remotes/origin/develop", head)
    ref = f"refs/heads/fix/{SECRET_WORD.lower()}"
    code, out = push(repo, monkeypatch, capsys, head, ref=ref)
    assert code == 1 and "branch name: private term" in out
    repo.git("tag", "-a", "v1", "-m", f"for {SECRET_WORD}")
    tag = repo.git("rev-parse", "v1")
    code, out = push(repo, monkeypatch, capsys, tag, ref="refs/tags/v1")
    assert code == 1 and "tag object" in out


def test_deleting_a_remote_branch_pushes_nothing(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert push(repo, monkeypatch, capsys, NO_OBJECT, "1" * 40) == (0, "")


@pytest.mark.parametrize("name", ["pre-commit", "commit-msg", "pre-push"])
def test_each_wrapper_calls_the_script_for_its_hook(name: str) -> None:
    text = (ROOT / "scripts" / "hooks" / name).read_text(encoding="utf-8")
    assert text.startswith("#!/bin/sh\n") and f'privacy_hook.py" {name} "$@"' in text
