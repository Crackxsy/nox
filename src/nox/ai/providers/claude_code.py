"""ClaudeCodeProvider: Claude Code CLI as text provider via ``claude -p``.

Verified against Claude Code 2.1.266 on this machine:
``claude -p --output-format stream-json --verbose --include-partial-messages`` reads the prompt
from stdin and writes NDJSON lines: ``system/init``, ``stream_event`` (Anthropic message stream
events, ``content_block_delta`` carries text), ``assistant`` (complete message),
``rate_limit_event`` and a final ``result`` line with ``usage``, ``total_cost_usd``,
``duration_ms`` and ``is_error``. ``--safe-mode`` disables the user's hooks/plugins/MCP for Nox
requests but keeps the CLI login; ``--bare`` is NOT used because it ignores OAuth logins. Tools are
disabled (``--tools ""``); agentic coding sessions are a separate wrapper, not this provider. No
secrets are passed: the CLI authenticates itself. The child process is killed when the request is
cancelled (kill switch).

Health is derived from what the provider already knows, not from asking the model: the CLI is
resolved and `--version` and `auth status` (both local, no model call) run once and again only
after a request failed; real answers and failures update the state in between. A 1-token
round-trip is still available as `health_roundtrip`, off by default because it costs quota and a
process start every time the health result expires. A used-up plan limit (`rate_limit_event` plus
the error that ends the request) keeps the provider `unavailable` until the window resets.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import sys
import time
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

from nox.ai._log import get_logger
from nox.ai.base import AiChunk, AiRequest, AiResponse, AiRole, Message, ProviderInfo
from nox.ai.billing import (
    PAID_BLOCKED,
    UNVERIFIED,
    CostKind,
    billed_by,
    cost_kind,
    without_paid_env,
)
from nox.ai.cloudlog import CloudRecorder, recorded
from nox.ai.config import ClaudeCodeConfig
from nox.ai.errors import (
    CloudWithheldError,
    ProviderError,
    ProviderLimitedError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from nox.ai.limits import ProviderLimit, describe_limit, limit_for, looks_like_limit
from nox.ai.providers.claude_persistent import (
    LIMIT_CUTOFF_NOTICE,
    PersistentClaude,
    overage_limit,
)
from nox.ai.providers.claude_stream import ClaudeStreamParser, StreamItem, merge_refusals
from nox.core.events import HealthStatus
from nox.util.proc import kill_with_children

PROVIDER_ID = "claude_code"
STDOUT_LINE_LIMIT = 4 * 1024 * 1024
STDERR_CAPTURE_BYTES = 16 * 1024
#: How long the local `--version` and `auth status` checks may take.
LOCAL_CHECK_TIMEOUT_S = 15.0
#: How long a checked login is trusted before it is looked at again (it may have been changed).
LOGIN_TRUSTED_S = 600.0

log = get_logger(__name__)


def render_prompt(request: AiRequest) -> tuple[str, str]:
    """Split messages into (system_prompt, user_prompt). Multi-turn history is rendered as a
    transcript because ``claude -p`` takes exactly one prompt.

    The per-turn context joins the system prompt. History marked `private` (said while cloud models
    were not allowed) is left out: this is a cloud provider.
    """
    system = request.system_text()
    turns = [m for m in request.messages if m.role in ("user", "assistant") and not m.private]
    if not turns:
        return system, ""
    if len(turns) == 1:
        return system, turns[0].content
    history = turns[:-1]
    lines = ["Previous conversation:"]
    for m in history:
        speaker = "User" if m.role == "user" else "Nox"
        lines.append(f"{speaker}: {m.content}")
    lines.append("")
    lines.append(f"Current message from the user:\n{turns[-1].content}")
    return system, "\n".join(lines)


class ClaudeCodeProvider:
    """Runs the Claude Code CLI as a subprocess per request. Cloud provider (``local=False``)."""

    def __init__(
        self,
        config: ClaudeCodeConfig,
        *,
        env: Mapping[str, str] | None = None,
        command_override: Sequence[str] | None = None,
        roles: list[AiRole] | None = None,
        workdir: Path | None = None,
        now: Callable[[], datetime] | None = None,
        recorder: CloudRecorder | None = None,
    ) -> None:
        self._cfg = config
        self._now = now or (lambda: datetime.now(UTC))
        self._env = dict(env) if env is not None else None
        self._command_override = list(command_override) if command_override else None
        self._resolved: str | None = None
        self._info = ProviderInfo(
            id=PROVIDER_ID,
            display_name="Claude Code CLI",
            display_name_de="Claude Code CLI",  # a product name: the same in both languages
            local=False,
            roles=roles or [AiRole.CHAT, AiRole.REASON, AiRole.CODE, AiRole.BACKGROUND],
            status=HealthStatus.UNAVAILABLE,
            reason="not probed yet",
        )
        self._last: dict[str, AiResponse] = {}
        self.last_cost_usd: dict[str, float] = {}
        self.version: str = ""
        #: The plan limit that is used up right now, until it resets.
        self._limit: ProviderLimit | None = None
        #: Whether the local installation and login checks passed and no request failed since.
        self._checked = False
        self._checked_at = self._now()
        #: One login check at a time; a second request waits for the first one's.
        self._checking = asyncio.Lock()
        self._cloud_gate: Callable[[AiRequest], str] = lambda _request: ""
        self._limit_listener: Callable[[ProviderLimit], None] | None = None
        #: What a request on this login costs, as last checked.
        self._cost = CostKind.UNKNOWN
        #: What `claude auth status` said: signed in, signed out, or `None` for "could not tell".
        self._signed_in: bool | None = None
        #: Whether a request was answered since the last failure.
        self._answered = False
        #: Why the last request failed (not a limit), until the next one is answered.
        self._failure = ""
        self.conversation = PersistentClaude(
            config,
            executable=self.executable,
            creationflags=_creationflags(),
            workdir=workdir,
            env=self._env,
            on_limit=self._note_limit,
            now=self._now,
            recorder=recorder,
            cost=lambda: self._cost,
            on_paid_key=self._note_paid_key,
        )

    @property
    def recorder(self) -> CloudRecorder | None:
        return self.conversation.recorder

    @recorder.setter
    def recorder(self, recorder: CloudRecorder | None) -> None:
        """Who is told of every call that leaves this machine (`nox.ai.cloudlog`)."""
        self.conversation.recorder = recorder

    @property
    def cost_kind(self) -> CostKind:
        return self._cost

    def environment(self) -> dict[str, str]:
        """The CLI's environment: without the variables that cost money, unless allowed."""
        base = self._env if self._env is not None else os.environ
        return dict(base) if self._cfg.allow_paid_usage else without_paid_env(base)

    @property
    def allow_paid_usage(self) -> bool:
        return self._cfg.allow_paid_usage

    def spend_refusal(self) -> str:
        """`nox.ai.billing.SpendGuard`: no way to Claude starts while the plan limit holds."""
        limit = self.active_limit()
        return "" if limit is None else describe_limit(limit)

    def note_billed(self, cost: CostKind, resets_at: float | None) -> None:
        """`nox.ai.billing.SpendGuard`: a call outside the chat path was ended for its cost."""
        if cost is not CostKind.EXTRA_USAGE:
            self._note_paid_key()
            return
        limit = overage_limit(resets_at, self._now())
        self._note_limit(limit)
        if self._limit_listener is not None:
            self._limit_listener(limit)

    def set_limit_listener(self, listener: Callable[[ProviderLimit], None]) -> None:
        """Told of a limit met outside the chat path, which the router would not see."""
        self._limit_listener = listener

    def set_cloud_gate(self, gate: Callable[[AiRequest], str]) -> None:
        """`gate` says why a request may not go to the cloud right now ("" when it may). Asked
        right before starting and sending: the checks before that take time."""
        self._cloud_gate = gate
        self.conversation.gate = gate

    def _refuse_withheld(self, request: AiRequest) -> None:
        if reason := self._cloud_gate(request):
            raise CloudWithheldError(PROVIDER_ID, reason)

    async def billing_refusal(self) -> str:
        """Why no request may be sent because it could cost money, "" when one may. Checks the
        login first when that is due; `claude auth status` calls no model."""
        problem = await self._verify_installation(self.executable())
        return "" if self._cfg.allow_paid_usage else problem

    @property
    def info(self) -> ProviderInfo:
        return self._info

    @property
    def config(self) -> ClaudeCodeConfig:
        return self._cfg

    # -- command line ---------------------------------------------------------------------------

    def executable(self) -> list[str]:
        """Resolve the CLI once (``shutil.which`` handles.exe/.cmd on Windows)."""
        if self._command_override:
            return list(self._command_override)
        if self._resolved is None:
            found = shutil.which(self._cfg.command)
            if found is None:
                raise ProviderUnavailableError(
                    PROVIDER_ID, f"command not found: {self._cfg.command}"
                )
            self._resolved = found
        return [self._resolved]

    def build_args(
        self, system_prompt: str, *, model: str | None = None, max_budget_usd: float | None = None
    ) -> list[str]:
        """Arguments after the executable. The prompt itself goes to stdin (no length limit)."""
        args = [
            "-p",
            "--output-format",
            "stream-json",
            "--verbose",
            "--include-partial-messages",
            "--no-session-persistence",
            "--max-turns",
            "1",
            "--tools",
            "",
            "--permission-prompts",
            "none",
            "--strict-mcp-config",
            # No settings file of the user: it could set an API key or a paid backend.
            "--setting-sources",
            "",
        ]
        if self._cfg.safe_mode:
            args.append("--safe-mode")
        use_model = model if model is not None else self._cfg.model
        if use_model:
            args += ["--model", use_model]
        budget = self._cfg.max_budget_usd if max_budget_usd is None else max_budget_usd
        if budget and budget > 0:
            args += ["--max-budget-usd", f"{budget:.4f}"]
        if system_prompt:
            args += ["--system-prompt", system_prompt]
        return args

    # -- health -------------------------------------------------------------------------------

    async def health(self) -> ProviderInfo:
        """`_probe`, plus the state of the conversation session: when it was given up, Claude
        still answers - one process per turn, without Nox's tools - and the card says so."""
        info = await self._probe()
        if info.status is not HealthStatus.UNAVAILABLE and self.conversation.disabled:
            info = info.model_copy(
                update={
                    "status": HealthStatus.LIMITED,
                    "reason": f"{info.reason}; conversation session off "
                    f"({self.conversation.disabled_reason}) - one process per turn, no tools",
                }
            )
            self._info = info
        return info

    def _report(
        self, status: HealthStatus, reason: str, *, limited_until: datetime | None = None
    ) -> ProviderInfo:
        self._info = self._info.model_copy(
            update={"status": status, "reason": reason, "limited_until": limited_until}
        )
        return self._info

    def active_limit(self) -> ProviderLimit | None:
        """The plan limit that is used up right now; forgotten once its window has reset."""
        limit = self._limit
        if limit is not None and not limit.active(self._now()):
            log.info("claude_code.limit_over", kind=limit.kind)
            self._limit = limit = None
        return limit

    def _refuse_while_limited(self) -> None:
        """No process is started for a request while the plan limit holds: it would only fail."""
        limit = self.active_limit()
        if limit is not None:
            raise ProviderLimitedError(PROVIDER_ID, describe_limit(limit), limit)

    async def _probe(self) -> ProviderInfo:
        """What is known about the CLI without asking the model.

        A limit that is used up, a missing or disabled CLI, or a signed-out account make the
        provider `unavailable`; a request that failed since the last check makes it `limited`
        (the next request decides); otherwise it is `available`. The two local checks
        (`--version`, `auth status`) run once and again after a failure; `health_roundtrip` adds
        a real 1-token request to every probe, which costs quota.
        """
        if not self._cfg.enabled:
            return self._report(HealthStatus.UNAVAILABLE, "disabled in config")
        limit = self.active_limit()
        if limit is not None:
            return self._report(
                HealthStatus.UNAVAILABLE, describe_limit(limit), limited_until=limit.until
            )
        try:
            exe = self.executable()
        except ProviderUnavailableError as exc:
            return self._report(HealthStatus.UNAVAILABLE, exc.message)
        if self._cfg.health_roundtrip:
            return await self._probe_with_roundtrip(exe)
        problem = await self._verify_installation(exe)
        if problem:
            return self._report(HealthStatus.UNAVAILABLE, problem)
        if self._failure:
            return self._report(
                HealthStatus.LIMITED, f"{self.version}; last request failed: {self._failure}"
            )
        if self._answered:
            return self._report(HealthStatus.AVAILABLE, f"{self.version}; answering")
        if self._signed_in:
            return self._report(HealthStatus.AVAILABLE, f"{self.version}; signed in")
        return self._report(HealthStatus.LIMITED, f"{self.version}; login not verified")

    async def _verify_installation(self, exe: list[str]) -> str:
        """`_check_installation`, once until a request fails or `LOGIN_TRUSTED_S` has passed."""
        async with self._checking:
            age = (self._now() - self._checked_at).total_seconds()
            if self._checked and age < LOGIN_TRUSTED_S:
                return ""
            return await self._check_installation(exe)

    async def _check_installation(self, exe: list[str]) -> str:
        """`--version` and `auth status`: empty when the CLI is there and not signed out, else the
        reason it is unusable. Both are local; neither calls a model."""
        try:
            version = await self._run_simple([*exe, "--version"], timeout_s=LOCAL_CHECK_TIMEOUT_S)
        except ProviderError as exc:
            return f"--version failed: {exc.message}"
        self.version = version.strip()
        self._signed_in, self._cost = await self._login_state(exe)
        if self._signed_in is False:
            return f"{self.version}; not signed in (run `claude` once and log in)"
        if not self._cfg.allow_paid_usage and self._cost is not CostKind.SUBSCRIPTION:
            why = UNVERIFIED if self._cost is CostKind.UNKNOWN else PAID_BLOCKED
            return f"{self.version}; {why}"
        self._checked, self._checked_at = True, self._now()
        return ""

    async def _login_state(self, exe: list[str]) -> tuple[bool | None, CostKind]:
        """`claude auth status`: whether an account is signed in (`None` when the CLI is too old
        to have the command or answered with something else) and what a request would cost."""
        try:
            out = await self._run_simple(
                [*exe, "auth", "status"], timeout_s=LOCAL_CHECK_TIMEOUT_S, check=False
            )
            status = json.loads(out)
            signed_in = status.get("loggedIn")
        except (ProviderError, ValueError, AttributeError):
            return None, CostKind.UNKNOWN
        return (signed_in if isinstance(signed_in, bool) else None), cost_kind(status)

    async def _probe_with_roundtrip(self, exe: list[str]) -> ProviderInfo:
        """`health_roundtrip`: `--version` plus a 1-token request that verifies the login."""
        try:
            version = await self._run_simple([*exe, "--version"], timeout_s=LOCAL_CHECK_TIMEOUT_S)
        except ProviderError as exc:
            return self._report(HealthStatus.UNAVAILABLE, f"--version failed: {exc.message}")
        self.version = version.strip()
        probe = AiRequest(
            request_id="health-probe",
            role=AiRole.CHAT,
            messages=[Message(role="user", content="Reply with exactly: OK")],
            max_tokens=5,
            timeout_s=45.0,
            metadata={"cloud_reason": "health_check"},
        )
        try:
            response = await self.complete(probe, model=self._cfg.model or "haiku")
        except ProviderLimitedError as exc:
            return self._report(
                HealthStatus.UNAVAILABLE, describe_limit(exc.limit), limited_until=exc.limit.until
            )
        except ProviderError as exc:
            return self._report(HealthStatus.UNAVAILABLE, f"{self.version}; {exc.message}")
        return self._report(
            HealthStatus.AVAILABLE, f"{self.version}; round-trip {response.latency_ms} ms"
        )

    # -- what real requests teach -------------------------------------------------------------

    def _note_limit(self, limit: ProviderLimit) -> None:
        """A request ran into the plan limit: stay out until it resets."""
        log.warning(
            "claude_code.limit_reached",
            kind=limit.kind,
            until=limit.until.isoformat(),
            estimated=limit.estimated,
        )
        self._limit = limit

    def _note_paid_key(self) -> None:
        """A running request reported an API key: look at the login again before the next."""
        self._checked, self._cost = False, CostKind.API

    def _note_answered(self) -> None:
        self._answered, self._failure = True, ""

    def _note_failure(self, exc: ProviderError) -> None:
        """A request failed for a reason other than a limit: check the installation again at the
        next probe, and say what happened until a request is answered."""
        self._answered, self._checked = False, False
        self._failure = exc.message[:200]

    async def _observed(self, chunks: AsyncGenerator[AiChunk]) -> AsyncGenerator[AiChunk]:
        """The chunks of one request, noting how it ended for the health state."""
        try:
            async with contextlib.aclosing(chunks) as inner:
                async for chunk in inner:
                    yield chunk
        except (ProviderLimitedError, CloudWithheldError):
            raise  # already noted by whoever recognised it, or nothing is wrong with Claude
        except ProviderError as exc:
            self._note_failure(exc)
            raise
        else:
            self._note_answered()

    # -- AiProvider -----------------------------------------------------------------------------

    async def complete(self, request: AiRequest, *, model: str | None = None) -> AiResponse:
        async for _chunk in self._observed(self._stream(request, model=model)):
            pass
        result = self._last.pop(request.request_id, None)
        if result is None:  # cannot happen: _stream always records before the final chunk
            raise ProviderError(PROVIDER_ID, "stream ended without a result line")
        return result

    def stream(self, request: AiRequest) -> AsyncIterator[AiChunk]:
        """Conversation turns (the orchestrator's, marked by `session_id`) go to the warm session
        with tools; everything else to a one-shot process without tools."""
        if self._cfg.persistent and request.metadata.get("session_id"):
            return self._observed(self._stream_conversation(request))
        return self._observed(self._stream(request))

    async def _stream_conversation(self, request: AiRequest) -> AsyncGenerator[AiChunk]:
        """The warm session; if it cannot answer, the same model one-shot - never silently a
        different provider. After repeated failures the session is off for this run (health
        says so) and every conversation turn goes one-shot, without Nox's tools."""
        if not self._cfg.enabled:
            raise ProviderUnavailableError(PROVIDER_ID, "disabled in config")
        self._refuse_while_limited()
        await self._refuse_paid()
        if not self.conversation.disabled:
            yielded = False
            try:
                async with contextlib.aclosing(self.conversation.stream(request)) as chunks:
                    async for chunk in chunks:
                        yielded = True
                        yield chunk
            except (ProviderUnavailableError, ProviderTimeoutError):
                raise  # the kill switch, a missing login, or a turn that already took its time
            except ProviderError as exc:
                if yielded:
                    raise
                log.warning("claude_code.conversation_fallback", error=str(exc)[:300])
            else:
                self._record_conversation(request.request_id)
                return
        async for chunk in self._stream(request):
            yield chunk

    async def _refuse_paid(self) -> None:
        refusal = await self.billing_refusal()
        if refusal:
            raise ProviderUnavailableError(PROVIDER_ID, refusal)

    def _record_conversation(self, request_id: str) -> None:
        response = self.conversation.last.pop(request_id, None)
        if response is not None:
            self._last[request_id] = response
            if response.cost_usd is not None:
                self.last_cost_usd[request_id] = response.cost_usd

    def last_response(self, request_id: str) -> AiResponse | None:
        return self._last.pop(request_id, None)

    async def _stream(
        self, request: AiRequest, *, model: str | None = None
    ) -> AsyncGenerator[AiChunk]:
        if not self._cfg.enabled:
            raise ProviderUnavailableError(PROVIDER_ID, "disabled in config")
        self._refuse_while_limited()
        system_prompt, prompt = render_prompt(request)
        if not prompt.strip():
            raise ProviderError(PROVIDER_ID, "empty prompt", retryable=False)
        exe = self.executable()
        await self._refuse_paid()
        self._refuse_withheld(request)
        use_model = model or request.metadata.get("model")
        args = [*exe, *self.build_args(system_prompt, model=use_model)]
        timeout_s = min(request.timeout_s, self._cfg.timeout_s)
        deadline = time.monotonic() + timeout_s
        started = time.perf_counter()
        parser = ClaudeStreamParser()
        parts: list[str] = []
        result: StreamItem | None = None
        refusal: StreamItem | None = None
        api_error: StreamItem | None = None
        first_token_ms: int | None = None
        #: The answer was ended here, because going on would have cost money.
        cut = False

        proc = await self._spawn(args)
        assert proc.stdout is not None and proc.stdin is not None and proc.stderr is not None
        try:
            self._refuse_withheld(request)
        except CloudWithheldError:
            await _kill(proc)
            raise
        stderr_task = asyncio.ensure_future(proc.stderr.read(STDERR_CAPTURE_BYTES))
        with recorded(
            self.recorder,
            reason=request.metadata.get("cloud_reason") or request.role.value,
            model=use_model or self._cfg.model or "default",
            cost=self._cost,
            chars_in=len(system_prompt) + len(prompt),
        ) as call:
            try:
                proc.stdin.write(prompt.encode("utf-8"))
                await proc.stdin.drain()
                proc.stdin.close()
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise ProviderTimeoutError(PROVIDER_ID, f"timeout after {timeout_s:.0f}s")
                    try:
                        raw = await asyncio.wait_for(proc.stdout.readline(), timeout=remaining)
                    except TimeoutError as exc:
                        raise ProviderTimeoutError(
                            PROVIDER_ID, f"timeout after {timeout_s:.0f}s"
                        ) from exc
                    if not raw:
                        break
                    item = parser.feed(raw.decode("utf-8", errors="replace"))
                    if item is None:
                        continue
                    call.model = parser.model or call.model
                    billed = billed_by(item, allow_paid=self._cfg.allow_paid_usage)
                    if item.overage:
                        call.cost = CostKind.EXTRA_USAGE
                        if billed is CostKind.EXTRA_USAGE:
                            limit = overage_limit(item.limit_resets_at, self._now())
                            self._note_limit(limit)
                            if not parts:
                                raise ProviderLimitedError(
                                    PROVIDER_ID, describe_limit(limit), limit
                                )
                            language = request.metadata.get("language", "de")[:2]
                            notice = LIMIT_CUTOFF_NOTICE.get(language, LIMIT_CUTOFF_NOTICE["en"])
                            parts.append(notice)
                            yield AiChunk(request_id=request.request_id, delta=notice)
                            cut = True
                            break
                    if billed is CostKind.API:
                        self._note_paid_key()
                        call.cost = CostKind.API
                        raise ProviderUnavailableError(PROVIDER_ID, PAID_BLOCKED)
                    if item.refused:
                        refusal = merge_refusals(refusal, item)
                    elif item.kind == "api_error":
                        api_error = item
                    elif item.kind == "delta" and item.text:
                        if first_token_ms is None:
                            first_token_ms = int((time.perf_counter() - started) * 1000)
                        parts.append(item.text)
                        call.chars_out += len(item.text)
                        yield AiChunk(request_id=request.request_id, delta=item.text, done=False)
                    elif item.kind == "result":
                        result = item
                        call.input_units = item.tokens_in
                        call.output_units = item.tokens_out
                        break
                if not cut:
                    await self._finish(proc, stderr_task, result, refusal, api_error)
                call.outcome = "limited" if cut else "ok"
            finally:
                await _kill(proc)
                if not stderr_task.done():
                    stderr_task.cancel()
        assert result is not None or cut
        result = result or StreamItem(kind="result")
        text = "".join(parts) if parts else result.text
        response = AiResponse(
            request_id=request.request_id,
            provider=PROVIDER_ID,
            text=text,
            latency_ms=int((time.perf_counter() - started) * 1000),
            tokens_in=result.tokens_in,
            tokens_out=result.tokens_out,
            cost_usd=result.cost_usd,
        )
        self._last[request.request_id] = response
        if result.cost_usd is not None:
            self.last_cost_usd[request.request_id] = result.cost_usd
        log.debug(
            "claude_code.completed",
            request_id=request.request_id,
            model=parser.model,
            first_token_ms=first_token_ms,
            latency_ms=response.latency_ms,
            tokens_in=result.tokens_in,
            tokens_out=result.tokens_out,
            cost_usd=result.cost_usd,
        )
        yield AiChunk(request_id=request.request_id, delta="", done=True)

    async def _finish(
        self,
        proc: asyncio.subprocess.Process,
        stderr_task: asyncio.Future[bytes],
        result: StreamItem | None,
        refusal: StreamItem | None = None,
        api_error: StreamItem | None = None,
    ) -> None:
        """Wait for exit, then translate error results into exceptions. A request that a plan
        limit refused (`refusal`, or the wording of the error) becomes `ProviderLimitedError`.
        The CLI's own sentence about a failure (`refusal`/`api_error` with `synthetic`) is the
        error, never an answer."""
        try:
            await asyncio.wait_for(proc.wait(), timeout=10.0)
        except TimeoutError:
            await _kill(proc)
        stderr = ""
        try:
            stderr = (await asyncio.wait_for(stderr_task, timeout=2.0)).decode("utf-8", "replace")
        except (TimeoutError, asyncio.CancelledError):
            pass
        if result is None:
            detail = stderr.strip().splitlines()[-1:] or [f"exit code {proc.returncode}"]
            raise ProviderError(PROVIDER_ID, f"no result line ({detail[0][:200]})")
        told = refusal if refusal is not None and refusal.synthetic else api_error
        if result.is_error or told is not None:
            message = (
                (told.error or told.text if told else "")
                or result.error
                or result.terminal_reason
                or "unknown error"
            )
            if refusal is not None or looks_like_limit(message):
                limit = limit_for(
                    PROVIDER_ID,
                    kind=refusal.limit_kind if refusal else "",
                    resets_at=refusal.limit_resets_at if refusal else None,
                    now=self._now(),
                    message=message,
                )
                self._note_limit(limit)
                raise ProviderLimitedError(PROVIDER_ID, message, limit)
            lowered = message.lower()
            if "not logged in" in lowered or "login" in lowered or "authentication" in lowered:
                raise ProviderUnavailableError(PROVIDER_ID, message)
            raise ProviderError(PROVIDER_ID, message)

    async def _spawn(self, args: list[str]) -> asyncio.subprocess.Process:
        try:
            return await asyncio.create_subprocess_exec(
                *args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=self.environment(),
                limit=STDOUT_LINE_LIMIT,
                creationflags=_creationflags(),
            )
        except FileNotFoundError as exc:
            raise ProviderUnavailableError(PROVIDER_ID, f"cannot start {args[0]}: {exc}") from exc
        except OSError as exc:
            raise ProviderError(PROVIDER_ID, f"cannot start {args[0]}: {exc}") from exc

    async def _run_simple(self, args: list[str], *, timeout_s: float, check: bool = True) -> str:
        """Run a short command and return its stdout; with `check`, a non-zero exit is an error."""
        proc = await self._spawn(args)
        try:
            out, err = await asyncio.wait_for(proc.communicate(b""), timeout=timeout_s)
        except TimeoutError as exc:
            await _kill(proc)
            raise ProviderTimeoutError(PROVIDER_ID, f"{args[1:]} timed out") from exc
        finally:
            await _kill(proc)
        if check and proc.returncode != 0:
            raise ProviderError(
                PROVIDER_ID, f"exit {proc.returncode}: {err.decode('utf-8', 'replace')[:200]}"
            )
        return out.decode("utf-8", "replace")


def _creationflags() -> int:
    # No console window for the child on Windows; the value is 0 elsewhere.
    if sys.platform == "win32":
        return int(getattr(os, "CREATE_NO_WINDOW", 0x08000000))
    return 0


async def _kill(proc: asyncio.subprocess.Process) -> None:
    """Terminate the child and everything it started if it is still running (cancellation / kill
    switch path)."""
    if proc.returncode is not None:
        return
    kill_with_children(proc)
    try:
        await asyncio.wait_for(proc.wait(), timeout=5.0)
    except TimeoutError:
        log.warning("claude_code.kill_timeout", pid=proc.pid)
