"""The kill switch and panic mode.

`engage()` flips the safe-mode flag first, because the permission engine and the privacy service
read it on every decision. It then audits the engagement, emits `security.kill_switch`, and runs
every registered stop hook in parallel with a per-hook timeout, without waiting for a slow listener
of the event. The audit entry is written before
the hooks run, so a hook that fails cannot cost us the record that the kill happened; the hook
results are appended in a second entry. `engage()` never raises.

`panic()` is `engage()` plus privacy offline, the panic flag and `security.panic`, which hides the
pet. The stop hooks end what listens for `security.panic`, so the kill event and
`stopping_for_panic` already say that it is a panic.

`resume()` needs `pin_ok=True` after a security-path kill - tamper, a broken audit chain, panic.
After a user-initiated kill (tray, hotkey, UI, dashboard, voice) the explicit request is enough.
Both outcomes are audited with the origin and whether it was a security-path kill.

An engagement is written down (`KillStateStore`) before anything else can fail, and a new service
starts engaged when it finds one. Only `resume()` releases it. After a restart `restore_privacy()`
brings a panic back early, and `reassert()` fires the stop again once everything is built.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from nox.core.events import E, EventBus
from nox.core.events import KillSwitch as KillSwitchPayload
from nox.core.state import PrivacyMode
from nox.security._events import publish
from nox.security._logging import get_logger
from nox.security.audit_sink import SafeAuditLog
from nox.security.constants import SECURITY_PATH_ORIGINS
from nox.security.killstate import KillRecord, KillStateStore
from nox.security.model import AuditLog
from nox.security.privacy import PrivacyService

log = get_logger(__name__)

#: Whether the stop this task belongs to is a panic. Set inside the task that carries a stop out,
#: so its hooks see their own stop's answer, whatever other stops run beside it.
_FOR_PANIC: ContextVar[bool] = ContextVar("nox_stop_for_panic", default=False)

#: How long the stop event is ahead of the stop hooks: enough for every listener that answers, too
#: short for one that hangs to matter.
EVENT_HEAD_START_S = 0.05
#: How long past its budget a cancelled stop hook may take to clean up before the switch moves on.
HOOK_CLEANUP_S = 1.0
#: How long a resume waits for a stop that is still running; longer than any stop takes.
RESUME_WAIT_S = 30.0

StopHook = Callable[[], Awaitable[None]]
Clock = Callable[[], datetime]

__all__ = [
    "SECURITY_PATH_ORIGINS",
    "KillReport",
    "KillSwitchService",
    "PanicModeService",
]


class KillReport(BaseModel):
    model_config = ConfigDict(frozen=True)
    engaged: bool
    already_engaged: bool = False
    origin: str = ""
    reason: str = ""
    security_path: bool = False  # True -> resuming needs the PIN
    hooks: dict[str, str] = Field(default_factory=dict)  # name -> ok | timeout | error:<ExcType>
    #: Empty when the engagement completed; otherwise what went wrong while publishing or running
    #: the stop hooks. The switch is engaged either way - this says the report is incomplete.
    partial_failure: str = ""


class KillSwitchService:
    """Implements `nox.security.model.KillSwitch`; `PanicModeService` adapts it to `PanicMode`."""

    def __init__(
        self,
        *,
        bus: EventBus | None = None,
        audit: AuditLog | None = None,
        privacy: PrivacyService | None = None,
        hook_timeout_s: float = 2.0,
        clock: Clock | None = None,
        state: KillStateStore | None = None,
    ) -> None:
        self._state = state
        self._bus = bus
        self._audit = SafeAuditLog(audit)
        self._privacy = privacy
        self._hook_timeout = hook_timeout_s
        self._clock: Clock = clock or (lambda: datetime.now(UTC))
        self._hooks: dict[str, StopHook] = {}
        self._resume_hooks: dict[str, StopHook] = {}
        self._engaged = False
        self._engaged_at: datetime | None = None
        self._origin = ""
        self._reason = ""
        self._security_path = False
        self._panic = False
        #: Engaged by what was read at construction, not by anything that happened since.
        self._restored = False
        #: How often `engage` ran, so a resume can tell that a stop arrived while it waited.
        self._stops = 0
        #: Stops under way; held so that one outlives a caller that is cancelled.
        self._running: set[asyncio.Task[Any]] = set()
        self._hook_runs: set[asyncio.Task[str]] = set()
        self._panic_steps: set[asyncio.Future[Any]] = set()
        #: Stop events whose delivery outlived their stop; held so that they can end.
        self._deliveries: set[asyncio.Task[None]] = set()
        record = state.load() if state is not None else None
        if record is not None and record.engaged:
            self._engaged = self._restored = True
            self._engaged_at = _parsed(record.engaged_at) or self._clock()
            self._origin = record.origin
            self._reason = record.reason
            self._security_path = record.security_path
            self._panic = record.panic
            # Written back: what was derived (a lost or damaged file) is on disk again.
            self._keep()

    def register_resume_hook(self, name: str, hook: StopHook) -> Callable[[], None]:
        """Called (and awaited, errors logged) after a successful resume - nodes go on."""
        self._resume_hooks[name] = hook

        def _unregister() -> None:
            self._resume_hooks.pop(name, None)

        return _unregister

    def register_stop_hook(self, name: str, hook: StopHook) -> Callable[[], None]:
        self._hooks[name] = hook

        def _unregister() -> None:
            self._hooks.pop(name, None)

        return _unregister

    # ---- KillSwitch protocol ---------------------------------------------------------------------

    def is_engaged(self) -> bool:
        return self._engaged

    async def trigger(self, *, by: str, reason: str = "") -> None:
        await self.engage(by, reason)

    @property
    def stops(self) -> int:
        """Read it before asking for the PIN and hand it to `resume(since=...)`."""
        return self._stops

    @property
    def stopping_for_panic(self) -> bool:
        """For a stop hook: whether the stop it runs for is a panic."""
        return _FOR_PANIC.get()

    @property
    def engaged_at(self) -> datetime | None:
        return self._engaged_at

    @property
    def origin(self) -> str:
        return self._origin

    @property
    def security_path(self) -> bool:
        """Whether the engaged kill came from the security path (resume then needs the PIN)."""
        return self._security_path

    async def engage(
        self,
        origin: str,
        reason: str = "",
        *,
        security_path: bool | None = None,
        panic: bool = False,
    ) -> KillReport:
        self._stops += 1
        already = self._engaged
        by_security_path = (
            origin in SECURITY_PATH_ORIGINS if security_path is None else security_path
        )
        # Sticky while engaged: a user kill on top of a security-path kill must not clear the flag.
        self._security_path = by_security_path or (already and self._security_path)
        self._panic = panic or (already and self._panic)
        self._engaged = True
        self._engaged_at = self._clock()
        self._origin = origin
        self._reason = reason
        report = KillReport(
            engaged=True,
            already_engaged=already,
            origin=origin,
            reason=reason,
            security_path=self._security_path,
        )
        # Written first, without awaiting anything: a crash in the lines below must not lose it.
        failure = self._keep()
        stop = self._stop_everything(report, failure, panic=panic)
        return await self._outliving_the_caller(stop)

    async def _outliving_the_caller(self, stop: Coroutine[Any, Any, KillReport]) -> KillReport:
        """Run a stop in its own task. One of the hooks may end whoever asked - a plugin that
        sent the kill is stopped by it - and that must not cancel the rest of the stop."""
        task = asyncio.get_running_loop().create_task(stop)
        self._running.add(task)
        task.add_done_callback(self._running.discard)
        return await asyncio.shield(task)

    async def _stop_everything(
        self, report: KillReport, failure: str, *, panic: bool
    ) -> KillReport:
        _FOR_PANIC.set(panic)
        origin, reason = report.origin, report.reason
        already = report.already_engaged
        # The event goes out first: the permission engine, the UI and the workers all react to it,
        # and every millisecond here is a millisecond in which something may still act. The hooks
        # do not wait for its delivery to end, only a moment for it to get ahead.
        delivery: asyncio.Task[None] | None = None
        try:
            payload = _kill_event(origin, reason, panic=panic)
            delivery = asyncio.get_running_loop().create_task(
                publish(self._bus, E.SECURITY_KILL_SWITCH, payload)
            )
            done, _pending = await asyncio.wait({delivery}, timeout=EVENT_HEAD_START_S)
            if done:
                delivery.result()
        except Exception as exc:  # noqa: BLE001 - the kill switch must never raise
            failure = f"{failure}; {type(exc).__name__}: {exc}".lstrip("; ")
            log.exception("security.kill_switch_publish_error")
        # Audited before the hooks run, and unconditionally: a kill that happened must be in the
        # log even when a stop hook then fails. Previously the audit sat after the hooks inside
        # the same `try`, so a failure anywhere above it cost the record entirely.
        self._audit.append(
            actor=origin,
            action="kill_switch.engage",
            details={
                "reason": reason,
                "already_engaged": str(already).lower(),
                "security_path": str(self._security_path).lower(),
                "publish_error": failure,
            },
        )
        hooks: dict[str, str] = {}
        try:
            hooks = await self._run_hooks()
            # The bus waits only so long for a listener; then it names those still running.
            if delivery is not None and not delivery.done():
                done, _pending = await asyncio.wait(
                    {delivery}, timeout=self._hook_timeout + HOOK_CLEANUP_S
                )
                if done:
                    delivery.result()
                else:
                    self._deliveries.add(delivery)
                    delivery.add_done_callback(self._deliveries.discard)
                    hooks["listener.delivery"] = "timeout"
            unfinished = getattr(self._bus, "unfinished_stop_handlers", None)
            for name in unfinished() if unfinished else ():
                hooks[f"listener.{name}"] = "timeout"
            log.critical("security.kill_switch_engaged", by=origin, reason=reason, hooks=hooks)
        except Exception as exc:  # noqa: BLE001 - the kill switch must never raise
            failure = f"{failure}; {type(exc).__name__}: {exc}".lstrip("; ")
            log.exception("security.kill_switch_hooks_error")
        self._audit.append(
            actor=origin,
            action="kill_switch.hooks",
            decision="allow" if not failure else "deny",
            result="ok" if not failure else "failed",
            details={**{f"hook.{k}": v for k, v in hooks.items()}, "error": failure},
        )
        return report.model_copy(update={"hooks": hooks, "partial_failure": failure})

    def _keep(self) -> str:
        """Write the engagement down. Returns what went wrong, or ''. Never raises."""
        if self._state is None:
            return ""
        try:
            self._state.save(
                KillRecord(
                    engaged=True,
                    origin=self._origin,
                    reason=self._reason[:200],
                    security_path=self._security_path,
                    panic=self._panic,
                    engaged_at=self._engaged_at.isoformat() if self._engaged_at else "",
                )
            )
        except Exception as exc:  # noqa: BLE001 - the kill switch must never raise
            log.error("security.kill_state_not_written", error=type(exc).__name__)
            return f"{type(exc).__name__}: the stop could not be written down"
        return ""

    # ---- after a restart -------------------------------------------------------------------------

    async def restore_privacy(self) -> None:
        """A panic read from disk: offline and the panic flag again, before anything starts."""
        if not (self._restored and self._panic) or self._privacy is None:
            return
        # The engaged switch already blocks, so the boot goes on when a step fails.
        await self._panic_step(self._privacy.set_panic(True, by="system"))
        await self._panic_step(self._privacy.set_mode(PrivacyMode.OFFLINE, by="system"))

    async def reassert(self) -> None:
        """Fire the engaged stop again for listeners and hooks that did not exist when it did."""
        if not self._engaged:
            return
        task = asyncio.get_running_loop().create_task(self._reassert_now())
        self._running.add(task)
        task.add_done_callback(self._running.discard)
        await asyncio.shield(task)

    async def _reassert_now(self) -> None:
        self._keep()
        # A panic read from disk was acted on when it was pressed: nobody has to do that again.
        panic = self._panic and not self._restored
        _FOR_PANIC.set(panic)
        try:
            await publish(
                self._bus,
                E.SECURITY_KILL_SWITCH,
                _kill_event(self._origin, self._reason, panic=panic),
            )
            if self._panic:
                await publish(
                    self._bus,
                    E.SECURITY_PANIC,
                    {"by": self._origin, "reason": self._reason, "hide_pet": True},
                )
        except Exception:  # noqa: BLE001 - the switch is engaged either way
            log.exception("security.kill_switch_publish_error")
        hooks = await self._run_hooks()
        self._audit.append(
            actor="system",
            action="kill_switch.reassert",
            details={"origin": self._origin, **{f"hook.{k}": v for k, v in hooks.items()}},
        )
        log.warning(
            "security.kill_switch_still_engaged",
            by=self._origin,
            how="Resume (Fortsetzen) in the dashboard or tray menu, or nox resume",
        )

    async def _run_hooks(self) -> dict[str, str]:
        names = list(self._hooks)
        results = await asyncio.gather(
            *(self._run_hook(n, self._hooks[n]) for n in names), return_exceptions=True
        )
        out: dict[str, str] = {}
        for name, result in zip(names, results, strict=True):
            out[name] = result if isinstance(result, str) else f"error:{type(result).__name__}"
        return out

    async def _run_hook(self, name: str, hook: StopHook) -> str:
        """`hook` within its budget. The switch never waits for more than that and a short
        clean-up: a hook that hangs while it is being cancelled goes on by itself."""
        run = asyncio.get_running_loop().create_task(self._run_within_budget(name, hook))
        self._hook_runs.add(run)
        run.add_done_callback(self._hook_runs.discard)
        done, _pending = await asyncio.wait({run}, timeout=self._hook_timeout + HOOK_CLEANUP_S)
        if done:
            return run.result()
        log.warning("security.stop_hook_stuck", hook=name)
        return "timeout"

    async def _run_within_budget(self, name: str, hook: StopHook) -> str:
        try:
            async with asyncio.timeout(self._hook_timeout) as budget:
                await hook()
        except TimeoutError:
            log.warning("security.stop_hook_timeout", hook=name, timeout_s=self._hook_timeout)
            return "timeout"
        except Exception as exc:  # noqa: BLE001 - one failing hook must not stop the others
            log.warning("security.stop_hook_failed", hook=name, error=type(exc).__name__)
            return f"error:{type(exc).__name__}"
        # A hook that swallows its cancellation returns as if it had finished.
        return "timeout" if budget.expired() else "ok"

    async def resume(self, *, pin_ok: bool, by: str = "user", since: int | None = None) -> bool:
        """Leave safe mode.

        The PIN is required only after a security-path kill; otherwise the explicit request is the
        authorisation. Both outcomes are audited with the origin and the security-path flag.

        A stop wins over a resume: False, and nothing released, when one arrived since `stops` was
        `since` (by default: since this call began).
        """
        seen = self._stops if since is None else since
        if self._stops != seen:
            log.warning("security.resume_overtaken_by_stop", by=by)
            return False
        if not self._engaged:
            return True
        security_path = self._security_path
        origin = self._origin
        if security_path and not pin_ok:
            self._audit.append(
                actor=by,
                action="kill_switch.resume",
                target="",
                decision="deny",
                result="denied",
                details={
                    "reason": "pin not verified after a security-path kill",
                    "security_path": "true",
                    "origin": origin,
                },
            )
            log.warning("security.resume_denied", by=by, origin=origin)
            return False
        stopping = {t for t in self._running if t is not asyncio.current_task()}
        if stopping:
            # A stop still running would otherwise end workers, or set the panic flag, after
            # Nox has said that it resumed.
            _, unfinished = await asyncio.wait(stopping, timeout=RESUME_WAIT_S)
            if unfinished or self._stops != seen:
                log.warning("security.resume_overtaken_by_stop", by=by)
                return False
            if not self._engaged:
                return True  # another resume finished first
        if self._state is not None:
            # In the log before the file says so. Waiting happens off the event loop, and Nox stays
            # stopped meanwhile.
            self._state.log_release(by)
            await asyncio.to_thread(self._state.settle)
            if self._stops != seen:
                log.warning("security.resume_overtaken_by_stop", by=by)
                return False
            if not self._engaged:
                return True  # another resume finished first
        # No await from the check above to the written file, so no stop can come in between.
        self._engaged = False
        self._engaged_at = None
        self._origin = ""
        self._reason = ""
        self._security_path = False
        self._panic = False
        self._restored = False
        if self._state is not None:
            try:
                self._state.write_release()
            except Exception as exc:  # noqa: BLE001 - at worst stopped again after a restart
                log.error("security.kill_state_not_released", error=type(exc).__name__)
        try:
            if self._privacy is not None:
                await self._privacy.set_panic(False, by=by)
        except Exception:  # noqa: BLE001
            log.exception("security.resume_privacy_error")
        self._audit.append(
            actor=by,
            action="kill_switch.resume",
            target="",
            details={"security_path": str(security_path).lower(), "origin": origin},
        )
        log.info("security.kill_switch_resumed", by=by, origin=origin, security_path=security_path)
        for hook_name, hook in list(self._resume_hooks.items()):
            if self._stops != seen:
                break  # stopped again: nothing may start
            try:
                await asyncio.wait_for(hook(), 2.0)
            except Exception as exc:  # noqa: BLE001 - one hook must not keep Nox stopped
                log.warning("security.resume_hook_failed", hook=hook_name, error=type(exc).__name__)
        return self._stops == seen

    async def panic(self, *, by: str = "user", reason: str = "panic") -> KillReport:
        return await self._outliving_the_caller(self._panic_now(by, reason))

    async def _panic_now(self, by: str, reason: str) -> KillReport:
        report = await self.engage(by, reason, security_path=True, panic=True)
        if self._privacy is not None:
            await self._panic_step(self._privacy.set_mode(PrivacyMode.OFFLINE, by="system"))
            await self._panic_step(self._privacy.set_panic(True, by=by))
        payload = {"by": by, "reason": reason, "hide_pet": True}
        await self._panic_step(publish(self._bus, E.SECURITY_PANIC, payload))
        self._audit.append(actor=by, action="panic.engage", target="", details={"reason": reason})
        return report

    async def _panic_step(self, step: Awaitable[Any]) -> None:
        """One failing or hanging step must not skip the next, and panic never raises."""
        task = asyncio.ensure_future(step)
        self._panic_steps.add(task)
        task.add_done_callback(self._panic_steps.discard)
        done, _ = await asyncio.wait({task}, timeout=self._hook_timeout + HOOK_CLEANUP_S)
        if not done or task.cancelled():
            log.error("security.panic_step_unfinished", cancelled=bool(done))
            return
        try:
            task.result()
        except Exception:  # noqa: BLE001
            log.exception("security.panic_error")


def _kill_event(by: str, reason: str, *, panic: bool) -> dict[str, Any]:
    """The payload of `security.kill_switch`; `panic` is named only when it is one."""
    event = KillSwitchPayload(by=by, reason=reason, panic=panic)
    return event.model_dump(mode="json", exclude=None if panic else {"panic"})


def _parsed(stamp: str) -> datetime | None:
    try:
        return datetime.fromisoformat(stamp)
    except ValueError:
        return None


class PanicModeService:
    """Implements `nox.security.model.PanicMode` on top of `KillSwitchService`."""

    def __init__(self, killswitch: KillSwitchService) -> None:
        self._killswitch = killswitch

    async def engage(self, *, by: str) -> None:
        await self._killswitch.panic(by=by)

    async def release(self, *, by: str, pin_ok: bool) -> None:
        await self._killswitch.resume(pin_ok=pin_ok, by=by)
