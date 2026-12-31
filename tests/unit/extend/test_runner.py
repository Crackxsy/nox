"""Proposing a change to Nox, against a real git repository.

A temporary repo rather than a mocked one, because the property worth testing is the one a mock
would have granted for free: that the user's checkout is put back on *every* path out. A proposal
that fails halfway and leaves the repository sitting on a branch nobody made is the failure this
design exists to avoid, and it is invisible until it happens to someone.

The coding session itself is a stand-in. It is the Claude Code CLI; running it in a unit test would
be testing Anthropic's product, slowly.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from nox.core.config.extend import ExtendConfig
from nox.extend.model import ProposalState
from nox.extend.runner import CODING_TOOL, ProposalRunner
from tests._fake_sandbox import StandInSandbox


class Outcome:
    def __init__(self, ok: bool = True, error: str | None = None, session: str = "ended") -> None:
        self.ok = ok
        self.data: dict[str, Any] | None = {"outcome": session}
        self.error = error


def git(where: Path, *arguments: str) -> str:
    done = subprocess.run(["git", "-C", str(where), *arguments], capture_output=True, check=True)
    return done.stdout.decode("utf-8", errors="replace")


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """A repository with one commit, on a branch with a name worth putting back."""
    place = tmp_path / "checkout"
    place.mkdir()
    git(place, "init", "-b", "develop")
    git(place, "config", "user.email", "test@example.invalid")
    git(place, "config", "user.name", "Test")
    (place / "README.md").write_text("start\n", encoding="utf-8")
    git(place, "add", "-A")
    git(place, "commit", "-m", "first")
    return place


def config(workspace: Path | None = None, **over: Any) -> ExtendConfig:
    payload: dict[str, Any] = {"workspace": str(workspace) if workspace else ""}
    payload.update(over)
    return ExtendConfig.model_validate(payload)


def link(target: Path, at: Path) -> None:
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(at))
    else:
        at.symlink_to(target, target_is_directory=True)


def folder_of(arguments: dict[str, Any]) -> Path:
    """Where the coding session was told to work."""
    return Path(arguments["target"])


def runner(
    settings: ExtendConfig,
    *,
    writes: str | None = "changed\n",
    ok: bool = True,
    session: str = "ended",
    known: bool = True,
    sandbox: Any = None,
) -> tuple[ProposalRunner, list[str]]:
    """A runner whose "coding session" writes a file, or does not, or fails."""
    called: list[str] = []

    async def call(name: str, arguments: dict[str, Any]) -> Outcome:
        called.append(name)
        if writes is not None:
            (folder_of(arguments) / "README.md").write_text(writes, encoding="utf-8")
        return Outcome(ok=ok, error=None if ok else "the session fell over", session=session)

    confined = sandbox if sandbox is not None else StandInSandbox()
    engine = ProposalRunner(lambda: settings, call, lambda _n: known, sandbox=lambda: confined)
    return engine, called


# ---- the checkout comes back ---------------------------------------------------------------


async def test_a_proposal_leaves_the_checkout_where_it_was(workspace: Path) -> None:
    """The property the whole design rests on."""
    engine, _ = runner(config(workspace))

    await engine.propose("write something into the readme")

    assert git(workspace, "rev-parse", "--abbrev-ref", "HEAD").strip() == "develop"


async def test_the_checkout_comes_back_even_when_the_session_fails(workspace: Path) -> None:
    engine, _ = runner(config(workspace), ok=False)

    proposal = await engine.propose("write something into the readme")

    assert proposal.state is ProposalState.FAILED
    assert git(workspace, "rev-parse", "--abbrev-ref", "HEAD").strip() == "develop"


async def test_a_failed_sessions_half_finished_work_never_reaches_the_users_checkout(
    workspace: Path,
) -> None:
    """git carries uncommitted changes across a checkout: without parking them on the proposal's
    branch first, a crashed session's edits would land in the user's own working tree."""
    engine, _ = runner(config(workspace), ok=False)

    proposal = await engine.propose("write something into the readme")

    assert (workspace / "README.md").read_text(encoding="utf-8") == "start\n"
    assert git(workspace, "status", "--porcelain") == ""
    kept = git(workspace, "show", f"{proposal.branch}:README.md")
    assert kept == "changed\n", "the unfinished work is kept, on the proposal's branch"


async def test_a_session_that_did_not_end_is_a_failure_not_an_empty_proposal(
    workspace: Path,
) -> None:
    """The call returning is not the session succeeding: "failed" is not "changed nothing"."""
    engine, _ = runner(config(workspace), writes=None, session="failed")

    proposal = await engine.propose("write something into the readme")

    assert proposal.state is ProposalState.FAILED
    assert "failed" in proposal.note


async def test_an_empty_proposal_passes_on_what_the_session_said(workspace: Path) -> None:
    """ "Changed nothing" alone leaves the user guessing; the session usually says why."""

    async def call(name: str, arguments: dict[str, Any]) -> Outcome:
        answer = Outcome()
        answer.data = {"outcome": "ended", "summary": "That function already exists."}
        return answer

    engine = ProposalRunner(lambda: config(workspace), call, lambda _n: True)

    proposal = await engine.propose("write something into the readme")

    assert proposal.state is ProposalState.EMPTY
    assert proposal.note.endswith("it said: That function already exists.")


async def test_what_the_test_run_writes_never_reaches_the_checkout(workspace: Path) -> None:
    """Caches and reports from the suite stay in its throwaway copy - they are neither on the
    user's checkout nor on the proposal's branch - and the result reads without escapes."""
    import sys

    suite = (
        "import sys; open('left.txt', 'w').write('x'); "
        "sys.stdout.write(chr(27) + '[32m1 passed' + chr(27) + '[0m')"
    )
    engine, _ = runner(config(workspace, test_command=[sys.executable, "-c", suite]))

    proposal = await engine.propose("write something into the readme")

    assert proposal.state is ProposalState.READY
    assert proposal.tests == "1 passed"
    assert not (workspace / "left.txt").exists()
    assert git(workspace, "status", "--porcelain") == ""
    assert git(workspace, "log", "--format=%s", f"develop..{proposal.branch}").splitlines() == [
        "proposal: write something into the readme"
    ]


async def test_the_work_is_on_a_branch_and_not_on_the_users_own(workspace: Path) -> None:
    engine, _ = runner(config(workspace))

    proposal = await engine.propose("write something into the readme")

    assert proposal.branch.startswith("nox/proposal/")
    # The branch has the change; `develop` does not. Nothing was merged.
    assert "changed" in git(workspace, "show", f"{proposal.branch}:README.md")
    assert "start" in (workspace / "README.md").read_text(encoding="utf-8")


# ---- a proposal that is cancelled ----------------------------------------------------------


def branch_of(workspace: Path) -> str:
    return git(workspace, "rev-parse", "--abbrev-ref", "HEAD").strip()


async def test_the_sessions_folder_is_kept_while_the_session_still_writes(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cancelling the call does not end the session at once; until it has ended its folder is
    neither read nor removed."""
    monkeypatch.setattr("nox.extend.runner.RESTORE_WAIT_S", 0.1)
    started, ended = asyncio.Event(), asyncio.Event()
    folders: list[Path] = []

    async def call(name: str, arguments: dict[str, Any]) -> Outcome:
        folders.append(folder_of(arguments))
        (folders[0] / "README.md").write_text("half\n", encoding="utf-8")
        started.set()
        await asyncio.sleep(30)
        return Outcome()

    engine = ProposalRunner(
        lambda: config(workspace), call, lambda _n: True, session_ended=ended.wait
    )
    task = asyncio.create_task(engine.propose("write something into the readme"))
    await asyncio.wait_for(started.wait(), 10)

    task.cancel()
    done, _ = await asyncio.wait({task}, timeout=10)

    assert done == {task} and task.cancelled()
    assert branch_of(workspace) == "develop"
    refused = await engine.propose("another change to the readme")
    assert refused.state is ProposalState.FAILED
    assert "still" in refused.note

    (folders[0] / "README.md").write_text("late\n", encoding="utf-8")
    ended.set()
    await asyncio.wait_for(engine.settle(), 10)

    assert not folders[0].exists()
    assert branch_of(workspace) == "develop"
    assert git(workspace, "status", "--porcelain") == ""
    branch = git(workspace, "branch", "--list", "nox/*").strip()
    assert git(workspace, "show", f"{branch}:README.md") == "late\n"


