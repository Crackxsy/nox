"""ToolExecutor: the permission-checked execution pipeline (Tool Model "Execution pipeline").

Steps, in order: registry lookup (unknown -> refused) -> input validation against the tool's
`input_model` (invalid -> tool error, never executed) -> `PermissionRequest` built from the tool
name/target, or from the per-call `CallScope` of a tool that has one -> `PermissionEngine.check()`
(deny -> tool error; confirm -> `request_confirmation()` and wait, 60 s timeout = deny; allow ->
run) -> execution with a timeout and cancellation on `security.kill_switch` -> every outcome is
audited (actor/tool/action/target/decision/duration, never the tool's input or output - those may
carry private content). A handler that answers with a failure (`reported_failure`) is a failed
call: audited as `failed`, `ok=False`, with its answer kept in `data` for the caller to explain.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, ValidationError

from nox.core.events import E, EventBus
from nox.core.logging import get_logger
from nox.ipc.errors import IpcError
from nox.security.display import confirmation_detail
from nox.security.model import (
    AuditLog,
    Decision,
    KillSwitch,
    PermissionRequest,
    PermissionResult,
    Risk,
    argument_binding,
)
from nox.security.reserved import untrusted_text
from nox.security.taint import current_conversation
from nox.tools.registry import ToolRegistry, ToolSpec

log = get_logger(__name__)

DEFAULT_TIMEOUT_S = 30.0
#: How long the reason of a failed call may be where it is shown or spoken (`failure_reason`).
MAX_REASON_CHARS = 200

# Tool-error codes returned to the model/orchestrator (never a raised exception).
ERR_UNKNOWN_TOOL = "tool.unknown"
ERR_INVALID_INPUT = "tool.invalid_input"
ERR_AUDIT_UNAVAILABLE = "audit.unavailable"
#: Risks whose calls are recorded before they run, and refused when that is not possible.
_RECORDED_FIRST = frozenset({Risk.MEDIUM, Risk.HIGH, Risk.CRITICAL})
ERR_PERMISSION_DENIED = "permission.denied"
ERR_CONFIRM_REQUIRED = "permission.confirm_required"
ERR_TIMEOUT = "tool.timeout"
ERR_CANCELLED = "tool.cancelled"
ERR_FAILED = "tool.error"


#: Which of two answers about one call wins: the larger number.
_STRICTNESS = {Decision.ALLOW: 0, Decision.CONFIRM: 1, Decision.DENY: 2}


class ConfirmingPermissionEngine(Protocol):
    """The subset of `DefaultPermissionEngine` the executor needs: `check()` plus the confirmation
    round-trip (`request_confirmation`/`await_confirmation`). Kept local rather than widening the
    shared `nox.security.model.PermissionEngine` Protocol."""

    def check(self, request: PermissionRequest) -> PermissionResult: ...
    def request_confirmation(self, request: PermissionRequest) -> str: ...
    async def await_confirmation(
        self, grant_id: str, *, timeout: float | None = None
    ) -> PermissionResult: ...


@dataclass(frozen=True)
class CallDecision:
    """How the running call was allowed - for handlers that hand it on (a node's receipt)."""

    #: `user` (answered a prompt), `grant` (a remembered answer), `profile` (the rules allow it
    #: without asking), `device` (left to the device's own confirmation).
    decided_by: str
    tainted: bool = False


#: Set by the executor around the handler of every allowed call.
CALL_DECISION: ContextVar[CallDecision | None] = ContextVar("nox_call_decision", default=None)


class ToolResult(BaseModel):
    model_config = ConfigDict(frozen=True)
    ok: bool
    data: dict[str, Any] | None = None
    error: str | None = None
    decision: str = Decision.DENY.value
    duration_ms: float = 0.0
    #: The typed error a failing handler raised (`IpcError`), for a caller that passes it on.
    cause: str = ""
    retryable: bool = False


class ToolTimeoutError(Exception):
    """The handler did not finish within the executor's timeout."""


class ToolCancelledError(Exception):
    """The kill switch engaged while the handler was running."""


def reported_failure(data: object) -> bool:
    """Whether a handler's answer says the call did not work: `ok: False`, or - where the answer
    has no `ok` at all, as a call routed to a device that never ran it - a non-empty `error`."""
    if not isinstance(data, dict):
        return False
    if data.get("ok") is False:
        return True
    return "ok" not in data and bool(data.get("error"))


def failure_reason(result: Any) -> str:
    """Why a call failed, in the tool's own words where it gave any, else the error code: one
    printable line of bounded length. The text may come from outside (a server, a file name): a
    caller that puts it into a conversation marks that conversation (`nox.security.taint`)."""
    data = getattr(result, "data", None) or {}
    said = data.get("error") or data.get("reason") or result.error
    return untrusted_text(said, MAX_REASON_CHARS)


def split_tool_action(name: str) -> tuple[str, str]:
    """Dotted tool name -> (tool, action) the way `PermissionRequest` expects it: `obs.scene.switch`
    -> ("obs", "scene.switch"); `time.now` -> ("time", "now"); a bare name has no action."""
    tool, _, action = name.partition(".")
    return tool, action


class ToolExecutor:
    """Implements `nox.tools.executor`'s pipeline; see module docstring."""

    def __init__(
        self,
        registry: ToolRegistry,
        permission_engine: ConfirmingPermissionEngine,
        audit: AuditLog,
        bus: EventBus | None,
        killswitch: KillSwitch,
        *,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._registry = registry
        self._permission_engine = permission_engine
        self._audit = audit
        self._bus = bus
        self._killswitch = killswitch
        self._timeout_s = timeout_s
        self._clock = clock

    async def call(
        self,
        agent: str,
        name: str,
        arguments: dict[str, Any],
        *,
        mode: str,
        task_id: str | None = None,
        origin: str = "chat",
        interactive: bool = True,
        actor: str = "",
        target_argument: str = "",
    ) -> ToolResult:
        """Run one call for `agent`. A caller nobody can be asked for passes `interactive=False`:
        a call that would need a confirmation is refused, and so is one that only an answer
        remembered for someone else's call would allow. `actor` names the caller in the audit
        log where that is more precise than `agent` (which the rules see); `target_argument`
        names the argument that is the permission target of a tool that declares none."""
        started = self._clock()
        actor = actor or agent
        tool, action = split_tool_action(name)

        spec = self._registry.get(name)
        if spec is None:
            log.info("tools.call_refused", tool=name, reason="unknown")
            return self._finish(
                agent=actor,
                tool=tool,
                action=action,
                target="",
                task_id=task_id,
                decision=Decision.DENY,
                started=started,
                result="refused",
                ok=False,
                error=ERR_UNKNOWN_TOOL,
            )

        try:
            validated = spec.input_model.model_validate(arguments)
        except ValidationError as exc:
            log.info("tools.call_invalid_input", tool=name, errors=exc.error_count())
            return self._finish(
                agent=actor,
                tool=tool,
                action=action,
                target="",
                task_id=task_id,
                decision=Decision.DENY,
                started=started,
                result="validation_failed",
                ok=False,
                error=ERR_INVALID_INPUT,
            )

        payload = validated.model_dump(mode="json")
        if spec.prepare is not None:
            await spec.prepare(payload)
        risk = spec.risk
        device = ""
        device_name = ""
        delegated = False
        rememberable = spec.rememberable
        if spec.scope is not None:
            try:
                scope = spec.scope(payload)
            except ValueError as exc:
                log.info("tools.call_unscoped", tool=name, reason=str(exc))
                return self._finish(
                    agent=actor,
                    tool=tool,
                    action=action,
                    target="",
                    task_id=task_id,
                    decision=Decision.DENY,
                    started=started,
                    result="validation_failed",
                    ok=False,
                    error=ERR_INVALID_INPUT,
                )
            action, risk, device = scope.action, scope.risk, scope.device
            device_name = scope.device_name
            delegated = scope.confirm_on_device and bool(scope.device)
            rememberable = rememberable and scope.rememberable
        target = spec.targets(payload) if spec.targets is not None else ""
        if spec.scope is not None and scope.target:
            target = scope.target
        if not target and target_argument:
            target = str(payload.get(target_argument, ""))
        request = PermissionRequest(
            agent=agent,
            tool=tool,
            action=action,
            mode=mode,
            risk=risk,
            target=target,
            task_id=task_id,
            origin=origin,
            rememberable=rememberable,
            network=spec.network(payload) if callable(spec.network) else spec.network,
            conversation=current_conversation(),
            lookup=spec.lookup(payload) if spec.lookup is not None else "",
            device=device,
            device_name=device_name,
            binding=argument_binding(name, payload),
        )

        others = scope.other_targets if spec.scope is not None else ()
        checked: tuple[str, ...] = ()
        if others:
            checked = others if scope.each_target else (target, *others)
            # What is checked one by one is also remembered one by one.
            request = request.model_copy(update={"checked_targets": checked})
        asked = [request.model_copy(update={"target": item}) for item in checked]
        first, *rest = asked or [request]
        result = self._permission_engine.check(first)
        for other in rest:
            second = self._permission_engine.check(other)
            stricter = _STRICTNESS[second.decision] - _STRICTNESS[result.decision]
            # On a tie, an answer resting on a grant wins: what cannot ask may not use it.
            if stricter > 0 or (stricter == 0 and second.grant_id and not result.grant_id):
                result = second
        decision = result.decision
        decided_by = "grant" if result.grant_id else "profile"
        if not interactive and (decision is Decision.CONFIRM or result.grant_id):
            return self._finish(
                agent=actor,
                tool=tool,
                action=action,
                target=target,
                device=device,
                task_id=task_id,
                decision=Decision.DENY,
                started=started,
                result="denied",
                ok=False,
                error=ERR_CONFIRM_REQUIRED,
            )
        if decision is Decision.CONFIRM and delegated:
            # The node asks the person at the device itself and refuses without a yes there.
            log.info("tools.confirm_delegated_to_device", tool=name)
            decision = Decision.ALLOW
            decided_by = "device"
        elif decision is Decision.CONFIRM:
            decided_by = "user"
            # Made from the very payload the handler gets below: shown is what runs.
            shown = spec.preview(payload) if spec.preview is not None else payload
            detail = confirmation_detail(shown)
            # A preview that shows another value than the one that runs hides it as well.
            replaced = any(value != payload.get(key) for key, value in shown.items())
            request = request.model_copy(
                update={
                    "detail": detail.text,
                    "detail_truncated": detail.truncated,
                    "detail_masked": detail.masked or replaced,
                }
            )
            grant_id = self._permission_engine.request_confirmation(request)
            confirmed = await self._permission_engine.await_confirmation(grant_id)
            decision = confirmed.decision

        if decision is not Decision.ALLOW:
            return self._finish(
                agent=actor,
                tool=tool,
                action=action,
                target=target,
                device=device,
                task_id=task_id,
                decision=decision,
                started=started,
                result="denied",
                ok=False,
                error=ERR_PERMISSION_DENIED,
            )

        def stopped() -> ToolResult:
            log.warning("tools.call_blocked_kill_switch", tool=name)
            return self._finish(
                agent=actor,
                tool=tool,
                action=action,
                target=target,
                device=device,
                task_id=task_id,
                decision=Decision.DENY,
                started=started,
                result="denied",
                ok=False,
                error=ERR_PERMISSION_DENIED,
            )

        if self._killswitch.is_engaged():
            return stopped()

        if risk in _RECORDED_FIRST:
            # Fail closed: nothing that changes things runs unless it can be written down first.
            # (Stopp, privacy and the kill switch never wait for the audit log.)
            try:
                await self._record_start(actor, tool, action, target, task_id, device)
            except Exception as exc:  # noqa: BLE001 - whatever stopped the write, do not run
                log.error("tools.call_blocked_audit", tool=name, error=type(exc).__name__)
                return self._finish(
                    agent=actor,
                    tool=tool,
                    action=action,
                    target=target,
                    device=device,
                    task_id=task_id,
                    decision=Decision.DENY,
                    started=started,
                    result="refused",
                    ok=False,
                    error=ERR_AUDIT_UNAVAILABLE,
                )
            # Writing it down takes a moment, and Stopp may have been pressed during it. Nothing
            # between this check and the handler's own cancellation watch yields.
            if self._killswitch.is_engaged():
                return stopped()

        try:
            tainted = False
            is_tainted = getattr(self._permission_engine, "is_tainted", None)
            if callable(is_tainted) and request.conversation:
                tainted = bool(is_tainted(request.conversation))
            reset = CALL_DECISION.set(CallDecision(decided_by=decided_by, tainted=tainted))
            try:
                data = await self._run(spec, payload)
            finally:
                CALL_DECISION.reset(reset)
        except asyncio.CancelledError:
            try:
                self._finish(
                    agent=actor,
                    tool=tool,
                    action=action,
                    target=target,
                    device=device,
                    task_id=task_id,
                    decision=Decision.ALLOW,
                    started=started,
                    result="aborted",
                    ok=False,
                    error=ERR_CANCELLED,
                )
            except Exception as exc:  # noqa: BLE001 - the cancellation goes up, whatever failed
                log.error("tools.abort_not_recorded", tool=name, error=type(exc).__name__)
            raise
        except ToolCancelledError:
            return self._finish(
                agent=actor,
                tool=tool,
                action=action,
                target=target,
                device=device,
                task_id=task_id,
                decision=Decision.ALLOW,
                started=started,
                result="aborted",
                ok=False,
                error=ERR_CANCELLED,
            )
        except ToolTimeoutError:
            return self._finish(
                agent=actor,
                tool=tool,
                action=action,
                target=target,
                device=device,
                task_id=task_id,
                decision=Decision.ALLOW,
                started=started,
                result="failed",
                ok=False,
                error=ERR_TIMEOUT,
            )
        except Exception as exc:  # noqa: BLE001 - a failing handler is a tool error, not a crash
            log.error("tools.call_failed", tool=name, error=f"{type(exc).__name__}: {exc}")
            failure = self._finish(
                agent=actor,
                tool=tool,
                action=action,
                target=target,
                device=device,
                task_id=task_id,
                decision=Decision.ALLOW,
                started=started,
                result="failed",
                ok=False,
                error=ERR_FAILED,
            )
            if isinstance(exc, IpcError):
                update = {"cause": exc.code, "retryable": exc.retryable}
                return failure.model_copy(update=update)
            return failure

        failed = reported_failure(data)
        if failed:
            log.info("tools.call_reported_failure", tool=name)
        return self._finish(
            agent=actor,
            tool=tool,
            action=action,
            target=target,
            device=device,
            task_id=task_id,
            decision=Decision.ALLOW,
            started=started,
            result="failed" if failed else "ok",
            ok=not failed,
            error=ERR_FAILED if failed else None,
            data=data,
        )

    # ---- execution with timeout + kill-switch cancellation ---------------------------------------

    async def _run(self, spec: ToolSpec, payload: dict[str, Any]) -> dict[str, Any]:
        handler_task: asyncio.Task[dict[str, Any]] = asyncio.ensure_future(spec.handler(payload))
        kill_task: asyncio.Task[Any] | None = None
        if self._bus is not None:
            kill_task = asyncio.ensure_future(self._bus.wait_for(E.SECURITY_KILL_SWITCH))
        waitables: list[asyncio.Task[Any]] = [handler_task]
        if kill_task is not None:
            waitables.append(kill_task)
        per_call = spec.call_timeout_s(payload) if spec.call_timeout_s is not None else None
        timeout_s = per_call or spec.timeout_s or self._timeout_s
        try:
            done, _pending = await asyncio.wait(
                waitables, timeout=timeout_s, return_when=asyncio.FIRST_COMPLETED
            )
        except asyncio.CancelledError:
            handler_task.cancel()
            if kill_task is not None:
                kill_task.cancel()
            raise

        if handler_task in done:
            if kill_task is not None and not kill_task.done():
                kill_task.cancel()
            return handler_task.result()

        handler_task.cancel()
        current = asyncio.current_task()
        assert current is not None
        requested = current.cancelling()
        try:
            # The suppressed error is the handler's. A cancellation of this call that arrives
            # while it waits looks the same, so it is counted and passed on afterwards.
            with contextlib.suppress(asyncio.CancelledError):
                await handler_task
        finally:
            if current.cancelling() > requested:
                if kill_task is not None:
                    kill_task.cancel()
                raise asyncio.CancelledError
        if kill_task is not None and kill_task in done:
            raise ToolCancelledError("kill switch engaged")
        if kill_task is not None:
            kill_task.cancel()
        raise ToolTimeoutError(f"tool timed out after {timeout_s:g}s")

    async def _record_start(
        self,
        agent: str,
        tool: str,
        action: str,
        target: str,
        task_id: str | None,
        device: str,
    ) -> None:
        write_through = getattr(self._audit, "append_now", None)
        entry: dict[str, Any] = {
            "actor": agent,
            "tool": tool,
            "action": action,
            "target": target,
            "decision": Decision.ALLOW.value,
            "result": "started",
            "task_id": task_id,
            "details": {"device": device} if device else None,
        }
        if write_through is None:
            self._audit.append(**entry)  # a log without a queue writes before it returns
        else:
            await asyncio.to_thread(write_through, **entry)

    # ---- audit -------------------------------------------------------------------------------

    def _finish(
        self,
        *,
        agent: str,
        tool: str,
        action: str,
        target: str,
        task_id: str | None,
        decision: Decision,
        started: float,
        result: str,
        ok: bool,
        error: str | None = None,
        data: dict[str, Any] | None = None,
        device: str = "",
    ) -> ToolResult:
        duration_ms = (self._clock() - started) * 1000
        details = {"duration_ms": f"{duration_ms:.1f}"}
        if device:
            details["device"] = device
        self._audit.append(
            actor=agent,
            tool=tool,
            action=action,
            target=target,
            decision=decision.value,
            result=result,
            task_id=task_id,
            details=details,
        )
        return ToolResult(
            ok=ok, data=data, error=error, decision=decision.value, duration_ms=duration_ms
        )
