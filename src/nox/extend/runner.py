"""Running one proposal: branch, session, tests, diff - and always back where we started.

It starts only at the top folder of a checkout with a branch checked out and nothing uncommitted,
one at a time, so that nothing of the user's is carried onto the proposal's branch.

The session can write into `.git` as well. When the git settings, attributes or hooks are not
what they were before it, the proposal fails and they are put back before git is used again; if
they cannot be, git is not used again and the checkout stays where it is.

The tests are code a model wrote a moment ago. They run in a strong sandbox on a throwaway copy of
the committed files - no `.git`, nothing ignored, no network, none of the core's variables - or
not at all.

The shape is a `try/finally` around somebody else's checkout, and the `finally` is the part that
matters. A proposal that fails halfway must not leave the user's repository sitting on a branch they
did not make: the next thing they do there would be on top of a machine's half-finished idea.

The change itself is written by the `coding` plugin, which already is the right tool for it - a
Claude Code session with Read, Edit, Write, Glob and Grep and deliberately no shell, scoped to a
workspace under its own `filesystem_roots`. This module does not write code. It prepares a place for
one to be written, asks, and reports what came back.

The checkout is only switched back once the coding session has ended: a cancelled call ends it a
moment later, and what it still writes belongs on the proposal's branch.

Nothing here merges, pushes or restarts anything.
"""

from __future__ import annotations

import asyncio
import re
import shutil
import tempfile
from collections import deque
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

from nox.core.config.extend import ExtendConfig
from nox.core.logging import get_logger
from nox.extend import repo
from nox.extend.model import Proposal, ProposalState
from nox.sandbox.model import SCRATCH_PREFIX, Limits, SandboxUnavailable
from nox.sandbox.process import MessageTooLarge, SandboxProcess
from nox.skills.testing import strong_sandbox

log = get_logger(__name__)

__all__ = ["CODING_TOOL", "ProposalRunner"]

#: The plugin tool that actually writes the change. Absent unless the `coding` plugin is running,
#: which it only does under the `coding` profile - a state the answer names rather than hides.
CODING_TOOL = "coding.session.start"

#: How long a proposal waits for its checkout to be put back. A session that has not ended by then
#: keeps the branch checked out, and the switch back happens once it has.
RESTORE_WAIT_S = 10.0


class Outcome(Protocol):
    ok: bool
    data: dict[str, Any] | None
    error: str | None


CallTool = Callable[[str, dict[str, Any]], Awaitable[Outcome]]
Known = Callable[[str], bool]


def _commit_message(intent: str, *, unfinished: bool = False) -> str:
    first = intent.strip().splitlines()[0][:72]
    return f"proposal (unfinished): {first}" if unfinished else f"proposal: {first}"


#: Lines of each of the test run's two streams that are kept, and of the report as a whole.
_TAIL_LINES = 20
_LINE_BYTES = 4096
_TEST_MEMORY_BYTES = 2 * 1024 * 1024 * 1024
_TEST_PROCESSES = 64

_NOT_RUN = "the tests were not run"
_NO_SANDBOX = (
    f"{_NOT_RUN}: they are code a model wrote, and there is no sandbox on this computer that "
    "hides your files and passwords from them"
)

#: Colour and cursor sequences a test runner writes; the result is read in a dashboard, not a TTY.
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def _session_failure(outcome: Outcome) -> str:
    """Why the coding session did not finish, or an empty string when it did.

    The call succeeding is not the session succeeding: `coding.session.start` answers with the
    session's own outcome, and a session that crashed or was cancelled is not one that "changed
    nothing".
    """
    if not outcome.ok:
        return str(outcome.error or "the coding session did not run")
    data = outcome.data or {}
    result = str(data.get("outcome", ""))
    if result == "ended":
        return ""
    detail = str(data.get("last_error") or "").strip()
    reason = f"the coding session ended as {result or 'unknown'}"
    return f"{reason}: {detail}" if detail else reason


