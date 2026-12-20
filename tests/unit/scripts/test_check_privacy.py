"""The privacy guard (`scripts/check_privacy.py`): every rule finds a made-up violation, every
exception is as narrow as it says, and no finding ever repeats the value."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.unit.scripts.privacy_support import (
    AT,
    BACKSLASH,
    DRIVE_PATH,
    HOME_PATH,
    LAN_ADDRESS,
    MAIL,
    NOREPLY,
    PRIVATE_MAIL,
    ROOT,
    WINDOWS_HOME,
    Repo,
    load_script,
)

guard = load_script("check_privacy.py")

#: Home folder roots and a drive colon in pieces, for building more samples below.
WIN_USERS = "C:" + BACKSLASH + "Users" + BACKSLASH
POSIX_HOME, MAC_HOME = "/home" + "/", "/Users" + "/"
COLON_SLASH = ":" + "/"


def rules(line: str) -> list[str]:
    return [match.rule for match in guard.scan_line(line)]


def run(repo: Path, *args: str) -> int:
    return int(guard.main(["--root", str(repo), *args]))


# ---- the tree this guard protects ----------------------------------------------------------------


def test_the_repository_is_clean(capsys: pytest.CaptureFixture[str]) -> None:
    assert run(ROOT) == 0, capsys.readouterr().out


# ---- user-path -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        WINDOWS_HOME,
        "path = 'd:" + "/users/jdoe/file.txt'",
        '"C:' + BACKSLASH * 2 + "Users" + BACKSLASH * 2 + 'jdoe"',
        "file:///C%3A%2FUsers" + "%2Fjdoe",
        HOME_PATH,
        "cd " + MAC_HOME + "jdoe",
        "/mnt/c" + MAC_HOME + "jdoe/repo",
        "/c/users" + "/jdoe",
        "/cygdrive/d" + MAC_HOME + "jdoe",
        POSIX_HOME + "jdoe.",
    ],
)
def test_a_home_folder_that_names_an_account(line: str) -> None:
    assert "user-path" in rules(line)


@pytest.mark.parametrize(
    "account",
    [
        "alex", "beispiel", "default", "example", "me", "mila", "name", "nox", "nox-node", "pi",
        "public", "runner", "runneradmin", "shared", "someone", "u", "user", "username", "x",
        "you", "Alex",
    ],
)  # fmt: skip
def test_a_made_up_or_service_account_is_a_placeholder(account: str) -> None:
    assert rules(POSIX_HOME + account + "/file") == []
    assert rules(WIN_USERS + account) == []


@pytest.mark.parametrize(
    "placeholder",
    ["<user>", "{user}", "$USER", "%USERNAME%", "*", "[user]", "(name)", "...", "…"],
)
def test_a_marked_placeholder_is_no_account(placeholder: str) -> None:
    assert rules(POSIX_HOME + placeholder) == []
    assert rules(WIN_USERS + placeholder) == []


@pytest.mark.parametrize(
    "line",
    ["GET https://api.example.org/users/42", "the home/work profile", "~/home" + "/jdoe"],
)
def test_other_slashes_are_no_home_folder(line: str) -> None:
    assert rules(line) == []


# ---- drive-path ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        DRIVE_PATH,
        "vault: 'F" + COLON_SLASH + "Notes'",
        "G:" + BACKSLASH + "Backups",
        "x=H:" + BACKSLASH * 2 + "private",
        "C" + COLON_SLASH + "Program Filesystem",
    ],
)
def test_a_drive_path_of_its_own(line: str) -> None:
    assert rules(line) == ["drive-path"]


@pytest.mark.parametrize(
    "folder",
    [
        "example", "path", "Program Files", "Program Files (x86)", "ProgramData", "redacted",
        "temp", "tmp", "Users", "Windows", "Windows is read-only",
    ],
)  # fmt: skip
def test_folders_every_installation_has_are_not_private(folder: str) -> None:
    assert rules("C" + COLON_SLASH + folder) == []


@pytest.mark.parametrize(
    "line",
    [
        "https://example.org/a",
        "ftp://example.org",
        "ratio 4:/2",
        "C" + COLON_SLASH + "<folder>",
        "C" + COLON_SLASH,
    ],
)
def test_urls_and_placeholders_are_no_drive_path(line: str) -> None:
    assert rules(line) == []


# ---- private-ip ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "address",
    [
        LAN_ADDRESS,
        "10" + ".1.2.3",
        "172.16" + ".0.1",
        "172.31" + ".255.254",
        "http://192.168" + ".0.9:8123",
        "192.168" + ".4.0/24",
        "10" + ".0.0.0/24",
        "at 10" + ".20.30.40.",
    ],
)
def test_an_address_of_a_private_network(address: str) -> None:
    assert rules(address) == ["private-ip"]


@pytest.mark.parametrize(
    "line",
    [
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "127.0.0.1",
        "192.0.2.10",
        "172.15.0.1",
        "172.32.0.1",
        "8.8.8.8",
        "Windows 10.0.22631.4602",
        "1.10.0.0.1",
        "v10.1.2.300",
    ],
)
def test_ranges_public_addresses_and_versions(line: str) -> None:
    assert rules(line) == []


# ---- email ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "address",
    [
        MAIL,
        "someone" + AT + "company.co.uk",
        "x" + AT + "example.company.de",
        "a+b" + AT + "notexample.com",
        "git" + AT + "gitlab.com",
        "support" + AT + "company.com",
        "sk-user" + AT + "company.com",
        "jdoe" + AT + "openssh.com",
    ],
)
def test_a_mailbox(address: str) -> None:
    assert rules(f"mail <{address}>") == ["email"]


@pytest.mark.parametrize(
    "address",
    [
        f"alex{AT}example.com",
        f"alex{AT}example.net",
        f"alex{AT}example.org",
        f"alex{AT}mail.example.org",
        NOREPLY,
        f"alex{AT}nox.example",
        f"alex{AT}nox.invalid",
        f"alex{AT}nox.localhost",
        f"alex{AT}nox.test",
        f"noreply{AT}anthropic.com",
        f"no-reply{AT}company.com",
        f"git{AT}github.com",
        f"support{AT}github.com",
        f"sk-ssh-ed25519{AT}openssh.com",
    ],
)
def test_documentation_noreply_and_service_addresses(address: str) -> None:
    assert rules(address) == []


@pytest.mark.parametrize(
    "suffix",
    [
        "css", "gif", "jpg", "js", "json", "md", "mount", "path", "png", "py", "service", "sh",
        "slice", "socket", "svg", "target", "timer", "ts", "tsx", "webp", "yaml", "yml",
    ],
)  # fmt: skip
def test_a_file_or_unit_name_is_no_address(suffix: str) -> None:
    assert rules(f"icon{AT}2x.{suffix}") == []


# ---- the tree ------------------------------------------------------------------------------------


@pytest.mark.parametrize("sample", [HOME_PATH, WINDOWS_HOME, DRIVE_PATH, LAN_ADDRESS, MAIL])
def test_a_violation_in_a_file_fails_without_being_repeated(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], sample: str
) -> None:
    repo = Repo(tmp_path)
    repo.write("docs/notes.md", f"first\nsee {sample}\n")
    assert run(tmp_path) == 1
    out = capsys.readouterr().out
    assert "docs/notes.md:2:" in out
    assert "jdoe" not in out and "Holiday" not in out and LAN_ADDRESS not in out


def test_show_prints_the_value_for_a_local_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    Repo(tmp_path).write("a.txt", LAN_ADDRESS)
    assert run(tmp_path, "--show") == 1
    assert LAN_ADDRESS in capsys.readouterr().out


def test_a_file_name_is_checked_and_masked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    Repo(tmp_path).write(f"backup-{LAN_ADDRESS}.txt", "x")
    assert run(tmp_path) == 1
    out = capsys.readouterr().out
    assert "backup-***.txt (file name): private-ip" in out and LAN_ADDRESS not in out


def test_binary_and_untracked_files_are_left_alone(tmp_path: Path) -> None:
    repo = Repo(tmp_path)
    (tmp_path / "picture.png").write_bytes(b"\0" + LAN_ADDRESS.encode())
    repo.git("add", "picture.png")
    (tmp_path / "scratch.txt").write_text(LAN_ADDRESS, encoding="utf-8")
    assert run(tmp_path) == 0


HIDING = {
    "utf-16 with a mark": LAN_ADDRESS.encode("utf-16"),
    "utf-16 without one": LAN_ADDRESS.encode("utf-16-le"),
    "a stray NUL": b"\0\n" + LAN_ADDRESS.encode(),
}


@pytest.mark.parametrize("content", HIDING.values(), ids=HIDING.keys())
def test_nul_bytes_do_not_hide_a_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: bytes
) -> None:
    repo = Repo(tmp_path)
    base = repo.commit("start")
    (tmp_path / "notes.txt").write_bytes(content)
    repo.git("add", "notes.txt")
    repo.commit("add notes")
    assert run(tmp_path) == 1
    assert "notes.txt" in capsys.readouterr().out
    repo.git("rm", "-q", "notes.txt")
    repo.commit("drop notes")
    assert run(tmp_path, "--range", f"{base}..HEAD") == 1
    assert "private-ip" in capsys.readouterr().out


# ---- commits -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("variable", "rule"),
    [("GIT_AUTHOR_EMAIL", "author-email"), ("GIT_COMMITTER_EMAIL", "committer-email")],
)
def test_a_commit_signed_with_a_private_address(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], variable: str, rule: str
) -> None:
    repo = Repo(tmp_path)
    repo.commit(**{variable: PRIVATE_MAIL})
    assert run(tmp_path, "--range", "HEAD") == 1
    out = capsys.readouterr().out
    findings = [line for line in out.splitlines() if line.startswith("commit ")]
    assert len(findings) == 1 and findings[0].endswith(f": {rule}")
    assert PRIVATE_MAIL not in out
    assert run(tmp_path) == 0  # the tree itself is clean: only the range sees it


@pytest.mark.parametrize(
    "address",
    [
        NOREPLY,
        f"49699333+dependabot[bot]{AT}users.noreply.github.com",
        f"noreply{AT}github.com",
        f"noreply{AT}anthropic.com",
    ],
)
def test_noreply_and_bot_signatures_pass(tmp_path: Path, address: str) -> None:
    Repo(tmp_path).commit(GIT_AUTHOR_EMAIL=address, GIT_COMMITTER_EMAIL=address)
    assert run(tmp_path, "--range", "HEAD") == 0


@pytest.mark.parametrize(
    "address",
    [
        f"alex{AT}example.org",  # fine in a file, not as a commit signature
        f"noreply{AT}company.com",
        f"jdoe{AT}users.noreply.github.com.company.com",
        "",
    ],
)
def test_other_signatures_fail(address: str) -> None:
    assert [f.rule for f in guard.check_identity("abc", "author", address)] == ["author-email"]


@pytest.mark.parametrize("sample", [HOME_PATH, DRIVE_PATH, LAN_ADDRESS, MAIL])
def test_a_commit_message_is_checked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], sample: str
) -> None:
    Repo(tmp_path).commit(f"fix: it\n\nworks on {sample}")
    assert run(tmp_path, "--range", "HEAD") == 1
    out = capsys.readouterr().out
    assert " message:3:" in out and sample not in out


def test_a_line_added_and_removed_again_is_still_found(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = Repo(tmp_path)
    repo.write("a.txt", "clean\n")
    base = repo.commit()
    repo.write("dir/b.txt", f"one\nhost {LAN_ADDRESS}\n")
    added = repo.commit()
    repo.write("dir/b.txt", "one\n")
    repo.commit()
    assert run(tmp_path) == 0
    capsys.readouterr()
    assert run(tmp_path, "--range", f"{base}..HEAD") == 1
    out = capsys.readouterr().out
    assert f"commit {added[:12]} dir/b.txt:2:6: private-ip" in out
    assert "1 finding(s)" in out


def test_lines_that_look_like_diff_headers_are_still_content(tmp_path: Path) -> None:
    repo = Repo(tmp_path)
    repo.write("a.txt", f"++ b/{LAN_ADDRESS}\n")
    sha = repo.commit()
    assert [(p, n) for p, n, _ in guard.added_lines(tmp_path, sha)] == [("a.txt", 1)]
    assert [f.rule for f in guard.scan_commits(tmp_path, ["HEAD"])] == ["private-ip"]


def test_an_unreadable_range_is_an_error_not_a_pass(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    Repo(tmp_path).commit()
    assert run(tmp_path, "--range", "origin/gone..HEAD") == 2
    assert "cannot be read" in capsys.readouterr().out


@pytest.mark.parametrize(
    "branch",
    [f"fix/{LAN_ADDRESS}", "home/jdoe", "Users/jdoe", f"feat/mail-{MAIL}"],
)
def test_a_branch_name_is_checked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], branch: str
) -> None:
    Repo(tmp_path).commit()
    assert run(tmp_path, "--branch", branch) == 1
    assert "branch name: " in capsys.readouterr().out


def test_an_ordinary_branch_name_passes(tmp_path: Path) -> None:
    Repo(tmp_path).commit()
    assert run(tmp_path, "--branch", "chore/generic-test-data") == 0


# ---- what CI looks at ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("environ", "revisions", "branch"),
    [
        (
            {"GITHUB_BASE_REF": "develop", "GITHUB_HEAD_REF": "feat/a", "PRIVACY_HEAD_SHA": "abc"},
            ["abc", "^origin/develop"],
            "feat/a",
        ),
        (
            {"GITHUB_BASE_REF": "main", "GITHUB_HEAD_REF": "develop", "PRIVACY_HEAD_SHA": "abc"},
            ["abc", "^origin/main", "^origin/develop"],
            "develop",
        ),
        (
            {"GITHUB_REF_NAME": "develop", "PRIVACY_BEFORE_SHA": "b4", "PRIVACY_HEAD_SHA": "abc"},
            ["b4..abc"],
            "develop",
        ),
        (
            {"GITHUB_REF_NAME": "main", "PRIVACY_BEFORE_SHA": "b4", "PRIVACY_HEAD_SHA": "abc"},
            ["-1", "abc"],
            "main",
        ),
        (
            {"GITHUB_REF_NAME": "develop", "PRIVACY_BEFORE_SHA": "0" * 40},
            ["-1", "HEAD"],
            "develop",
        ),
        (
            {"GITHUB_REF_NAME": "develop", "PRIVACY_BEFORE_SHA": "gone", "PRIVACY_HEAD_SHA": "a"},
            ["-1", "a"],
            "develop",
        ),
    ],
)
def test_the_commits_a_ci_run_looks_at(
    environ: dict[str, str], revisions: list[str], branch: str
) -> None:
    assert guard.ci_revisions(environ, lambda sha: sha == "b4") == (revisions, branch)


def test_ci_mode_checks_the_pull_requests_commits_and_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = Repo(tmp_path)
    repo.commit(GIT_AUTHOR_EMAIL=PRIVATE_MAIL)  # already on the base: not this pull request's
    repo.git("update-ref", "refs/remotes/origin/develop", "HEAD")
    head = repo.commit(f"on {LAN_ADDRESS}")
    monkeypatch.setenv("GITHUB_BASE_REF", "develop")
    monkeypatch.setenv("GITHUB_HEAD_REF", "home/jdoe")
    monkeypatch.setenv("PRIVACY_HEAD_SHA", head)
    assert run(tmp_path, "--ci") == 1
    out = capsys.readouterr().out
    assert "message:1:4: private-ip" in out and "branch name: user-path" in out
    assert "author-email" not in out


# ---- exceptions ----------------------------------------------------------------------------------


def _allow(repo: Repo, *lines: str) -> None:
    repo.write("scripts/privacy_allowlist.txt", "".join(f"{line}\n" for line in lines))


def test_an_exception_covers_its_rule_file_and_value(tmp_path: Path) -> None:
    repo = Repo(tmp_path)
    repo.write("net.txt", LAN_ADDRESS)
    _allow(repo, f"private-ip :: net.txt :: 192.168{'.'}77.* :: a made-up address")
    assert run(tmp_path) == 0


@pytest.mark.parametrize(
    "entry",
    [
        f"email :: net.txt :: {LAN_ADDRESS} :: another rule",
        f"private-ip :: other.txt :: {LAN_ADDRESS} :: another file",
        "private-ip :: net.txt :: 10.* :: another value",
    ],
    ids=["rule", "file", "value"],
)
def test_an_exception_covers_nothing_else(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], entry: str
) -> None:
    repo = Repo(tmp_path)
    repo.write("net.txt", LAN_ADDRESS)
    _allow(repo, entry)
    assert run(tmp_path) == 1
    out = capsys.readouterr().out
    assert "net.txt:1:1: private-ip" in out and "no longer matches anything" in out


def test_a_stale_exception_fails_on_its_own(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = Repo(tmp_path)
    _allow(repo, "private-ip :: gone.txt :: 10.* :: was removed")
    assert run(tmp_path) == 1
    assert "no longer matches anything: private-ip :: gone.txt" in capsys.readouterr().out


@pytest.mark.parametrize(
    "line",
    [
        "private-ip :: * :: * :: every file",
        "private-ip :: tests/** :: * :: a folder",
        "private-ip :: tests/[ab].py :: * :: a set",
        "private-ip :: a.txt :: * ::",
        "private-ip :: a.txt :: no reason given",
    ],
)
def test_a_broad_or_unexplained_exception_is_refused(tmp_path: Path, line: str) -> None:
    path = tmp_path / "allow.txt"
    path.write_text(line + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="allow.txt:1"):
        guard.load_allowlist(path)


@pytest.mark.parametrize("where", ["# mail {}", "private-ip :: net.txt :: 10.* :: see {}"])
def test_the_exception_list_itself_is_checked_outside_the_value_column(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], where: str
) -> None:
    repo = Repo(tmp_path)
    repo.write("net.txt", "10" + ".1.2.3")
    entry = "private-ip :: net.txt :: 10.* :: a made-up address"
    _allow(repo, entry, where.format(MAIL))
    assert run(tmp_path) == 1
    assert "scripts/privacy_allowlist.txt:2:" in capsys.readouterr().out


def test_an_exception_added_in_a_checked_commit_is_not_its_own_finding(tmp_path: Path) -> None:
    repo = Repo(tmp_path)
    repo.write("net.txt", LAN_ADDRESS)
    _allow(repo, f"private-ip :: net.txt :: {LAN_ADDRESS} :: a made-up address")
    repo.commit()
    assert run(tmp_path, "--range", "HEAD") == 0


def test_a_value_that_only_ever_lived_in_an_old_exception_line_is_found(tmp_path: Path) -> None:
    repo = Repo(tmp_path)
    _allow(repo, f"private-ip :: net.txt :: {LAN_ADDRESS} :: gone again in the next commit")
    repo.commit()
    _allow(repo, "# empty")
    repo.commit()
    assert run(tmp_path) == 0
    assert run(tmp_path, "--range", "HEAD") == 1


# ---- merge commits -------------------------------------------------------------------------------

#: A decorator at the start of a line: harmless alone, a "mailbox" with a diff marker before it.
DECORATOR = AT + 'pytest.mark.parametrize("value", [1])'


def _conflicting_merge(repo: Repo, resolution: dict[str, str]) -> str:
    """A merge of two branches that both changed the same files, resolved as `resolution`."""
    for name in resolution:
        repo.write(name, "one\ntwo\nthree\n")
    repo.commit("base")
    repo.git("checkout", "-q", "-b", "feature")
    for name in resolution:
        repo.write(name, "one\nfeature\nthree\n")
    repo.commit("feature")
    repo.git("checkout", "-q", "develop")
    for name in resolution:
        repo.write(name, "one\ndevelop\nthree\n")
    repo.commit("develop")
    repo.git("checkout", "-q", "feature")
    with pytest.raises(subprocess.CalledProcessError):
        repo.git("merge", "-q", "develop")
    for name, text in resolution.items():
        repo.write(name, text)
    return repo.commit("merge develop")


def test_a_decorator_written_in_a_merge_is_no_address(tmp_path: Path) -> None:
    repo = Repo(tmp_path)
    merge = _conflicting_merge(repo, {"test_x.py": f"one\n{DECORATOR}\nthree\n"})
    assert guard.scan_commits(tmp_path, ["-1", merge]) == []


def test_a_value_written_only_while_resolving_a_conflict_is_found(tmp_path: Path) -> None:
    repo = Repo(tmp_path)
    merge = _conflicting_merge(
        repo,
        {
            "a.txt": "one\nfeature\ndevelop\nthree\n",
            "b.txt": f"one\nboth\nwrite {MAIL}\nthree\n",
        },
    )
    # The machine's own setting must not hide what a merge adds.
    repo.git("config", "log.diffMerges", "off")
    found = guard.scan_commits(tmp_path, ["-1", merge])
    assert [(f.rule, f.path, f.line) for f in found] == [("email", "b.txt", 3)]


def test_a_file_that_only_the_merge_itself_adds_is_read(tmp_path: Path) -> None:
    repo = Repo(tmp_path)
    repo.write("a.txt", "one\n")
    repo.commit("base")
    repo.git("checkout", "-q", "-b", "feature")
    repo.commit("feature")
    repo.git("checkout", "-q", "develop")
    repo.commit("develop")
    repo.git("merge", "-q", "--no-ff", "--no-commit", "feature")
    repo.write("new.txt", f"host {LAN_ADDRESS}\n")
    merge = repo.commit("merge feature")
    found = guard.scan_commits(tmp_path, ["-1", merge])
    assert [(f.rule, f.path, f.line) for f in found] == [("private-ip", "new.txt", 1)]


def test_every_marker_column_of_a_combined_diff_is_cut_off() -> None:
    patch = "\n".join(
        [
            "diff --cc a.txt",
            "--- a/a.txt",
            "+++ b/a.txt",
            "@@@ -2,1 -2,1 +2,3 @@@",
            " +only against the second parent",
            "- gone",
            "+ only against the first parent",
            "++new in the merge",
            "diff --cc b.txt",
            "--- a/b.txt",
            "+++ b/b.txt",
            "@@@@ -1,0 -1,0 -1,0 +7,1 @@@@",
            "+++three parents",
            "\\ No newline at end of file",
            "",
        ]
    )
    assert list(guard.patch_additions(patch)) == [
        ("a.txt", 0, "a.txt"),
        ("a.txt", 2, "only against the second parent"),
        ("a.txt", 3, "only against the first parent"),
        ("a.txt", 4, "new in the merge"),
        ("b.txt", 0, "b.txt"),
        ("b.txt", 7, "three parents"),
    ]


#: What git writes for a name with a quote, a backslash or a tab, and the name it stands for.
QUOTED = '"b/a' + BACKSLASH + '"b' + BACKSLASH * 2 + "c" + BACKSLASH + 'td.txt"'
UNQUOTED = 'a"b' + BACKSLASH + "c\td.txt"


@pytest.mark.parametrize(("header", "marks"), [("diff --git x y", "+"), ("diff --cc x", "++")])
def test_the_lines_of_a_file_with_a_quoted_name_are_read(header: str, marks: str) -> None:
    hunk = "@" * (len(marks) + 1)
    old = "-0,0 " * len(marks)
    patch = "\n".join([header, f"+++ {QUOTED}", f"{hunk} {old}+1 {hunk}", f"{marks}written"])
    assert (UNQUOTED, 1, "written") in list(guard.patch_additions(patch))


def test_a_name_in_an_unexpected_shape_still_has_its_lines_read() -> None:
    patch = "\n".join(["diff --git x y", "+++ odd name", "@@ -0,0 +1 @@", "+written"])
    assert list(guard.patch_additions(patch)) == [("odd name", 1, "written")]
    assert guard.patch_path("/dev/null") == ""


@pytest.mark.skipif(os.name == "nt", reason="Windows has no such file names")
def test_a_value_in_a_file_with_a_quoted_name_is_found(tmp_path: Path) -> None:
    repo = Repo(tmp_path)
    repo.write(UNQUOTED, f"write {MAIL}\n")
    sha = repo.commit("add")
    found = guard.scan_commits(tmp_path, ["-1", sha])
    assert [(f.rule, f.path, f.line) for f in found] == [("email", UNQUOTED, 1)]


def test_text_in_a_file_with_a_binary_suffix_is_read(tmp_path: Path) -> None:
    repo = Repo(tmp_path)
    repo.write("note.bin", f"write {MAIL}\n")
    (tmp_path / "image.png").write_bytes(b"\x89PNG\x00\x00 " + MAIL.encode() + b"\n")
    sha = repo.commit("add")
    found = guard.scan_commits(tmp_path, ["-1", sha])
    assert [(f.rule, f.path) for f in found] == [("email", "note.bin")]


def test_a_merge_is_read_after_a_text_file_whatever_the_suffix_and_by_name(
    tmp_path: Path,
) -> None:
    repo = Repo(tmp_path)
    merge = _conflicting_merge(
        repo,
        {"a.txt": "one\nboth\nthree\n", "z.bin": f"one\nboth\nwrite {MAIL}\nthree\n"},
    )
    found = guard.scan_commits(tmp_path, ["-1", merge])
    assert [(f.rule, f.path, f.line) for f in found] == [("email", "z.bin", 3)]
    repo.git("checkout", "-q", "develop")
    repo.git("checkout", "-q", "-b", "other")
    repo.commit("other")
    repo.git("checkout", "-q", "develop")
    repo.commit("develop again")
    repo.git("merge", "-q", "--no-ff", "--no-commit", "other")
    repo.write(f"backup-{LAN_ADDRESS}.txt", "x\n")
    named = repo.commit("merge other")
    found = guard.scan_commits(tmp_path, ["-1", named])
    assert [(f.rule, f.line) for f in found] == [("private-ip", 0)]
    assert all(LAN_ADDRESS not in f.where for f in found)
