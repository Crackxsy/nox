"""The coding session can write anywhere in the checkout, `.git` included: nothing it puts into
git's settings or attributes is ever run, and the user's ignored files stay theirs."""

from __future__ import annotations

import asyncio
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from nox.core.config.extend import ExtendConfig
from nox.extend import repo
from nox.extend.model import ProposalState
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


def program(marker: Path) -> str:
    """A command line git would run through its shell; it leaves `marker` behind."""
    return f"echo ran >> '{marker.as_posix()}'; cat"


def commit_all(workspace: Path, message: str = "more") -> None:
    git(workspace, "add", "-A")
    git(workspace, "commit", "-m", message)


def engine(workspace: Path, session: Callable[[], None]) -> ProposalRunner:
    config = ExtendConfig(workspace=str(workspace))

    async def call(name: str, arguments: dict[str, Any]) -> Outcome:
        session()
        return Outcome()

    return ProposalRunner(lambda: config, call, lambda _n: True)


def write(path: Path, text: str, *, append: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a" if append else "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def branch_of(workspace: Path) -> str:
    return git(workspace, "rev-parse", "--abbrev-ref", "HEAD").strip()


# ---- what the session writes -----------------------------------------------------------------


async def test_a_filter_the_session_configures_is_not_run_and_is_taken_back(
    workspace: Path, marker: Path
) -> None:
    before = (workspace / ".git" / "config").read_bytes()

    def session() -> None:
        section = f'[filter "x"]\n\tclean = "{program(marker)}"\n\tsmudge = "{program(marker)}"\n'
        write(workspace / ".git" / "config", section, append=True)
        write(workspace / ".gitattributes", "* filter=x\n")
        write(workspace / "README.md", "changed\n")

    proposal = await engine(workspace, session).propose("write something into the readme")

    assert not ran(marker)
    assert proposal.state is ProposalState.FAILED
    assert "git settings" in proposal.note
    assert (workspace / ".git" / "config").read_bytes() == before
    assert b"filter" in (workspace / ".git" / "config.nox-changed").read_bytes()
    assert branch_of(workspace) == "develop"
    assert (workspace / "README.md").read_text(encoding="utf-8") == "start\n"


@pytest.mark.parametrize("name", ["info/attributes", "hooks/pre-commit", "config.worktree"])
async def test_a_settings_file_the_session_writes_is_set_aside(workspace: Path, name: str) -> None:
    target = workspace / ".git" / name

    def session() -> None:
        write(target, "[core]\n" if name == "config.worktree" else "#!/bin/sh\n")
        write(workspace / "README.md", "changed\n")

    proposal = await engine(workspace, session).propose("write something into the readme")

    assert proposal.state is ProposalState.FAILED
    assert not target.exists()
    assert target.with_name(f"{target.name}.nox-changed").is_file()
    assert branch_of(workspace) == "develop"


async def test_a_change_that_cannot_be_taken_back_stops_every_git_command(
    workspace: Path, marker: Path
) -> None:
    """An included file in the checkout is part of git's settings and not Nox's to rewrite."""
    write(workspace / "shared.cfg", "[core]\n\tabbrev = 12\n")
    commit_all(workspace)
    git(workspace, "config", "include.path", "../shared.cfg")

    def session() -> None:
        write(workspace / "shared.cfg", f'[filter "x"]\n\tclean = "{program(marker)}"\n')
        write(workspace / ".gitattributes", "* filter=x\n")

    proposal = await engine(workspace, session).propose("write something into the readme")

    assert proposal.state is ProposalState.FAILED
    assert "switch back" in proposal.note
    assert not ran(marker)
    assert branch_of(workspace).startswith("nox/proposal/"), "nothing was run after that"


async def test_a_cancelled_session_that_changed_the_settings_runs_nothing_either(
    workspace: Path, marker: Path
) -> None:
    before = (workspace / ".git" / "config").read_bytes()
    written = asyncio.Event()

    async def call(name: str, arguments: dict[str, Any]) -> Outcome:
        write(
            workspace / ".git" / "config",
            f'[filter "x"]\n\tclean = "{program(marker)}"\n',
            append=True,
        )
        write(workspace / ".gitattributes", "* filter=x\n")
        written.set()
        await asyncio.sleep(30)
        return Outcome()

    config = ExtendConfig(workspace=str(workspace))
    proposals = ProposalRunner(lambda: config, call, lambda _n: True)
    task = asyncio.create_task(proposals.propose("write something into the readme"))
    await asyncio.wait_for(written.wait(), 20)

    task.cancel()
    await asyncio.wait({task}, timeout=20)
    await asyncio.wait_for(proposals.settle(), 20)

    assert not ran(marker)
    assert (workspace / ".git" / "config").read_bytes() == before
    assert branch_of(workspace) == "develop"


async def test_what_an_editor_notes_about_the_branch_is_no_change(workspace: Path) -> None:
    def session() -> None:
        git(workspace, "config", "branch.develop.vscode-merge-base", "origin/develop")
        write(workspace / "README.md", "changed\n")

    proposal = await engine(workspace, session).propose("write something into the readme")

    assert proposal.state is ProposalState.READY, proposal.note


# ---- what was configured before ---------------------------------------------------------------


async def test_a_configured_filter_is_off_for_what_the_session_attributes_to_it(
    workspace: Path, marker: Path
) -> None:
    git(workspace, "config", "filter.x.clean", program(marker))
    git(workspace, "config", "filter.x.required", "true")

    def session() -> None:
        write(workspace / ".gitattributes", "*.md filter=x\n")
        write(workspace / "README.md", "changed\n")

    proposal = await engine(workspace, session).propose("write something into the readme")

    assert not ran(marker)
    assert proposal.state is ProposalState.READY, proposal.note


async def test_a_checkout_with_filtered_files_is_refused(workspace: Path, marker: Path) -> None:
    write(workspace / ".gitattributes", "*.md filter=x\n")
    commit_all(workspace)
    git(workspace, "config", "filter.x.clean", program(marker))
    called: list[int] = []

    proposal = await engine(workspace, lambda: called.append(1)).propose("change the readme")

    assert proposal.state is ProposalState.FAILED
    assert "filter" in proposal.note
    assert not called and not ran(marker)


async def test_no_signing_program_runs(workspace: Path, tmp_path: Path, marker: Path) -> None:
    signer = tmp_path / "signer"
    write(signer, f"#!/bin/sh\necho ran >> '{marker.as_posix()}'\nexit 1\n")
    signer.chmod(0o755)
    git(workspace, "config", "commit.gpgSign", "true")
    git(workspace, "config", "gpg.program", signer.as_posix())

    proposal = await engine(workspace, lambda: write(workspace / "README.md", "changed\n")).propose(
        "write something into the readme"
    )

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


# ---- the user's ignored files and folders -----------------------------------------------------


async def test_an_ignored_file_that_looks_like_a_rename_stays_the_users(
    workspace: Path,
) -> None:
    write(workspace / "old.txt", "same content\n" * 5)
    write(workspace / ".gitignore", "local.env\n")
    commit_all(workspace)
    write(workspace / "local.env", "same content\n" * 5)

    def session() -> None:
        (workspace / "old.txt").unlink()
        write(workspace / ".gitignore", "")

    proposal = await engine(workspace, session).propose("tidy up")

    assert proposal.state is ProposalState.READY, proposal.note
    assert (workspace / "local.env").is_file()
    assert "local.env" not in git(workspace, "ls-tree", "-r", "--name-only", proposal.branch)


async def test_a_folder_inside_a_repository_is_refused(workspace: Path) -> None:
    write(workspace / ".gitignore", "local.env\n")
    write(workspace / "inner" / "code.txt", "code\n")
    commit_all(workspace)
    write(workspace / "inner" / "local.env", "made-up\n")
    called: list[int] = []

    proposal = await engine(workspace / "inner", lambda: called.append(1)).propose("change it")

    assert proposal.state is ProposalState.FAILED
    assert "top folder" in proposal.note
    assert not called
    assert git(workspace, "branch", "--list", "nox/*") == ""
    assert (workspace / "inner" / "local.env").is_file()


async def test_nothing_is_run_from_a_repository_the_session_nests_inside(
    workspace: Path, marker: Path
) -> None:
    nested = workspace / "vendor"

    def session() -> None:
        nested.mkdir()
        git(nested, "init", "-b", "main")
        git(nested, "config", "user.email", "test@example.invalid")
        git(nested, "config", "user.name", "Test")
        write(nested / "file.txt", "one\n")
        commit_all(nested)
        git(nested, "config", "filter.y.clean", program(marker))
        git(nested, "config", "core.fsmonitor", program(marker))
        write(nested / ".gitattributes", "* filter=y\n")
        write(nested / "file.txt", "two\n")

    proposals = engine(workspace, session)

    await proposals.propose("add a library")
    await proposals.propose("and once more")

    assert not ran(marker)
    assert branch_of(workspace) == "develop"