class ProposalRunner:
    """Turns an intent into a branch someone can read, or into a sentence saying why not."""

    def __init__(
        self,
        settings: Callable[[], ExtendConfig],
        call_tool: CallTool,
        tool_known: Known,
        session_ended: Callable[[], Awaitable[None]] | None = None,
        sandbox: Callable[[], Any] | None = None,
    ) -> None:
        self._settings = settings
        self._call = call_tool
        self._known = tool_known
        self._session_ended = session_ended
        #: Builds the `nox.sandbox.Sandbox` the tests run in; without one nothing is tested.
        self._sandbox = sandbox
        self._busy = False
        #: Whether the session's work of the running proposal is committed: what is uncommitted
        #: after that is not the session's.
        self._committed = False
        #: What git ignored before the session of the running proposal.
        self._ignored: frozenset[str] = frozenset()
        #: The git settings as they were before the session, and what to say when they changed.
        self._settings_before: repo.Settings | None = None
        self._tampered = ""
        #: The settings could not be put back: git is not used on the checkout any more.
        self._stuck = False
        self._restoring: asyncio.Task[None] | None = None
        self._proposals: list[Proposal] = []

    # ---- what happened -------------------------------------------------------------------------

    def all(self) -> list[Proposal]:
        return list(self._proposals)

    def get(self, proposal_id: str) -> Proposal | None:
        return next((p for p in self._proposals if p.id == proposal_id), None)

    def _record(self, proposal: Proposal) -> Proposal:
        self._proposals.insert(0, proposal)
        del self._proposals[self._settings().keep :]
        log.info("extend.proposal", id=proposal.id, state=proposal.state.value)
        return proposal

    async def _why_not(self, config: ExtendConfig) -> str:
        """The reason a proposal cannot even be started, or an empty string."""
        if not config.enabled:
            return "self-extension is switched off (extend.enabled)"
        if self._restoring is not None and not self._restoring.done():
            return "an earlier coding session is still ending in this checkout; ask again later"
        if not config.workspace.strip():
            return (
                "no checkout is configured for this; name one in extend.workspace and Nox will "
                "propose changes on a branch there"
            )
        workspace = Path(config.workspace)
        if not await asyncio.to_thread(workspace.is_dir):
            return f"{workspace} is not there"
        if not await repo.is_repository(workspace):
            return f"{workspace} is not a git repository, so there is nowhere to put a branch"
        try:
            if await repo.folder_within(workspace):
                return (
                    f"{workspace} is a folder inside a repository; name the repository's top "
                    "folder in extend.workspace"
                )
            if await repo.filtered(workspace):
                return (
                    f"{workspace} has files that go through a git filter (such as git-lfs), which "
                    "is not run for proposals, so they would be committed wrong"
                )
            if await repo.current_branch(workspace) == "HEAD":
                return f"{workspace} has no branch checked out, so there is nothing to go back to"
            if await repo.is_dirty(workspace):
                return (
                    f"{workspace} has uncommitted changes; commit or stash them first, so that "
                    "they do not end up on the proposal's branch"
                )
        except repo.GitError as exc:
            return str(exc)
        if not self._known(CODING_TOOL):
            return (
                "the coding plugin is not running, and it is what writes the change. It only runs "
                "under the coding profile - switch to it and ask again"
            )
        return ""

    async def settle(self) -> None:
        """Until the checkout of the last proposal has been put back."""
        if self._restoring is not None:
            await asyncio.shield(self._restoring)

    # ---- the one thing it does -----------------------------------------------------------------

    async def propose(self, intent: str) -> Proposal:
        """Ask for a change, and come back with a branch or with the reason there is none."""
        config = self._settings()
        proposal_id = uuid4().hex[:12]
        if self._busy:  # one checkout: a second would branch off the first one's branch
            note = "another proposal is being worked on in this checkout; ask again later"
            return self._record(
                Proposal(id=proposal_id, intent=intent, state=ProposalState.FAILED, note=note)
            )
        self._busy = True
        try:
            return await self._propose(config, proposal_id, intent)
        finally:
            self._busy = False

    async def _propose(self, config: ExtendConfig, proposal_id: str, intent: str) -> Proposal:
        refuse = await self._why_not(config)
        if refuse:
            return self._record(
                Proposal(id=proposal_id, intent=intent, state=ProposalState.FAILED, note=refuse)
            )

        workspace = Path(config.workspace)
        base = await repo.current_branch(workspace)
        branch = ""
        self._committed = False
        self._settings_before, self._tampered, self._stuck = None, "", False
        try:
            self._ignored = await repo.ignored(workspace)
            branch = await repo.start_branch(workspace, config.branch_prefix, proposal_id)
            self._settings_before = await repo.read_settings(workspace)
            proposal = await self._work(proposal_id, intent, config, workspace, base, branch)
            return self._record(proposal)
        except repo.GitError as exc:
            return self._record(
                Proposal(
                    id=proposal_id,
                    intent=intent,
                    state=ProposalState.FAILED,
                    base=base,
                    branch=branch,
                    note=str(exc),
                )
            )
        finally:
            # Every path out, including the ones that raised. A checkout left on a machine's
            # half-finished branch is the surprise this whole design exists to avoid - and so is
            # its half-finished work: git carries uncommitted changes across a checkout, so a
            # session's unfinished work is committed on the proposal's branch first. Once its work
            # is committed, what is uncommitted is the user's and goes back with them.
            if branch:
                message = None if self._committed else _commit_message(intent, unfinished=True)
                await self._put_back(workspace, base, message)
            else:
                await repo.back_to(workspace, base)

    async def _put_back(self, workspace: Path, base: str, message: str | None) -> None:
        # A task of its own: a second cancellation ends the waiting, never the switch back.
        self._restoring = asyncio.create_task(self._restore(workspace, base, message))
        done, _ = await asyncio.wait({self._restoring}, timeout=RESTORE_WAIT_S)
        for task in done:
            task.result()
        if not done:
            log.warning("extend.checkout_restore_waiting", branch=base)

    async def _check_settings(self, base: str) -> str:
        """What to say when the session changed git's settings; they are put back first."""
        before = self._settings_before
        if before is None or self._stuck or not await repo.settings_changed(before):
            return self._tampered
        await asyncio.to_thread(repo.restore_settings, before)
        self._stuck = await repo.settings_changed(before)
        log.error("extend.git_settings_changed", put_back=not self._stuck)
        changed = "the git settings of the checkout were changed while the session ran"
        if self._stuck:
            self._tampered = (
                f"{changed} and could not be put back, so nothing was committed or switched back: "
                f"check them before using git there, then switch back to {base} yourself"
            )
        else:
            self._tampered = (
                f"{changed}; they were put back (the changed files are kept beside them, ending "
                "in .nox-changed) and nothing was tested"
            )
        return self._tampered

    async def _restore(self, workspace: Path, base: str, message: str | None) -> None:
        if self._session_ended is not None:
            await asyncio.sleep(0)  # a cancelled call passes its cancellation on first
            await self._session_ended()
        await self._check_settings(base)
        if self._stuck:
            return
        if message is not None:
            await self._keep_on_branch(workspace, message)
        await repo.back_to(workspace, base)

    async def _keep_on_branch(self, workspace: Path, message: str) -> None:
        try:
            if await repo.commit_all(workspace, message, never=self._ignored):
                log.warning("extend.leftovers_kept_on_branch", commit=message)
        except repo.GitError as exc:
            log.error("extend.leftovers_not_kept", error=str(exc))

    async def _work(
        self,
        proposal_id: str,
        intent: str,
        config: ExtendConfig,
        workspace: Path,
        base: str,
        branch: str,
    ) -> Proposal:
        outcome = await self._call(CODING_TOOL, {"target": str(workspace), "prompt": intent})
        tampered = await self._check_settings(base)
        if tampered:
            return Proposal(
                id=proposal_id,
                intent=intent,
                state=ProposalState.FAILED,
                base=base,
                branch=branch,
                note=tampered,
            )
        failure = _session_failure(outcome)
        if failure:
            return Proposal(
                id=proposal_id,
                intent=intent,
                state=ProposalState.FAILED,
                base=base,
                branch=branch,
                note=f"{failure}; anything it wrote is kept on {branch}, unfinished",
            )

        changed = await repo.commit_all(workspace, _commit_message(intent), never=self._ignored)
        self._committed = True
        if not changed:
            said = str((outcome.data or {}).get("summary") or "").strip()
            return Proposal(
                id=proposal_id,
                intent=intent,
                state=ProposalState.EMPTY,
                base=base,
                branch=branch,
                note=f"the session ran and changed nothing; it said: {said}"
                if said
                else "the session ran and changed nothing",
            )

        diff = await repo.diff_stat(workspace, base)
        tests, passed = await self._tests(config, workspace)
        return Proposal(
            id=proposal_id,
            intent=intent,
            state=ProposalState.READY if passed else ProposalState.TESTS_FAILED,
            base=base,
            branch=branch,
            files=diff.files,
            summary=diff.summary,
            tests=tests,
            note=f"on branch {branch}; nothing was merged",
        )

    async def _tests(self, config: ExtendConfig, workspace: Path) -> tuple[str, bool]:
        """What the suite said, and whether it passed. No command configured is not a pass."""
        if not config.test_command:
            return ("no test command is configured (extend.test_command), so nothing was run", True)
        sandbox = await asyncio.to_thread(self._strong_sandbox)
        if sandbox is None:
            return (_NO_SANDBOX, False)
        scratch = Path(tempfile.mkdtemp(prefix=SCRATCH_PREFIX))
        try:
            await repo.export(workspace, scratch)
            return await self._run_confined(sandbox, config, scratch)
        finally:
            await asyncio.to_thread(shutil.rmtree, scratch, True)

    def _strong_sandbox(self) -> Any | None:
        if self._sandbox is None:
            return None
        try:
            sandbox = self._sandbox()
        except Exception as exc:  # noqa: BLE001 - none can be built: nothing runs
            log.warning("extend.sandbox_unavailable", error=f"{type(exc).__name__}: {exc}")
            return None
        # The weaker mode a user may accept for their own commands is not enough for these.
        if sandbox is None or not strong_sandbox(sandbox):
            log.warning("extend.sandbox_too_weak")
            return None
        return sandbox

    async def _run_confined(
        self, sandbox: Any, config: ExtendConfig, folder: Path
    ) -> tuple[str, bool]:
        limits = Limits(
            timeout_s=config.test_timeout_s,
            memory_bytes=_TEST_MEMORY_BYTES,
            max_processes=_TEST_PROCESSES,
        )
        try:
            process: SandboxProcess = await sandbox.start(
                list(config.test_command),
                cwd=str(folder),
                limits=limits,
                workload="extend:tests",
            )
        except (SandboxUnavailable, OSError, ValueError) as exc:
            return (f"{_NOT_RUN}: the sandbox refused ({exc})", False)
        out: deque[bytes] = deque(maxlen=_TAIL_LINES)

        async def read_to_end() -> int | None:
            while True:
                try:
                    line = await process.readline()
                except MessageTooLarge:
                    continue
                if not line:
                    return await process.wait()
                out.append(line[-_LINE_BYTES:])

        try:
            code = await asyncio.wait_for(read_to_end(), timeout=config.test_timeout_s)
        except TimeoutError:
            return (f"the tests took longer than {config.test_timeout_s:.0f}s", False)
        finally:
            # Over time or cancelled: the whole test run goes.
            process.kill()
            await process.stop(grace_s=0.0)
        printed = (b"".join(out).decode("utf-8", errors="replace"), process.stderr_tail())
        text = _ANSI.sub("", "\n".join(part.strip() for part in printed if part.strip()))
        # The tail is where a test runner says what failed; the head is machine configuration.
        return ("\n".join(text.splitlines()[-_TAIL_LINES:]), code == 0)
