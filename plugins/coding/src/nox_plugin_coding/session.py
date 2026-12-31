"""Story-coding session runner: a resumable, tool-enabled Claude Code CLI subprocess per session.

Deliberately separate from `nox.ai.providers.claude_code.ClaudeCodeProvider.build_args`, which is
fixed to the one-shot REASON/CODE/BACKGROUND path (`--tools "" --max-turns 1
--no-session-persistence`, Decision) - calls the agentic, resumable case "a separate
wrapper". This module reuses only `ClaudeStreamParser` (text/result/status parsing) from
`claude_code.py`; it does not call or depend on `build_args`.

Verified against Claude Code CLI 2.1.270 (`11 - Spikes/ Claude Code Session Wrapper.md`):
- `--tools <list>` (never `--allowedTools`, which does not narrow the usable tool set at all) is
what keeps the session out of `Bash`/`PowerShell`/`WebFetch`/`Task`/... - no raw shell, no egress
beyond the CLI's own login.
- `--permission-mode acceptEdits` edits files without an interactive prompt while still being more
restrictive than `bypassPermissions` - the most restrictive mode that still edits.
- `--resume <session_id>` continues the same session id and does not replay already-executed tool
calls.
- A turn-limit stop is `result.subtype == "error_max_turns"`,
`result.terminal_reason == "max_turns"` - distinct from a genuine failure; the repair loop below
does not treat it as "fixable".
- `ClaudeStreamParser` never surfaces `tool_use` content blocks (it only tracks text), so
`extract_tool_use` below does a small, separate pass over the same raw NDJSON line for progress
reporting (tool name, file touched).
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from nox.ai.billing import BILLED, CostKind, billed_by, login_refusal, without_paid_env
from nox.ai.providers.claude_code import ClaudeStreamParser, StreamItem
from nox.ai.providers.claude_session import kill_tree
from nox.core.jobobject import JobObject
from nox.core.logging import get_logger
from nox.util.aio import maybe_await
from nox.util.proc import creation_flags, kill_with_children

log = get_logger(__name__)

#: Built-in Claude Code tools the session wrapper ever allows - no shell, no web egress, no
#: cross-session messaging. Nox's own tool layer mediates everything else (spec).
DEFAULT_ALLOWED_TOOLS: tuple[str, ...] = ("Read", "Edit", "Write", "Glob", "Grep")
DEFAULT_PERMISSION_MODE = "acceptEdits"
#: The only settings a session gets, passed on the command line; no settings file is loaded.
SESSION_SETTINGS: Mapping[str, Any] = {"autoMemoryEnabled": False}
DEFAULT_MAX_TURNS = 30
MAX_REPAIR_ATTEMPTS = 3
#: The manifest's `session_timeout_s` when a configuration leaves it out.
SESSION_TIMEOUT_S = 1800.0
STDOUT_LINE_LIMIT = 4 * 1024 * 1024
STDERR_CAPTURE_BYTES = 16 * 1024

# Substrings of a failure reason that must never be treated as "fixable" by the repair loop.
#: How long nothing new starts after a billed run when the CLI did not say when the plan resets.
BLOCKED_RETRY_S = 900.0
_UNREPAIRABLE_MARKERS = ("logged in", "login", "authentication", "max turns", "max_turns")


class SessionStage(StrEnum):
    PLAN = "plan"
    IMPLEMENT = "implement"
    TEST = "test"
    REPAIRING = "repairing"
    REVIEW = "review"
    MERGE = "merge"


class SessionOutcome(StrEnum):
    RUNNING = "running"
    ENDED = "ended"
    FAILED = "failed"
    CANCELLED = "cancelled"


class SessionError(RuntimeError):
    def __init__(self, session_id: str, message: str) -> None:
        super().__init__(f"{session_id}: {message}")
        self.session_id = session_id
        self.message = message


class SessionNotFoundError(SessionError):
    def __init__(self, session_id: str) -> None:
        super().__init__(session_id, "unknown session")


class SessionUnavailableError(RuntimeError):
    """The `claude` command could not be resolved/spawned at all."""


@dataclass(slots=True)
class ToolUseEvent:
    """One `tool_use` content block pulled out of a raw NDJSON line."""

    tool_name: str
    tool_input: dict[str, Any] = field(default_factory=dict)

    @property
    def file_touched(self) -> str:
        for key in ("file_path", "path", "notebook_path"):
            value = self.tool_input.get(key)
            if isinstance(value, str) and value:
                return value
        return ""


@dataclass(slots=True)
class SessionRecord:
    """Nox-side bookkeeping for one story-coding session. Not persisted to SQLite (per the spec's
    "coding_sessions full transcripts are not stored" note); lives in memory plus whatever the vault
    session note records at close-out."""

    session_id: str
    workspace: str
    cli_session_id: str = ""
    stage: SessionStage = SessionStage.PLAN
    outcome: SessionOutcome = SessionOutcome.RUNNING
    repair_attempts: int = 0
    files_touched: list[str] = field(default_factory=list)
    last_error: str = ""
    last_result_text: str = ""
    #: Tail of the run's stderr, kept so a failed session can say what the CLI complained about.
    stderr_tail: str = ""
    #: What went to the cloud and came back, over all attempts. Sizes only.
    model: str = ""
    chars_in: int = 0
    chars_out: int = 0
    input_units: int = 0
    output_units: int = 0
    #: What the runs were billed as; anything but the subscription ended the session.
    cost: str = CostKind.SUBSCRIPTION.value
    limit_resets_at: float = 0.0
    #: Stopped for its cost or because the cloud is not allowed: a repair would change nothing.
    no_repair: bool = False
    process: asyncio.subprocess.Process | None = None
    #: Holds the CLI and everything it starts (Windows); closing it ends all of them.
    job: JobObject | None = None

    def record_tool_use(self, event: ToolUseEvent) -> None:
        touched = event.file_touched
        if touched and touched not in self.files_touched:
            self.files_touched.append(touched)


ProgressHandler = Callable[
    [SessionRecord, SessionStage, ToolUseEvent | None], Awaitable[None] | None
]


def build_session_args(
    *,
    permission_mode: str,
    allowed_tools: Sequence[str],
    add_dir: str,
    max_turns: int,
    resume: str | None,
    model: str | None,
    system_prompt: str = "",
) -> list[str]:
    """Argument set for the agentic session wrapper - independent of
    `ClaudeCodeProvider.build_args`."""
    args = [
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
        "--permission-mode",
        permission_mode,
        "--add-dir",
        add_dir,
        "--tools",
        ",".join(allowed_tools),
        "--max-turns",
        str(max_turns),
        "--strict-mcp-config",
        # Fixed settings and nothing else. A session runs unattended, so it must not depend on
        # settings, hooks, plugins or memory of the person or of the workspace.
        "--setting-sources",
        "",
        "--settings",
        json.dumps(dict(SESSION_SETTINGS), separators=(",", ":")),
        "--disable-slash-commands",
    ]
    if model:
        args += ["--model", model]
    if system_prompt:
        args += ["--system-prompt", system_prompt]
    if resume:
        args += ["--resume", resume]
    return args


def extract_tool_use(raw_line: str) -> ToolUseEvent | None:
    """Pull a `tool_use` content block (name + input) out of one raw NDJSON line: the complete
    `assistant` message always carries the final `input` dict; the partial
    `stream_event.content_block_start` only carries the tool name with an empty `input`, so it is
    used only as a fallback when no name has been seen yet for that block."""
    line = raw_line.strip()
    if not line:
        return None
    try:
        data = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    kind = data.get("type")
    if kind == "assistant":
        message = data.get("message") or {}
        for block in message.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                return ToolUseEvent(
                    tool_name=str(block.get("name", "")), tool_input=dict(block.get("input") or {})
                )
        return None
    if kind == "stream_event":
        event = data.get("event") or {}
        if event.get("type") == "content_block_start":
            block = event.get("content_block") or {}
            if isinstance(block, dict) and block.get("type") == "tool_use":
                return ToolUseEvent(
                    tool_name=str(block.get("name", "")), tool_input=dict(block.get("input") or {})
                )
    return None


def _is_repairable(reason: str) -> bool:
    lowered = reason.lower()
    return not any(marker in lowered for marker in _UNREPAIRABLE_MARKERS)


class SessionRunner:
    """Owns every active Claude Code CLI subprocess for the `coding` plugin. One `SessionRunner`
    per plugin instance; sessions live only in memory (process + `SessionRecord`)."""

    def __init__(
        self,
        *,
        command: str = "claude",
        command_override: Sequence[str] | None = None,
        env: Mapping[str, str] | None = None,
        default_model: str | None = "sonnet",
        permission_mode: str = DEFAULT_PERMISSION_MODE,
        allowed_tools: Sequence[str] = DEFAULT_ALLOWED_TOOLS,
        max_repair_attempts: int = MAX_REPAIR_ATTEMPTS,
        default_max_turns: int = DEFAULT_MAX_TURNS,
        session_timeout_s: float | None = None,
        gate: Callable[[], str] = lambda: "",
    ) -> None:
        #: Why the cloud may not be used now (privacy), "" when it may. Asked before every run.
        self._gate = gate
        #: No run starts before this moment: the plan is used up.
        self._blocked_until: datetime | None = None
        self._command = command
        self._command_override = list(command_override) if command_override else None
        self._env = dict(env) if env is not None else None
        self.default_model = default_model
        self.permission_mode = permission_mode
        self.allowed_tools = tuple(allowed_tools)
        self.max_repair_attempts = max_repair_attempts
        self.default_max_turns = default_max_turns
        #: The whole session, repair attempts included. None means no limit (tests only).
        self.session_timeout_s = session_timeout_s
        self.sessions: dict[str, SessionRecord] = {}

    def executable(self) -> list[str]:
        if self._command_override:
            return list(self._command_override)
        found = shutil.which(self._command)
        if found is None:
            raise SessionUnavailableError(f"command not found: {self._command}")
        return [found]

    def get(self, session_id: str) -> SessionRecord | None:
        return self.sessions.get(session_id)

    # -- lifecycle ------------------------------------------------------------------------------

    async def start(
        self,
        *,
        workspace: str,
        prompt: str,
        system_prompt: str = "",
        max_turns: int | None = None,
        on_started: Callable[[SessionRecord], Awaitable[None] | None] | None = None,
        on_progress: ProgressHandler | None = None,
    ) -> SessionRecord:
        session_id = uuid.uuid4().hex
        record = SessionRecord(session_id=session_id, workspace=workspace)
        await self._require_allowed()
        self.sessions[session_id] = record
        if on_started is not None:
            await maybe_await(on_started(record))
        await self._run(
            record,
            prompt=prompt,
            system_prompt=system_prompt,
            max_turns=max_turns or self.default_max_turns,
            resume=None,
            on_progress=on_progress,
        )
        return record

    async def run_with_repair(
        self,
        *,
        workspace: str,
        prompt: str,
        system_prompt: str = "",
        max_turns: int | None = None,
        on_started: Callable[[SessionRecord], Awaitable[None] | None] | None = None,
        on_progress: ProgressHandler | None = None,
        on_cancelled: Callable[[SessionRecord], Awaitable[None] | None] | None = None,
    ) -> SessionRecord:
        """Start a session; on a fixable-looking CLI failure, resume with a repair prompt up to
        `max_repair_attempts` times, then stop and report (no infinite retry,
        no silent stall). The whole of it runs against `session_timeout_s`: past it the CLI is
        stopped and the session is a failure that says so, never one left running unattended.
        Cancelling the caller ends the session too, and `on_cancelled` hears of it."""
        started: list[SessionRecord] = []

        async def remember(record: SessionRecord) -> None:
            started.append(record)
            if on_started is not None:
                await maybe_await(on_started(record))

        try:
            async with asyncio.timeout(self.session_timeout_s):
                return await self._run_with_repair(
                    workspace=workspace,
                    prompt=prompt,
                    system_prompt=system_prompt,
                    max_turns=max_turns,
                    on_started=remember,
                    on_progress=on_progress,
                )
        except TimeoutError:
            if not started:
                raise
            record = started[0]
            reason = f"the session took longer than {self.session_timeout_s:g} s and was stopped"
            await self.cancel(record.session_id, reason=reason)
            record.outcome = SessionOutcome.FAILED
            log.warning("session.timeout", session=record.session_id)
            return record
        except asyncio.CancelledError:
            if started and started[0].outcome is SessionOutcome.RUNNING:
                record = started[0]
                await self.cancel(record.session_id, reason="the call was cancelled")
                record.process = None
                if on_cancelled is not None:
                    await maybe_await(on_cancelled(record))
            raise

    async def _run_with_repair(
        self,
        *,
        workspace: str,
        prompt: str,
        system_prompt: str,
        max_turns: int | None,
        on_started: Callable[[SessionRecord], Awaitable[None] | None],
        on_progress: ProgressHandler | None,
    ) -> SessionRecord:
        record = await self.start(
            workspace=workspace,
            prompt=prompt,
            system_prompt=system_prompt,
            max_turns=max_turns,
            on_started=on_started,
            on_progress=on_progress,
        )
        while (
            record.outcome is SessionOutcome.FAILED
            and not record.no_repair
            and _is_repairable(record.last_error)
            and record.repair_attempts < self.max_repair_attempts
        ):
            record.repair_attempts += 1
            # A repair is a running attempt: stop and the kill switch have to reach it.
            record.outcome = SessionOutcome.RUNNING
            record.stage = SessionStage.REPAIRING
            if on_progress is not None:
                await maybe_await(on_progress(record, SessionStage.REPAIRING, None))
            repair_prompt = (
                f"The previous attempt failed: {record.last_error}\n"
                "Diagnose the cause and fix it. Make the smallest change that resolves it."
            )
            await self._run(
                record,
                prompt=repair_prompt,
                system_prompt="",
                max_turns=max_turns or self.default_max_turns,
                resume=record.cli_session_id or None,
                on_progress=on_progress,
            )
        return record

    async def resume(
        self,
        session_id: str,
        *,
        prompt: str,
        max_turns: int | None = None,
        on_progress: ProgressHandler | None = None,
    ) -> SessionRecord:
        record = self.sessions.get(session_id)
        if record is None:
            raise SessionNotFoundError(session_id)
        await self._run(
            record,
            prompt=prompt,
            system_prompt="",
            max_turns=max_turns or self.default_max_turns,
            resume=record.cli_session_id or None,
            on_progress=on_progress,
        )
        return record

    async def cancel(self, session_id: str, *, reason: str = "cancelled") -> SessionRecord | None:
        record = self.sessions.get(session_id)
        if record is None:
            return None
        # Decide the outcome *before* killing the process: `_run`'s own loop may notice the same
        # EOF concurrently and call `_finish`, which must not overwrite a cancellation with a
        # generic "no result line" failure - `_finish` only ever sets an outcome while it is still
        # RUNNING, so setting CANCELLED first always wins the race.
        if record.outcome is SessionOutcome.RUNNING:
            record.outcome = SessionOutcome.CANCELLED
            record.last_error = reason
        if record.process is not None:
            await _kill(record.process, record.job)
        return record

    async def terminate_all(self, *, reason: str = "kill_switch") -> list[SessionRecord]:
        """`security.kill_switch`: kill every active subprocess, never leave one running
        unattended."""
        terminated: list[SessionRecord] = []
        for record in self.sessions.values():
            if record.outcome is SessionOutcome.RUNNING:
                record.outcome = SessionOutcome.CANCELLED
                record.last_error = reason
                if record.process is not None:
                    await _kill(record.process, record.job)
                terminated.append(record)
        return terminated

    # -- subprocess -------------------------------------------------------------------------------

    async def _run(
        self,
        record: SessionRecord,
        *,
        prompt: str,
        system_prompt: str,
        max_turns: int,
        resume: str | None,
        on_progress: ProgressHandler | None,
    ) -> None:
        args = [
            *self.executable(),
            *build_session_args(
                permission_mode=self.permission_mode,
                allowed_tools=self.allowed_tools,
                add_dir=record.workspace,
                max_turns=max_turns,
                resume=resume,
                model=self.default_model,
                system_prompt=system_prompt,
            ),
        ]
        try:
            # Every run, also a repair or a resume: login, plan and privacy change while a
            # session lives.
            await self._require_allowed()
        except SessionUnavailableError as exc:
            self._refuse(record, str(exc))
            return
        if record.outcome is SessionOutcome.CANCELLED:
            # Cancelled (stop / kill switch) before the CLI was even started: start nothing.
            self._finish(record, None)
            return
        record.stage = SessionStage.IMPLEMENT
        proc = await self._spawn(args, cwd=record.workspace)
        record.process = proc
        record.job = JobObject()
        record.job.assign(proc.pid)
        if record.outcome is SessionOutcome.CANCELLED:
            # `cancel()` ran while the process was being spawned: it saw no process to kill, so
            # the kill is ours. Without this the CLI was left running after a "cancelled" stop.
            await _kill(proc, record.job)
            self._finish(record, None)
            return
        if proc.stdin is None or proc.stdout is None or proc.stderr is None:
            # `_spawn` asks for all three pipes; without them there is no session to run, and an
            # `assert` here would vanish under `python -O` and fail on the next line instead.
            await _kill(proc, record.job)
            raise SessionError(
                record.session_id, "the Claude CLI process has no stdin/stdout/stderr pipe"
            )
        if reason := self._gate():
            # Privacy switched while the process was starting: nothing has been handed over.
            await _kill(proc, record.job)
            self._refuse(record, reason)
            return
        stderr_tail = bytearray()
        stderr_task = asyncio.ensure_future(_drain_stderr(proc.stderr, stderr_tail))
        parser = ClaudeStreamParser()
        result: StreamItem | None = None
        try:
            record.chars_in += len(prompt) + len(system_prompt)
            proc.stdin.write(prompt.encode("utf-8"))
            await proc.stdin.drain()
            proc.stdin.close()
            while True:
                raw = await proc.stdout.readline()
                if not raw:
                    break
                text = raw.decode("utf-8", errors="replace")
                tool_event = extract_tool_use(text)
                if tool_event is not None and tool_event.tool_name:
                    record.record_tool_use(tool_event)
                    if on_progress is not None:
                        await maybe_await(on_progress(record, record.stage, tool_event))
                item = parser.feed(text)
                if item is None:
                    continue
                if item.session_id:
                    record.cli_session_id = item.session_id
                record.model = parser.model or record.model
                if cost := billed_by(item, allow_paid=False):
                    await _kill(proc, record.job)
                    self._stop_billed(record, cost, item.limit_resets_at)
                    break
                if item.kind == "result":
                    result = item
                    record.chars_out += len(item.text)
                    record.input_units += item.tokens_in or 0
                    record.output_units += item.tokens_out or 0
                    break
            await asyncio.wait_for(proc.wait(), timeout=10.0)
        except TimeoutError:
            log.warning("session.exit_timeout", session=record.session_id, pid=proc.pid)
        finally:
            await _kill(proc, record.job)
            record.stderr_tail = await _collect_stderr(
                stderr_task, stderr_tail, session_id=record.session_id
            )
        self._finish(record, result)

    def _finish(self, record: SessionRecord, result: StreamItem | None) -> None:
        record.process = None
        if record.outcome is not SessionOutcome.RUNNING:
            # Already decided externally (cancel()/terminate_all() beat us to it) - never
            # overwrite a cancellation with a generic "no result line" failure.
            return
        if result is None:
            record.outcome = SessionOutcome.FAILED
            record.last_error = "no result line (process ended without one)"
            return
        record.last_result_text = result.text
        if result.is_error:
            reason = result.error or result.terminal_reason or "unknown error"
            if result.terminal_reason == "max_turns":
                reason = f"max turns reached before finishing: {reason}"
            record.last_error = reason
            record.outcome = SessionOutcome.FAILED
        else:
            record.outcome = SessionOutcome.ENDED
            record.last_error = ""
            record.stage = SessionStage.REVIEW

    def block_until(self, until: datetime) -> None:
        """Start nothing new before `until`: the plan is used up."""
        if self._blocked_until is None or until > self._blocked_until:
            self._blocked_until = until

    def _refuse(self, record: SessionRecord, reason: str) -> None:
        """A run that may not happen: the session is a failure that says why."""
        record.process = None
        if record.outcome is not SessionOutcome.CANCELLED:
            record.outcome = SessionOutcome.FAILED
            record.last_error = reason
            record.no_repair = True

    def _stop_billed(self, record: SessionRecord, cost: CostKind, resets_at: float | None) -> None:
        record.cost = cost.value
        record.limit_resets_at = resets_at or 0.0
        self._refuse(record, BILLED[cost])
        now = datetime.now(UTC)
        until = datetime.fromtimestamp(resets_at, UTC) if resets_at else now
        self.block_until(until if until > now else now + timedelta(seconds=BLOCKED_RETRY_S))

    async def _require_allowed(self) -> None:
        if reason := self._gate():
            raise SessionUnavailableError(reason)
        if self._blocked_until is not None and datetime.now(UTC) < self._blocked_until:
            raise SessionUnavailableError(
                f"Claude plan limit: no new session before {self._blocked_until:%H:%M} UTC"
            )
        await self._require_subscription()

    async def _require_subscription(self) -> None:
        """A session runs long and unattended: never on a login that is billed per request."""
        _, refusal = await login_refusal(
            self.executable(), env=self._environment(), allow_paid=False
        )
        if refusal:
            raise SessionUnavailableError(refusal)
        if reason := self._gate():  # the check took time
            raise SessionUnavailableError(reason)

    def _environment(self) -> dict[str, str]:
        return without_paid_env(self._env if self._env is not None else os.environ)

    async def _spawn(self, args: list[str], *, cwd: str) -> asyncio.subprocess.Process:
        # The setting alone does not keep a project's auto-memory out of the prompt.
        env = self._environment()
        env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
        try:
            return await asyncio.create_subprocess_exec(
                *args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=cwd,
                env=env,
                limit=STDOUT_LINE_LIMIT,
                creationflags=creation_flags(),
            )
        except FileNotFoundError as exc:
            raise SessionUnavailableError(f"cannot start {args[0]}: {exc}") from exc
        except OSError as exc:
            raise SessionError("", f"cannot start {args[0]}: {exc}") from exc


async def _drain_stderr(stream: asyncio.StreamReader, tail: bytearray) -> None:
    """Empty the pipe for as long as the CLI writes - a full one blocks it - and keep the end."""
    while chunk := await stream.read(4096):
        tail += chunk
        del tail[:-STDERR_CAPTURE_BYTES]


async def _collect_stderr(task: asyncio.Future[None], tail: bytearray, *, session_id: str) -> str:
    """The captured stderr of the run - the only diagnostic a failed coding session leaves."""
    try:
        # A grandchild can hold the pipe open after the CLI is gone, so the wait is bounded.
        await asyncio.wait_for(task, timeout=2.0)
    except TimeoutError:
        pass
    except Exception as exc:  # noqa: BLE001 - diagnostics must not replace the real failure
        log.warning("session.stderr_unavailable", session=session_id, error=type(exc).__name__)
    text = bytes(tail).decode("utf-8", "replace").strip()
    if text:
        log.info("session.stderr", session=session_id, tail=text[-500:])
    return text


async def _kill(proc: asyncio.subprocess.Process, job: JobObject | None) -> None:
    """End the CLI and everything it started, and say so when it refuses to die."""
    if proc.returncode is None:
        kill_tree(proc.pid)  # while the parent lives, its children can still be found
    if job is not None:
        job.close()  # also what has outlived its parent
    if proc.returncode is not None:
        return
    kill_with_children(proc)
    try:
        await asyncio.wait_for(proc.wait(), timeout=5.0)
    except TimeoutError:
        log.error("session.kill_timeout", pid=proc.pid)