async def test_a_cancelled_proposal_leaves_the_checkout_where_it_was(workspace: Path) -> None:
    started = asyncio.Event()

    async def call(name: str, arguments: dict[str, Any]) -> Outcome:
        started.set()
        await asyncio.sleep(30)
        return Outcome()

    engine = ProposalRunner(lambda: config(workspace), call, lambda _n: True)
    task = asyncio.create_task(engine.propose("write something into the readme"))
    await asyncio.wait_for(started.wait(), 10)

    task.cancel()
    await asyncio.wait({task}, timeout=10)

    assert branch_of(workspace) == "develop"


@pytest.mark.parametrize("how", ["cancel", "timeout"])
async def test_the_test_run_and_what_it_started_end_with_the_proposal(
    workspace: Path, tmp_path: Path, how: str
) -> None:
    import sys

    import psutil

    pidfile = tmp_path / "child"
    suite = (
        "import subprocess, sys, time; "
        "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
        f"open({pidfile.as_posix()!r}, 'w').write(str(c.pid)); time.sleep(30)"
    )
    settings = config(
        workspace,
        test_command=[sys.executable, "-c", suite],
        test_timeout_s=3 if how == "timeout" else 60,
    )
    engine, _ = runner(settings)
    task = asyncio.create_task(engine.propose("write something into the readme"))
    for _ in range(200):
        if pidfile.is_file() and pidfile.read_text():
            break
        await asyncio.sleep(0.05)
    child = int(pidfile.read_text())
    try:
        if how == "cancel":
            task.cancel()
        await asyncio.wait({task}, timeout=15)

        assert task.done()
        for _ in range(100):
            if not psutil.pid_exists(child):
                break
            await asyncio.sleep(0.05)
        assert not psutil.pid_exists(child)
    finally:
        if psutil.pid_exists(child):
            psutil.Process(child).kill()


