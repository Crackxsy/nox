"""Running one proposal: a copy, a session in it, a new branch from what it wrote, tests, diff.

The coding session never works in the user's checkout. It gets a throwaway folder below it with the
committed files and an empty `.git` of its own; afterwards the contents of its files go onto a new
branch (`repo.take_over` says what is taken). The user's checkout is not switched and none of its
files are written, so nothing the session does there can carry over to the user's next git command.

It starts only at the top folder of a checkout with a branch checked out and nothing uncommitted,
one at a time.

The tests are code a model wrote a moment ago. They run in a strong sandbox on a throwaway copy of
the new branch's files - no `.git`, nothing ignored, no network, none of the core's variables - or
not at all.

The change itself is written by the `coding` plugin, which already is the right tool for it - a
Claude Code session with Read, Edit, Write, Glob and Grep and deliberately no shell, scoped to a
workspace under its own `filesystem_roots`. This module does not write code. It prepares a place for
one to be written, asks, and reports what came back.

The folder is read and removed once the coding session has ended: a cancelled call ends it a
moment later, and what it wrote until then belongs on the proposal's branch.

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

#: How long a proposal waits for its session to end and be cleared away. One that takes longer is
#: finished later, and no new proposal starts until then.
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


def _not_taken(left_out: tuple[str, ...]) -> str:
    if not left_out:
        return ""
    more = f" and {len(left_out) - 5} more" if len(left_out) > 5 else ""
    return f"; not taken over: {', '.join(left_out[:5])}{more}"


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
        #: Whether the running proposal's work has been taken over, and the branch it is on.
        self._taken = False
        self._kept = ""
        #: Where the running proposal's work went when it could not be taken over, and whether
        #: even copying it failed.
        self._aside: Path | None = None
        self._lost = False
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
            if await repo.current_branch(workspace) == "HEAD":
                return f"{workspace} has no branch checked out, so there is nothing to build on"
            if await repo.is_dirty(workspace):
                return (
                    f"{workspace} has uncommitted changes; commit or stash them first, so that "
                    "a proposal starts from what you see"
                )
            unsupported = await repo.unsupported(workspace)
            if unsupported:
                return f"{workspace} {unsupported}"
        except repo.GitError as exc:
            return str(exc)
        if not self._known(CODING_TOOL):
            return (
                "the coding plugin is not running, and it is what writes the change. It only runs "
                "under the coding profile - switch to it and ask again"
            )
        return ""

    async def settle(self) -> None:
        """Until the session of the last proposal has ended and been cleared away."""
        if self._restoring is not None:
            await asyncio.shield(self._restoring)

    # ---- the one thing it does -----------------------------------------------------------------

    async def propose(self, intent: str) -> Proposal:
        """Ask for a change, and come back with a branch or with the reason there is none."""
        config = self._settings()
        proposal_id = uuid4().hex[:12]
        if self._busy:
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
        start = await repo.head(workspace)
        branch = repo.branch_name(config.branch_prefix, proposal_id)
        self._taken, self._kept, self._aside, self._lost = False, "", None, False
        folder: Path | None = None
        try:
            folder = await repo.open_session_folder(workspace, start, proposal_id)
            proposal = await self._work(
                proposal_id, intent, config, workspace, folder, start, branch
            )
        except (repo.GitError, OSError) as exc:
            proposal = Proposal(
                id=proposal_id,
                intent=intent,
                state=ProposalState.FAILED,
                branch=self._kept,
                note=str(exc),
            )
        finally:
            # Every path out, including the ones that raised: what a session wrote before it was
            # cut off is kept on the branch, and its folder goes.
            if folder is not None:
                message = None if self._taken else _commit_message(intent, unfinished=True)
                await self._clear_away(workspace, folder, start, branch, message)
        if self._aside is not None:
            note = f"{proposal.note}; what the session wrote is kept in {self._aside}"
            proposal = proposal.model_copy(update={"note": note})
        elif self._lost:
            # Not the error either: it may name the session's folder, which nobody should open.
            note = "what the session wrote could not be taken over and could not be recovered"
            proposal = proposal.model_copy(update={"note": note})
        return self._record(proposal.model_copy(update={"base": base}))

    async def _clear_away(
        self, workspace: Path, folder: Path, start: str, branch: str, message: str | None
    ) -> None:
        # A task of its own: a second cancellation ends the waiting, never the clearing away.
        self._restoring = asyncio.create_task(
            self._finish_session(workspace, folder, start, branch, message)
        )
        done, _ = await asyncio.wait({self._restoring}, timeout=RESTORE_WAIT_S)
        for task in done:
            task.result()
        if not done:
            log.warning("extend.session_still_ending", branch=branch)

    async def _finish_session(
        self, workspace: Path, folder: Path, start: str, branch: str, message: str | None
    ) -> None:
        if self._session_ended is not None:
            await asyncio.sleep(0)  # a cancelled call passes its cancellation on first
            await self._session_ended()
        try:
            if message is not None:
                taken = await repo.take_over(workspace, folder, start, branch, message)
                if taken.commit:
                    log.warning("extend.leftovers_kept_on_branch", branch=branch)
        except (repo.GitError, OSError) as exc:
            # The folder is then the only copy of the work.
            log.error("extend.leftovers_not_kept", error=str(exc))
            await self._set_aside(folder)
            return
        await asyncio.to_thread(repo.remove_session_folder, folder)

    async def _set_aside(self, folder: Path) -> None:
        try:
            self._aside = await asyncio.to_thread(repo.keep_session_files, folder)
        except (repo.GitError, OSError) as exc:
            self._lost = True  # the folder stays, and nobody is sent to it
            log.error("extend.files_not_recovered", error=str(exc))

    async def _work(
        self,
        proposal_id: str,
        intent: str,
        config: ExtendConfig,
        workspace: Path,
        folder: Path,
        start: str,
        branch: str,
    ) -> Proposal:
        outcome = await self._call(CODING_TOOL, {"target": str(folder), "prompt": intent})
        failure = _session_failure(outcome)
        message = _commit_message(intent, unfinished=bool(failure))
        taken = await repo.take_over(workspace, folder, start, branch, message)
        self._taken = True
        self._kept = branch if taken.commit else ""
        left_out = _not_taken(taken.left_out)

        def answer(state: ProposalState, note: str, **more: Any) -> Proposal:
            return Proposal(
                id=proposal_id,
                intent=intent,
                state=state,
                branch=self._kept,
                note=note + left_out,
                **more,
            )

        if failure:
            kept = (
                f"what it wrote is kept on {branch}, unfinished"
                if taken.commit
                else "it wrote nothing that could be kept"
            )
            return answer(ProposalState.FAILED, f"{failure}; {kept}")
        if not taken.commit:
            said = str((outcome.data or {}).get("summary") or "").strip()
            note = "the session ran and changed nothing"
            return answer(ProposalState.EMPTY, f"{note}; it said: {said}" if said else note)

        diff = await repo.diff_stat(workspace, start, taken.commit)
        tests, passed = await self._tests(config, workspace, taken.commit)
        return answer(
            ProposalState.READY if passed else ProposalState.TESTS_FAILED,
            f"on branch {branch}; nothing was merged",
            files=diff.files,
            summary=diff.summary,
            tests=tests,
        )

    async def _tests(
        self, config: ExtendConfig, workspace: Path, commit: str = "HEAD"
    ) -> tuple[str, bool]:
        """What the suite said, and whether it passed. No command configured is not a pass."""
        if not config.test_command:
            return ("no test command is configured (extend.test_command), so nothing was run", True)
        sandbox = await asyncio.to_thread(self._strong_sandbox)
        if sandbox is None:
            return (_NO_SANDBOX, False)
        scratch = Path(tempfile.mkdtemp(prefix=SCRATCH_PREFIX))
        try:
            await repo.export(workspace, scratch, commit)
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
