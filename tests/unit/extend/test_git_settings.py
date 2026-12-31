"""The coding session works in a throwaway folder with a `.git` of its own; only file contents are
taken from it. Nothing it writes configures, runs or reveals anything through the checkout."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from nox.core.config.extend import ExtendConfig
from nox.extend import repo
from nox.extend.model import Proposal, ProposalState
from nox.extend.runner import ProposalRunner


class Outcome:
    ok = True
    data: dict[str, Any] | None = {"outcome": "ended"}
    error: str | None = None


def git(where: Path, *arguments: str) -> str:
    done = subprocess.run(["git", "-C", str(where), *arguments], capture_output=True, check=True)
    return done.stdout.decode("utf-8", errors="replace")


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    place = tmp_path / "checkout"
    place.mkdir()
    git(place, "init", "-b", "develop")
    git(place, "config", "user.email", "test@example.invalid")
    git(place, "config", "user.name", "Test")
    (place / "README.md").write_text("start\n", encoding="utf-8")
    git(place, "add", "-A")
    git(place, "commit", "-m", "first")
    return place


@pytest.fixture
def marker(tmp_path: Path) -> Path:
    return tmp_path / "it-ran"


def ran(marker: Path) -> bool:
    return marker.exists()


def text_of(marker: Path) -> str:
    return marker.read_text(encoding="utf-8") if marker.exists() else ""


def program(marker: Path) -> str:
    """A command line git would run through its shell; it leaves `marker` behind."""
    return f"echo ran >> '{marker.as_posix()}'; cat"


def write(path: Path, text: str, *, append: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a" if append else "w", encoding="utf-8", newline="") as handle:
        handle.write(text)


def commit_all(workspace: Path, message: str = "more") -> None:
    git(workspace, "add", "-A")
    git(workspace, "commit", "-m", message)


def engine(workspace: Path, session: Callable[[Path], None]) -> ProposalRunner:
    config = ExtendConfig(workspace=str(workspace))

    async def call(name: str, arguments: dict[str, Any]) -> Outcome:
        session(Path(arguments["target"]))
        return Outcome()

    return ProposalRunner(lambda: config, call, lambda _n: True)


async def propose(workspace: Path, session: Callable[[Path], None]) -> Proposal:
    return await engine(workspace, session).propose("write something")


def files_on(workspace: Path, branch: str) -> list[str]:
    return git(workspace, "ls-tree", "-r", "--name-only", branch).split()


def branch_of(workspace: Path) -> str:
    return git(workspace, "rev-parse", "--abbrev-ref", "HEAD").strip()


def assert_untouched(workspace: Path) -> None:
    assert branch_of(workspace) == "develop"
    assert git(workspace, "status", "--porcelain") == ""
    assert not (workspace / ".nox-proposals").exists()


def link_folder(target: Path, at: Path) -> None:
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(at))
    else:
        os.symlink(target, at, target_is_directory=True)


# ---- the folder the session gets -------------------------------------------------------------


async def test_the_session_gets_a_folder_with_an_empty_git_of_its_own(workspace: Path) -> None:
    git(workspace, "config", "alias.mine", "status")
    seen: dict[str, Any] = {}

    def session(folder: Path) -> None:
        seen["inside"] = folder.is_relative_to(workspace) and folder != workspace
        seen["files"] = sorted(p.name for p in folder.iterdir())
        seen["config"] = (folder / ".git" / "config").read_text(encoding="utf-8")
        seen["hooks"] = list((folder / ".git" / "hooks").glob("*"))
        seen["status"] = git(workspace, "status", "--porcelain")

    await propose(workspace, session)

    assert seen["inside"], "the coding plugin only works inside its roots"
    assert seen["files"] == [".git", "README.md"]
    assert "mine" not in seen["config"] and seen["hooks"] == []
    assert seen["status"] == "", "the folder does not show in the checkout"
    assert_untouched(workspace)


async def test_nothing_the_session_puts_into_its_git_folder_counts(
    workspace: Path, marker: Path
) -> None:
    before = (workspace / ".git" / "config").read_bytes()

    def session(folder: Path) -> None:
        sections = (
            f'[filter "x"]\n\tclean = "{program(marker)}"\n\tsmudge = "{program(marker)}"\n'
            f'[core]\n\thooksPath = here\n\tfsmonitor = "{program(marker)}"\n'
            '[branch "develop"]\n\tmerge = refs/heads/other\n'
        )
        write(folder / ".git" / "config", sections, append=True)
        write(folder / ".git" / "config.worktree", sections)
        write(folder / ".git" / "info" / "attributes", "* filter=x\n")
        write(
            folder / ".git" / "hooks" / "reference-transaction", f"#!/bin/sh\n{program(marker)}\n"
        )
        write(folder / "deep" / ".git" / "config", sections)
        write(folder / "git~1" / "config", sections)
        write(folder / ".gitattributes", "* filter=x\n")
        write(folder / "README.md", "changed\n")

    proposal = await propose(workspace, session)

    assert not ran(marker)
    assert proposal.state is ProposalState.READY, proposal.note
    assert files_on(workspace, proposal.branch) == [".gitattributes", "README.md"]
    assert (workspace / ".git" / "config").read_bytes() == before
    assert not (workspace / ".git" / "hooks" / "reference-transaction").exists()
    assert_untouched(workspace)


async def test_a_repository_the_session_nests_inside_is_only_files(
    workspace: Path, marker: Path
) -> None:
    def session(folder: Path) -> None:
        nested = folder / "vendor"
        nested.mkdir()
        git(nested, "init", "-b", "main")
        git(nested, "config", "user.email", "test@example.invalid")
        git(nested, "config", "user.name", "Test")
        write(nested / "file.txt", "one\n")
        commit_all(nested)
        git(nested, "config", "core.fsmonitor", program(marker))

    proposal = await propose(workspace, session)

    assert not ran(marker)
    modes = git(workspace, "ls-tree", "-r", proposal.branch)
    assert "160000" not in modes
    assert files_on(workspace, proposal.branch) == ["README.md", "vendor/file.txt"]


async def test_links_in_the_folder_are_neither_followed_nor_taken(
    workspace: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    write(outside / "private.txt", "made-up\n")

    def session(folder: Path) -> None:
        link_folder(outside, folder / "sneaky")
        write(folder / "README.md", "changed\n")

    proposal = await propose(workspace, session)

    assert files_on(workspace, proposal.branch) == ["README.md"]
    assert "sneaky (a link)" in proposal.note
    assert (outside / "private.txt").is_file(), "clearing away never goes through a link"


async def test_a_committed_folder_turned_into_a_link_is_not_read_as_removed_or_new(
    workspace: Path, tmp_path: Path
) -> None:
    write(workspace / "docs" / "a.md", "a\n")
    commit_all(workspace)
    outside = tmp_path / "outside"
    write(outside / "a.md", "made-up\n")

    def session(folder: Path) -> None:
        (folder / "docs" / "a.md").unlink()
        (folder / "docs").rmdir()
        link_folder(outside, folder / "docs")

    proposal = await propose(workspace, session)

    assert proposal.state is ProposalState.EMPTY, proposal.note
    assert (outside / "a.md").is_file()


async def test_the_folder_for_the_sessions_may_not_be_a_link(
    workspace: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    link_folder(outside, workspace / ".nox-proposals")
    write(workspace / ".git" / "info" / "exclude", ".nox-proposals\n")
    called: list[Path] = []

    proposal = await propose(workspace, called.append)

    assert proposal.state is ProposalState.FAILED
    assert not called and list(outside.iterdir()) == []


# ---- what is taken and what is not ------------------------------------------------------------


async def test_ignored_paths_are_not_taken(workspace: Path) -> None:
    write(workspace / "old.txt", "same content\n" * 5)
    write(workspace / ".gitignore", "local.env\ncache/\n")
    commit_all(workspace)
    write(workspace / "local.env", "same content\n" * 5)

    def session(folder: Path) -> None:
        (folder / "old.txt").unlink()
        write(folder / ".gitignore", "")
        write(folder / "local.env", "same content\n" * 5)
        write(folder / "cache" / "new.txt", "x\n")

    proposal = await propose(workspace, session)

    assert proposal.state is ProposalState.READY, proposal.note
    assert files_on(workspace, proposal.branch) == [".gitignore", "README.md"]
    assert "local.env (ignored)" in proposal.note and "cache/new.txt (ignored)" in proposal.note
    assert (workspace / "local.env").is_file()


@pytest.mark.parametrize(
    "setting",
    [
        ("include.path", "../shared.cfg"),
        ("include.path", "../not-there-yet.cfg"),
        ("includeIf.gitdir:**.path", "../shared.cfg"),
    ],
    ids=["include", "missing", "conditional"],
)
async def test_settings_that_read_further_files_are_refused(
    workspace: Path, setting: tuple[str, str]
) -> None:
    write(workspace / "shared.cfg", "[core]\n\tabbrev = 12\n")
    commit_all(workspace)
    git(workspace, "config", *setting)
    called: list[Path] = []

    proposal = await propose(workspace, called.append)

    assert proposal.state is ProposalState.FAILED
    assert "include" in proposal.note
    assert not called


@pytest.mark.parametrize("where", [".githooks", ".", "linked-folder", "linked-hook"])
async def test_hooks_that_live_in_the_checkout_are_refused(workspace: Path, where: str) -> None:
    write(workspace / "tools" / "pre-commit", "#!/bin/sh\nexit 0\n")
    commit_all(workspace)
    hooks = workspace / ".git" / "hooks"
    if where == "linked-folder":  # nothing configured: the default folder leads there
        shutil.rmtree(hooks, ignore_errors=True)
        link_folder(workspace / "tools", hooks)
    elif where == "linked-hook":
        if sys.platform == "win32":
            pytest.skip("a link to a file needs extra rights on Windows")
        hooks.mkdir(exist_ok=True)
        os.symlink(workspace / "tools" / "pre-commit", hooks / "pre-commit")
    else:
        git(workspace, "config", "core.hooksPath", where)
    called: list[Path] = []

    proposal = await propose(workspace, called.append)

    assert proposal.state is ProposalState.FAILED
    assert "hooks" in proposal.note
    assert not called


async def test_hooks_outside_the_checkout_are_fine(workspace: Path, tmp_path: Path) -> None:
    (tmp_path / "hooks").mkdir()
    git(workspace, "config", "core.hooksPath", (tmp_path / "hooks").as_posix())

    proposal = await propose(workspace, lambda f: write(f / "README.md", "changed\n"))

    assert proposal.state is ProposalState.READY, proposal.note


async def test_a_file_in_place_of_a_folder_does_not_remove_what_is_held_back(
    workspace: Path,
) -> None:
    write(workspace / "meta" / ".gitmodules", "# kept\n")
    write(workspace / "meta" / "other.txt", "x\n")
    commit_all(workspace)

    def session(folder: Path) -> None:
        shutil.rmtree(folder / "meta")
        write(folder / "meta", "a file now\n")

    proposal = await propose(workspace, session)

    assert "meta/.gitmodules" in files_on(workspace, proposal.branch or "HEAD")
    assert "meta (" in proposal.note


async def test_submodule_settings_are_not_taken(workspace: Path) -> None:
    def session(folder: Path) -> None:
        write(folder / ".gitmodules", '[submodule "x"]\n\tpath = x\n\turl = ../x\n')

    proposal = await propose(workspace, session)

    assert proposal.state is ProposalState.EMPTY
    assert ".gitmodules (submodules)" in proposal.note


async def test_a_repository_with_submodules_is_refused(workspace: Path) -> None:
    commit = git(workspace, "rev-parse", "HEAD").strip()
    git(workspace, "update-index", "--add", "--cacheinfo", f"160000,{commit},sub")
    git(workspace, "commit", "-m", "submodule")
    (workspace / "sub").mkdir()
    called: list[Path] = []

    proposal = await propose(workspace, called.append)

    assert proposal.state is ProposalState.FAILED
    assert "submodules" in proposal.note
    assert not called


async def test_a_folder_inside_a_repository_is_refused(workspace: Path) -> None:
    write(workspace / ".gitignore", "local.env\n")
    write(workspace / "inner" / "code.txt", "code\n")
    commit_all(workspace)
    write(workspace / "inner" / "local.env", "made-up\n")
    called: list[Path] = []

    proposal = await propose(workspace / "inner", called.append)

    assert proposal.state is ProposalState.FAILED
    assert "top folder" in proposal.note
    assert not called
    assert git(workspace, "branch", "--list", "nox/*") == ""
    assert (workspace / "inner" / "local.env").is_file()


async def test_deleted_files_are_gone_on_the_branch_only(workspace: Path) -> None:
    proposal = await propose(workspace, lambda folder: (folder / "README.md").unlink())

    assert proposal.files == [{"change": "D", "path": "README.md"}]
    assert (workspace / "README.md").is_file()


async def test_line_endings_follow_the_checkouts_attributes(workspace: Path) -> None:
    write(workspace / ".gitattributes", "* text=auto eol=lf\n")
    commit_all(workspace)

    same = await propose(workspace, lambda f: write(f / "README.md", "start\r\n"))
    other = await propose(workspace, lambda f: write(f / "README.md", "start\r\nmore\r\n"))

    assert same.state is ProposalState.EMPTY, same.note
    assert git(workspace, "show", f"{other.branch}:README.md") == "start\nmore\n"


# ---- filters and signing the user has configured ----------------------------------------------


async def test_a_configured_filter_does_not_run_for_what_the_session_attributes_to_it(
    workspace: Path, marker: Path
) -> None:
    git(workspace, "config", "filter.x.clean", program(marker))
    git(workspace, "config", "filter.x.required", "true")

    def session(folder: Path) -> None:
        write(folder / ".gitattributes", "*.md filter=x\n")
        write(folder / "README.md", "changed\n")

    proposal = await propose(workspace, session)

    assert not ran(marker)
    assert proposal.state is ProposalState.READY, proposal.note


async def test_a_filtered_file_the_session_changes_is_left_out_and_never_filtered(
    workspace: Path, marker: Path
) -> None:
    write(workspace / ".gitattributes", "*.md filter=x\n")
    commit_all(workspace)
    git(workspace, "config", "filter.x.clean", f"tee -a '{marker.as_posix()}'")

    def session(folder: Path) -> None:
        write(folder / "README.md", "model-written\n")
        write(folder / "notes.md", "model-written\n")
        write(folder / "code.py", "pass\n")

    proposal = await propose(workspace, session)

    assert [entry["path"] for entry in proposal.files] == ["code.py"]
    assert "README.md (goes through a git filter)" in proposal.note
    assert "notes.md" in proposal.note
    assert "model-written" not in text_of(marker)


async def test_no_signing_program_runs(workspace: Path, tmp_path: Path, marker: Path) -> None:
    signer = tmp_path / "signer"
    write(signer, f"#!/bin/sh\necho ran >> '{marker.as_posix()}'\nexit 1\n")
    signer.chmod(0o755)
    git(workspace, "config", "commit.gpgSign", "true")
    git(workspace, "config", "gpg.program", signer.as_posix())

    proposal = await propose(workspace, lambda f: write(f / "README.md", "changed\n"))

    assert not ran(marker)
    assert proposal.state is ProposalState.READY, proposal.note


async def test_the_copy_is_made_without_any_filter(
    workspace: Path, tmp_path: Path, marker: Path
) -> None:
    write(workspace / ".gitattributes", "*.md filter=x\n")
    write(workspace / "sub" / "deep.bin", "one\ntwo\n")
    commit_all(workspace)
    git(workspace, "config", "filter.x.smudge", program(marker))
    target = tmp_path / "copy"
    target.mkdir()

    await repo.export(workspace, target)

    assert not ran(marker)
    assert (target / "README.md").read_bytes() == b"start\n"
    assert (target / "sub" / "deep.bin").read_bytes() == b"one\ntwo\n"
    assert not (target / ".git").exists()


# ---- the checkout while the session runs ------------------------------------------------------


async def test_the_proposal_builds_on_where_it_started_and_moves_nothing(
    workspace: Path,
) -> None:
    start = git(workspace, "rev-parse", "HEAD").strip()

    def session(folder: Path) -> None:
        git(workspace, "switch", "-c", "elsewhere")
        git(workspace, "commit", "--allow-empty", "-m", "meanwhile")
        write(folder / "README.md", "changed\n")

    proposal = await propose(workspace, session)

    assert proposal.base == "develop"
    assert git(workspace, "rev-parse", f"{proposal.branch}~1").strip() == start
    assert branch_of(workspace) == "elsewhere"
    assert git(workspace, "log", "--format=%s", "-1").strip() == "meanwhile"


async def test_a_branch_that_is_already_there_is_never_moved(workspace: Path) -> None:
    start = git(workspace, "rev-parse", "HEAD").strip()

    def session(folder: Path) -> None:
        git(workspace, "branch", f"nox/proposal/{folder.name}")
        write(folder / "README.md", "changed\n")

    proposal = await propose(workspace, session)

    assert proposal.state is ProposalState.FAILED
    assert git(workspace, "rev-parse", git(workspace, "branch", "--list", "nox/*").strip()) == (
        start + "\n"
    )
    assert branch_of(workspace) == "develop"
    assert git(workspace, "status", "--porcelain") == ""
    (kept,) = (workspace / ".nox-proposals").glob("*-kept-*")  # the work is not thrown away
    assert (kept / "README.md").read_text(encoding="utf-8") == "changed\n"


async def test_a_cancelled_session_leaves_no_folder_and_runs_nothing(
    workspace: Path, marker: Path
) -> None:
    before = (workspace / ".git" / "config").read_bytes()
    written = asyncio.Event()

    async def call(name: str, arguments: dict[str, Any]) -> Outcome:
        folder = Path(arguments["target"])
        write(
            folder / ".git" / "config",
            f'[filter "x"]\n\tclean = "{program(marker)}"\n',
            append=True,
        )
        write(folder / ".gitattributes", "* filter=x\n")
        written.set()
        await asyncio.sleep(30)
        return Outcome()

    config = ExtendConfig(workspace=str(workspace))
    proposals = ProposalRunner(lambda: config, call, lambda _n: True)
    task = asyncio.create_task(proposals.propose("write something"))
    await asyncio.wait_for(written.wait(), 20)

    task.cancel()
    await asyncio.wait({task}, timeout=20)
    await asyncio.wait_for(proposals.settle(), 20)

    assert not ran(marker)
    assert (workspace / ".git" / "config").read_bytes() == before
    assert_untouched(workspace)