# ---- what it reports -----------------------------------------------------------------------


async def test_a_change_is_reported_as_a_diff(workspace: Path) -> None:
    engine, called = runner(config(workspace))

    proposal = await engine.propose("write something into the readme")

    assert proposal.state is ProposalState.READY
    assert [entry["path"] for entry in proposal.files] == ["README.md"]
    assert "1 file changed" in proposal.summary
    assert called == [CODING_TOOL]


async def test_a_session_that_changed_nothing_says_so(workspace: Path) -> None:
    """Not a failure and not a success: there is no diff to read, and that is the answer."""
    engine, _ = runner(config(workspace), writes=None)

    proposal = await engine.propose("think about the readme")

    assert proposal.state is ProposalState.EMPTY
    assert "changed nothing" in proposal.note


async def test_without_a_test_command_it_does_not_claim_the_tests_passed(
    workspace: Path,
) -> None:
    engine, _ = runner(config(workspace))

    proposal = await engine.propose("write something into the readme")

    assert "no test command is configured" in proposal.tests


async def test_a_failing_suite_is_reported_with_the_diff_kept(workspace: Path) -> None:
    """The branch stays: a diff that fails its tests is still the evidence of what went wrong."""
    import sys

    settings = config(
        workspace,
        test_command=[sys.executable, "-c", "import sys; print('boom'); sys.exit(1)"],
    )
    engine, _ = runner(settings)

    proposal = await engine.propose("write something into the readme")

    assert proposal.state is ProposalState.TESTS_FAILED
    assert "boom" in proposal.tests
    assert proposal.files, "the diff has to survive a red suite"


# ---- the reasons it will not start ----------------------------------------------------------


async def test_no_workspace_means_no_proposal(tmp_path: Path) -> None:
    engine, called = runner(config())

    proposal = await engine.propose("change something")

    assert proposal.state is ProposalState.FAILED
    assert "extend.workspace" in proposal.note
    assert called == [], "nothing may be asked for before there is somewhere to put it"


async def test_a_folder_that_is_not_a_repository_is_refused(tmp_path: Path) -> None:
    plain = tmp_path / "not-a-repo"
    plain.mkdir()
    engine, called = runner(config(plain))

    proposal = await engine.propose("change something")

    assert "not a git repository" in proposal.note
    assert called == []


async def test_without_the_coding_plugin_it_says_which_profile_to_use(workspace: Path) -> None:
    engine, called = runner(config(workspace), known=False)

    proposal = await engine.propose("change something")

    assert "coding profile" in proposal.note
    assert called == []


