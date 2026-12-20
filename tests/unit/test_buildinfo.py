"""`nox.buildinfo`: which commit a copy of Nox says it is - stamped when the copy is made, read
from the `.git` files only in a source checkout, "unknown" otherwise, and never by running git."""

from __future__ import annotations

import importlib.util
import io
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

import nox
from nox import buildinfo
from nox.cli import app

REPO = Path(__file__).resolve().parents[2]
COMMIT = "0123456789abcdef0123456789abcdef01234567"
OTHER = "f" * 40
PLACEHOLDER = "$Format:%H$\n"


def _package(root: Path, stamp: str = PLACEHOLDER, *, under: str = "src") -> Path:
    package = root / under / "nox"
    package.mkdir(parents=True)
    (package / buildinfo.STAMP_NAME).write_text(stamp, "utf-8")
    return package


def _git(folder: Path, head: str, **files: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "HEAD").write_text(head + "\n", "utf-8")
    for name, value in files.items():
        path = folder / name.replace("__", "/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value + "\n", "utf-8")


def test_a_stamped_copy_says_its_commit(tmp_path: Path) -> None:
    assert buildinfo.find_commit(_package(tmp_path, f"{COMMIT}\n", under="app")) == COMMIT


def test_the_stamp_wins_over_a_git_folder_around_it(tmp_path: Path) -> None:
    _git(tmp_path / ".git", OTHER)
    assert buildinfo.find_commit(_package(tmp_path, f"{COMMIT}\n")) == COMMIT


@pytest.mark.parametrize("stamp", [PLACEHOLDER, "", "abc123\n", f"{COMMIT} extra\n", "C:\\x\n"])
def test_a_copy_without_a_usable_stamp_says_unknown(tmp_path: Path, stamp: str) -> None:
    assert buildinfo.find_commit(_package(tmp_path, stamp, under="app")) is None


def test_an_installed_copy_never_looks_at_a_git_folder_around_it(tmp_path: Path) -> None:
    _git(tmp_path / ".git", COMMIT)
    assert buildinfo.find_commit(_package(tmp_path, under="app")) is None


def test_a_checkout_on_a_branch(tmp_path: Path) -> None:
    _git(tmp_path / ".git", "ref: refs/heads/develop", refs__heads__develop=COMMIT)
    assert buildinfo.find_commit(_package(tmp_path)) == COMMIT


def test_a_detached_checkout_and_packed_refs(tmp_path: Path) -> None:
    _git(tmp_path / "a" / ".git", COMMIT)
    assert buildinfo.find_commit(_package(tmp_path / "a")) == COMMIT
    packed = f"# pack-refs with: peeled\n{OTHER} refs/heads/other\n{COMMIT} refs/heads/develop"
    _git(tmp_path / "b" / ".git", "ref: refs/heads/develop", **{"packed-refs": packed})
    assert buildinfo.find_commit(_package(tmp_path / "b")) == COMMIT


def test_a_linked_worktree(tmp_path: Path) -> None:
    shared = tmp_path / "main" / ".git"
    _git(shared, "ref: refs/heads/other", refs__heads__feature=COMMIT)
    own = shared / "worktrees" / "feature"
    _git(own, "ref: refs/heads/feature", commondir="../..")
    tree = tmp_path / "tree"
    package = _package(tree)
    (tree / ".git").write_text(f"gitdir: {own}\n", "utf-8")
    assert buildinfo.find_commit(package) == COMMIT


@pytest.mark.parametrize("head", ["ref: refs/../../secret", "ref: /etc/passwd", "nonsense", ""])
def test_a_strange_head_leads_nowhere(tmp_path: Path, head: str) -> None:
    (tmp_path / "secret").write_text(COMMIT, "utf-8")
    _git(tmp_path / ".git", head)
    assert buildinfo.find_commit(_package(tmp_path)) is None


def test_nothing_here_runs_a_program() -> None:
    source = Path(buildinfo.__file__).read_text("utf-8")
    assert "subprocess" not in source and "os.system" not in source and "popen" not in source


@pytest.mark.parametrize(("found", "shown"), [(COMMIT, COMMIT[:12]), (None, "unknown")])
def test_version_and_commit_are_shown_together(
    monkeypatch: pytest.MonkeyPatch, found: str | None, shown: str
) -> None:
    monkeypatch.setattr(buildinfo, "commit", lambda: found)
    assert buildinfo.describe() == f"{nox.__version__} (commit {shown})"
    result = CliRunner().invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.output == f"nox {nox.__version__} (commit {shown})\n"


def test_the_repository_carries_the_placeholder_git_archive_fills_in(tmp_path: Path) -> None:
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not installed")
    stamp = (REPO / "src" / "nox" / buildinfo.STAMP_NAME).read_bytes()
    assert stamp == PLACEHOLDER.encode()
    # The real attributes file and the real stamp, in a repository of their own: what
    # `git archive` (the Linux and macOS installers) writes is the commit.
    repo = tmp_path / "repo"
    (repo / "src" / "nox").mkdir(parents=True)
    shutil.copy2(REPO / ".gitattributes", repo / ".gitattributes")
    (repo / "src" / "nox" / buildinfo.STAMP_NAME).write_bytes(stamp)

    def run(*args: str) -> bytes:
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        return subprocess.run(
            [git, *identity, "-c", "commit.gpgsign=false", *args],
            cwd=repo,
            capture_output=True,
            check=True,
            timeout=60,
        ).stdout

    run("init", "-q")
    run("add", "-A")
    run("commit", "-qm", "one")
    commit = run("rev-parse", "HEAD").decode().strip()
    with tarfile.open(fileobj=io.BytesIO(run("archive", "HEAD"))) as archive:
        member = archive.extractfile(f"src/nox/{buildinfo.STAMP_NAME}")
        assert member is not None
        assert member.read().decode() == f"{commit}\n"


# ---- the Windows build ---------------------------------------------------------------------------


def _build_module() -> object:
    spec = importlib.util.spec_from_file_location("nox_build_info", REPO / "installer" / "build.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_windows_build_takes_the_version_from_the_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    build = _build_module()
    assert build.app_version() == nox.__version__  # type: ignore[attr-defined]
    monkeypatch.setattr(build, "VERSION_DIR", tmp_path / "version")
    build.step_version_include("1.2.3rc4")  # type: ignore[attr-defined]
    written = (tmp_path / "version" / "version.iss").read_bytes()
    assert written == b'#define MyAppVersion "1.2.3rc4"\r\n'


@pytest.mark.parametrize(
    ("status", "head", "expected"),
    [
        ("", COMMIT, COMMIT),
        (" M src/nox/app.py", COMMIT, ""),  # uncommitted changes: no commit describes them
        ("", "", ""),  # no git
    ],
)
def test_the_windows_build_stamps_only_what_it_can_say(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str, head: str, expected: str
) -> None:
    build = _build_module()
    answers = {"status": status, "rev-parse": head}
    monkeypatch.setattr(build, "_git", lambda *args: answers[args[0]])
    commit = build.build_commit()  # type: ignore[attr-defined]
    assert commit == expected
    package = _package(tmp_path, under="app")
    build.stamp_commit(tmp_path / "app", commit)  # type: ignore[attr-defined]
    assert buildinfo.find_commit(package) == (expected or None)