async def test_switched_off_means_off(workspace: Path) -> None:
    engine, called = runner(config(workspace, enabled=False))

    proposal = await engine.propose("change something")

    assert "switched off" in proposal.note
    assert called == []


# ---- the record ------------------------------------------------------------------------------


async def test_the_newest_proposal_is_first_and_the_list_is_bounded(workspace: Path) -> None:
    engine, _ = runner(config(workspace, keep=2))

    for index in range(3):
        await engine.propose(f"change number {index}")

    kept = engine.all()
    assert len(kept) == 2
    assert kept[0].intent == "change number 2"
    assert engine.get(kept[0].id) is kept[0]


# ---- where the tests run ---------------------------------------------------------------------


def marker_suite(marker: Path) -> list[str]:
    import sys

    return [sys.executable, "-c", f"open({marker.as_posix()!r}, 'w').write('ran')"]


async def test_the_tests_run_in_the_sandbox_on_a_throwaway_copy(workspace: Path) -> None:
    import sys

    box = StandInSandbox()
    settings = config(workspace, test_command=[sys.executable, "-c", "print('ok')"])
    engine, _ = runner(settings, sandbox=box)

    proposal = await engine.propose("write something into the readme")

    assert proposal.state is ProposalState.READY
    (start,) = box.starts
    assert start["argv"] == [sys.executable, "-c", "print('ok')"]
    assert start["cwd"] != workspace and not start["cwd"].is_relative_to(workspace)
    assert start["files"] == ["README.md"], "the committed files, and no .git"
    assert not start["env"]
    assert start["egress"] is None or not start["egress"].wants_network
    assert not start["cwd"].exists(), "the copy is removed afterwards"


async def test_the_copy_holds_the_change_and_not_the_users_ignored_files(
    workspace: Path,
) -> None:
    import sys

    (workspace / ".gitignore").write_text("local.env\n", encoding="utf-8")
    git(workspace, "add", "-A")
    git(workspace, "commit", "-m", "ignore")
    (workspace / "local.env").write_text("made-up\n", encoding="utf-8")
    box = StandInSandbox()
    settings = config(
        workspace,
        test_command=[sys.executable, "-c", "print(open('README.md').read())"],
    )
    engine, _ = runner(settings, sandbox=box)

    proposal = await engine.propose("write something into the readme")

    assert proposal.tests == "changed"
    assert "local.env" not in box.starts[0]["files"]


def _refusing() -> Any:
    from nox.sandbox.model import SandboxUnavailable

    raise SandboxUnavailable("no backend here")


@pytest.mark.parametrize(
    "factory", [None, _refusing, lambda: StandInSandbox(strong=False)], ids=["none", "no", "weak"]
)
async def test_without_a_strong_sandbox_nothing_is_tested(
    workspace: Path, tmp_path: Path, factory: Any
) -> None:
    marker = tmp_path / "ran"
    settings = config(workspace, test_command=marker_suite(marker))

    async def call(name: str, arguments: dict[str, Any]) -> Outcome:
        (folder_of(arguments) / "README.md").write_text("changed\n", encoding="utf-8")
        return Outcome()

    engine = ProposalRunner(lambda: settings, call, lambda _n: True, sandbox=factory)

    proposal = await engine.propose("write something into the readme")

    assert not marker.exists()
    assert proposal.state is ProposalState.TESTS_FAILED
    assert "not run" in proposal.tests
    assert proposal.files, "the diff is still there to be read"
    assert branch_of(workspace) == "develop"


async def test_a_sandbox_that_refuses_the_run_is_not_a_pass(
    workspace: Path, tmp_path: Path
) -> None:
    from nox.sandbox.model import SandboxUnavailable

    class Refusing(StandInSandbox):
        async def start(self, argv: list[str], **kwargs: Any) -> Any:
            raise SandboxUnavailable("not today")

    marker = tmp_path / "ran"
    engine, _ = runner(config(workspace, test_command=marker_suite(marker)), sandbox=Refusing())

    proposal = await engine.propose("write something into the readme")

    assert proposal.state is ProposalState.TESTS_FAILED
    assert "not run" in proposal.tests
    assert not marker.exists()


async def test_hooks_of_the_checkout_are_not_run(workspace: Path, tmp_path: Path) -> None:
    """Nox's own git commands run no hook, the user's included."""
    marker = tmp_path / "hook-ran"
    hooks = workspace / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    for name in ("pre-commit", "post-checkout", "reference-transaction"):
        (hooks / name).write_text(
            f"#!/bin/sh\necho ran >> '{marker.as_posix()}'\n", encoding="utf-8", newline="\n"
        )
        (hooks / name).chmod(0o755)
    engine, _ = runner(config(workspace))

    proposal = await engine.propose("write something into the readme")

    assert proposal.state is ProposalState.READY
    assert not marker.exists()


# ---- the user's unsaved work ------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["changed", "new", "staged"])
async def test_uncommitted_work_means_no_proposal(workspace: Path, kind: str) -> None:
    target = workspace / ("notes.txt" if kind == "new" else "README.md")
    target.write_text("mine\n", encoding="utf-8")
    if kind == "staged":
        git(workspace, "add", "-A")
    before = git(workspace, "status", "--porcelain")
    engine, called = runner(config(workspace))

    proposal = await engine.propose("write something into the readme")

    assert proposal.state is ProposalState.FAILED
    assert "uncommitted" in proposal.note
    assert called == []
    assert target.read_text(encoding="utf-8") == "mine\n"
    assert git(workspace, "status", "--porcelain") == before
    assert branch_of(workspace) == "develop"
    assert git(workspace, "branch", "--list", "nox/*") == ""


async def test_a_detached_checkout_is_refused(workspace: Path) -> None:
    """There would be no branch to go back to."""
    git(workspace, "checkout", "--detach")
    engine, called = runner(config(workspace))

    proposal = await engine.propose("write something into the readme")

    assert proposal.state is ProposalState.FAILED
    assert called == []
    assert git(workspace, "branch", "--list", "nox/*") == ""


async def test_a_second_proposal_waits_for_the_first(workspace: Path) -> None:
    release = asyncio.Event()
    calls = 0

    async def call(name: str, arguments: dict[str, Any]) -> Outcome:
        nonlocal calls
        calls += 1
        await release.wait()
        (folder_of(arguments) / "README.md").write_text("changed\n", encoding="utf-8")
        return Outcome()

    engine = ProposalRunner(lambda: config(workspace), call, lambda _n: True)
    first = asyncio.create_task(engine.propose("write something into the readme"))
    second = asyncio.create_task(engine.propose("another change to the readme"))
    refused = await asyncio.wait_for(second, 10)
    release.set()
    done = await asyncio.wait_for(first, 20)

    assert refused.state is ProposalState.FAILED
    assert done.state is ProposalState.READY
    assert calls == 1
    assert git(workspace, "branch", "--list", "nox/*").strip() == done.branch
    assert branch_of(workspace) == "develop"


async def test_an_ignored_file_the_session_stops_ignoring_stays_the_users(
    workspace: Path,
) -> None:
    (workspace / ".gitignore").write_text("local.env\ncache/\n", encoding="utf-8")
    git(workspace, "add", "-A")
    git(workspace, "commit", "-m", "ignore")
    (workspace / "local.env").write_text("made-up\n", encoding="utf-8")
    (workspace / "cache").mkdir()
    (workspace / "cache" / "data").write_text("mine\n", encoding="utf-8")

    async def call(name: str, arguments: dict[str, Any]) -> Outcome:
        folder = folder_of(arguments)
        assert not (folder / "local.env").exists(), "the session never sees ignored files"
        (folder / ".gitignore").write_text("", encoding="utf-8")
        (folder / "local.env").write_text("from the session\n", encoding="utf-8")
        return Outcome()

    engine = ProposalRunner(lambda: config(workspace), call, lambda _n: True)

    proposal = await engine.propose("stop ignoring things")

    assert proposal.state is ProposalState.READY
    assert [entry["path"] for entry in proposal.files] == [".gitignore"]
    assert "local.env (ignored)" in proposal.note
    assert (workspace / "local.env").read_text(encoding="utf-8") == "made-up\n"
    assert (workspace / "cache" / "data").read_text(encoding="utf-8") == "mine\n"


async def test_what_the_user_saves_while_the_tests_run_stays_theirs(
    workspace: Path,
) -> None:
    import sys

    class Saving(StandInSandbox):
        async def start(self, argv: list[str], **kwargs: Any) -> Any:
            (workspace / "mine.txt").write_text("saved\n", encoding="utf-8")
            return await super().start(argv, **kwargs)

    settings = config(workspace, test_command=[sys.executable, "-c", "print('ok')"])
    engine, _ = runner(settings, sandbox=Saving())

    proposal = await engine.propose("write something into the readme")

    assert branch_of(workspace) == "develop"
    assert (workspace / "mine.txt").read_text(encoding="utf-8") == "saved\n"
    assert "mine.txt" not in git(workspace, "log", "--name-only", f"develop..{proposal.branch}")


async def test_a_cancel_during_the_tests_removes_the_copy(workspace: Path, tmp_path: Path) -> None:
    import sys

    box = StandInSandbox()
    settings = config(workspace, test_command=[sys.executable, "-c", "import time; time.sleep(30)"])
    engine, _ = runner(settings, sandbox=box)
    task = asyncio.create_task(engine.propose("write something into the readme"))
    for _ in range(400):
        if box.starts:
            break
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.2)
    (workspace / "mine.txt").write_text("saved\n", encoding="utf-8")

    task.cancel()
    await asyncio.wait({task}, timeout=15)

    assert task.cancelled()
    assert not box.starts[0]["cwd"].exists()
    assert branch_of(workspace) == "develop"
    assert (workspace / "mine.txt").read_text(encoding="utf-8") == "saved\n"


def kept_folder(note: str) -> Path:
    return Path(note.split("is kept in ", 1)[1])


async def test_work_that_cannot_be_taken_over_is_kept_as_plain_files(
    workspace: Path, tmp_path: Path
) -> None:
    """The session's folder may hold git settings the session wrote, and opening it would run
    them: what is kept is a copy without them and without links."""
    git(workspace, "branch", "nox")  # no branch below "nox/" can be made now
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "private.txt").write_text("not the session's\n", encoding="utf-8")

    async def call(name: str, arguments: dict[str, Any]) -> Outcome:
        folder = folder_of(arguments)
        (folder / "README.md").write_text("changed\n", encoding="utf-8")
        (folder / "sub" / ".git").mkdir(parents=True)
        (folder / "sub" / "new.py").write_text("new\n", encoding="utf-8")
        hostile = "[core]\n\tfsmonitor = echo\n"
        (folder / ".git" / "config").write_text(hostile, encoding="utf-8")
        (folder / "sub" / ".git" / "config").write_text(hostile, encoding="utf-8")
        # What makes a folder a bare repository without any `.git`.
        (folder / "bare" / "objects").mkdir(parents=True)
        (folder / "bare" / "objects" / "GIT~1").write_text("x\n", encoding="utf-8")
        (folder / "bare" / "HEAD").write_text("ref: refs/heads/x\n", encoding="utf-8")
        (folder / "bare" / "config").write_text(hostile, encoding="utf-8")
        locked = folder / ".git" / "locked"
        locked.write_text("x\n", encoding="utf-8")
        locked.chmod(0o400)  # as git leaves its objects
        link(outside, folder / "linked")
        return Outcome()

    engine = ProposalRunner(lambda: config(workspace), call, lambda _n: True)

    proposal = await engine.propose("write something into the readme")

    assert proposal.state is ProposalState.FAILED
    kept = kept_folder(proposal.note)
    assert (kept / "README.md").read_text(encoding="utf-8") == "changed\n"
    assert (kept / "sub" / "new.py").read_text(encoding="utf-8") == "new\n"
    names = {path.name.casefold() for path in kept.rglob("*")}
    assert not names & {".git", "git~1", "head", "linked", "private.txt"}, names
    assert not (workspace / ".nox-proposals" / proposal.id).exists()
    assert git(workspace, "status", "--porcelain") == ""
    assert (outside / "private.txt").exists()


async def test_a_folder_that_could_not_be_cleaned_is_not_pointed_to(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    git(workspace, "branch", "nox")

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("nox.extend.repo.shutil.copyfile", refuse)
    engine, _ = runner(config(workspace))

    proposal = await engine.propose("write something into the readme")

    assert proposal.state is ProposalState.FAILED
    assert ".nox-proposals" not in proposal.note
    assert "could not be recovered" in proposal.note
    # Not lost either: nobody is sent there, but it is not thrown away.
    original = workspace / ".nox-proposals" / proposal.id
    assert (original / "README.md").read_text(encoding="utf-8") == "changed\n"
    assert [p.name for p in (workspace / ".nox-proposals").iterdir() if "kept" in p.name] == []
