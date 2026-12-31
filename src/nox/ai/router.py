"""DefaultRouter: provider chain per role, privacy filter, health cache, fallbacks, events, budget.

Implements the ``Router`` contract of ``nox.ai.base`` and /,,. Budget (v0.1, in-memory; persistence
is v0.2): tokens are counted per day, role and locality. Background requests may not push the
*cloud* background share above ``ai.router.background_budget_share`` of today's cloud tokens; when
it is exceeded, cloud providers are skipped for background requests (local ones still run, marked
degraded) and the request is refused only if no local provider remains. Below
``budget_warmup_tokens`` cloud tokens the share is not enforced, so the first requests of the day
are never blocked.

A provider whose plan limit is used up (`ProviderLimitedError`) is not retried after a minute like
any other failure: it stays out of the chain until the limit resets, `providers()` says so with
`limited_until`, and ``ai.provider_limited`` is published once so the user is told - not on every
request that is answered by the next provider in the chain.

A streamed request has one time limit, `AiRequest.timeout_s`, and a model that hangs must not use
it up for the way around it: while another model follows, part of the time is kept for that one,
and a chat answer has to start within ``first_chunk_timeout_s``. The fixed rules are reached
whatever time is left. The privacy rule is asked before every attempt, so the way around never
leads to a cloud model that is not allowed. A model that has started a tool is not followed by
another, which would do the same thing again.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from datetime import UTC, date, datetime
from functools import partial
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, Field

from nox.ai._log import get_logger
from nox.ai.base import AiChunk, AiProvider, AiRequest, AiResponse, AiRole, ProviderInfo
from nox.ai.config import RouterConfig
from nox.ai.errors import (
    BudgetExceededError,
    CloudWithheldError,
    NoProviderAvailableError,
    NoProviderCause,
    ProviderError,
    ProviderLimitedError,
    ProviderTimeoutError,
)
from nox.ai.escalation import DECLINED_CLAUDE
from nox.ai.limits import ProviderLimit, describe_limit
from nox.ai.notices import CLOUD_CUTOFF_NOTICE
from nox.core.completion import run_to_completion
from nox.core.events import E, Event, EventBus, HealthStatus
from nox.util.aio import aclose

CLOUD_BLOCKING_MODES = frozenset({"private", "offline"})
#: The provider id of the always-available fixed answers (`nox.ai.providers.rules`): not a model.
RULES_PROVIDER_ID = "rules"
#: The most time kept back for the models after the one being asked, at most half of what is left.
FALLBACK_RESERVE_S = 20.0
#: How often a running cloud request asks whether it may still go on.
CLOUD_RECHECK_S = 0.25
log = get_logger(__name__)


@runtime_checkable
class _HasLastResponse(Protocol):
    def last_response(self, request_id: str) -> AiResponse | None: ...


@runtime_checkable
class _HasActiveLimit(Protocol):
    def active_limit(self) -> ProviderLimit | None: ...


@runtime_checkable
class _HasCloudGate(Protocol):
    """A provider whose own checks take time before it sends: it is given the live decision."""

    def set_cloud_gate(self, gate: Callable[[AiRequest], str]) -> None: ...


@runtime_checkable
class _TellsLimits(Protocol):
    """A provider that can meet its limit outside a routed request (a picture, a skill build)."""

    def set_limit_listener(self, listener: Callable[[ProviderLimit], None]) -> None: ...


class Decision(BaseModel):
    """One routing decision, kept for ``explain``."""

    request_id: str
    role: str
    privacy_mode: str
    chain: list[str]
    notes: list[str] = Field(default_factory=list)
    chosen: str | None = None
    degraded: bool = False
    degraded_reason: str = ""

    def render(self) -> str:
        head = (
            f"request {self.request_id} ({self.role}, privacy={self.privacy_mode}): "
            f"chain {' > '.join(self.chain) or '-'}"
        )
        lines = [head, *(f"  - {n}" for n in self.notes)]
        if self.chosen:
            suffix = f" (degraded: {self.degraded_reason})" if self.degraded else ""
            lines.append(f"  => {self.chosen}{suffix}")
        else:
            lines.append("  => no provider")
        return "\n".join(lines)


class _Usage(BaseModel):
    day: date
    by_role: dict[str, int] = Field(default_factory=dict)
    cloud_by_role: dict[str, int] = Field(default_factory=dict)

    def total(self) -> int:
        return sum(self.by_role.values())

    def cloud_total(self) -> int:
        return sum(self.cloud_by_role.values())


class DefaultRouter:
    """Router with health cache, privacy filter, fallbacks and budget share (module docstring)."""

    def __init__(
        self,
        providers: Sequence[AiProvider],
        bus: EventBus,
        config: RouterConfig | None = None,
        *,
        cloud_allowed: Callable[[], bool] | None = None,
        clock: Callable[[], float] = time.monotonic,
        today: Callable[[], date] = date.today,
        wall_clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        max_decisions: int = 100,
    ) -> None:
        self._providers: dict[str, AiProvider] = {p.info.id: p for p in providers}
        self._bus = bus
        self._cfg = config or RouterConfig()
        self._cloud_allowed = cloud_allowed or (lambda: True)
        for provider in providers:
            if not provider.info.local and isinstance(provider, _HasCloudGate):
                provider.set_cloud_gate(self._cloud_block_reason)
            if isinstance(provider, _TellsLimits):
                provider.set_limit_listener(partial(self._limit_met, provider))
        self._announcing: set[asyncio.Task[None]] = set()
        self._clock = clock
        self._today = today
        self._wall_clock = wall_clock
        self._health: dict[str, tuple[float, ProviderInfo]] = {}
        #: Providers whose plan limit is used up, until the reset.
        self._limits: dict[str, ProviderLimit] = {}
        #: Providers whose limit was announced and that have not answered since: a limit that
        #: ends and is met again at once (a retry that fails) is the same limit, said once.
        self._announced: set[str] = set()
        self._decisions: deque[Decision] = deque(maxlen=max_decisions)
        self._usage = _Usage(day=today())

    # -- public extras --------------------------------------------------------------------------

    @property
    def config(self) -> RouterConfig:
        return self._cfg

    def usage_today(self) -> dict[str, dict[str, int]]:
        """Token counts for today: ``{"all": {role: n}, "cloud": {role: n}}``."""
        self._roll_day()
        return {"all": dict(self._usage.by_role), "cloud": dict(self._usage.cloud_by_role)}

    def decisions(self) -> list[Decision]:
        return list(self._decisions)

    def limits(self) -> dict[str, ProviderLimit]:
        """The providers whose plan limit is used up right now, by provider id."""
        return {pid: limit for pid in list(self._limits) if (limit := self._active_limit(pid))}

    # -- Router contract ------------------------------------------------------------------------

    async def providers(self) -> list[ProviderInfo]:
        infos = []
        for provider in self._providers.values():
            infos.append(await self._probe(provider))
        return infos

    def explain(self, request_id: str) -> str:
        for decision in reversed(self._decisions):
            if decision.request_id == request_id:
                return decision.render()
        return f"request {request_id}: no routing decision recorded"

    async def complete(self, request: AiRequest) -> AiResponse:
        candidates, decision = await self._select(request)
        timeout_s = request.timeout_s
        last_error: Exception | None = None
        withheld = ""
        for index, provider in enumerate(candidates):
            pid = provider.info.id
            if reason := self._cloud_withheld(provider, request):
                decision.notes.append(f"{pid}: skipped ({reason})")
                withheld = reason
                continue
            await self._emit_started(request, pid)
            try:
                asked = self._with_cloud_reason(request, provider)
                response = await self._while_allowed(
                    provider, request, partial(provider.complete, asked), timeout_s
                )
            except (asyncio.CancelledError, KeyboardInterrupt):
                raise
            except CloudWithheldError as exc:  # not its failure: it stays in the chain
                withheld = exc.reason
                decision.notes.append(f"{pid}: skipped ({withheld})")
                await self._emit_failed(request, pid, withheld, candidates[index + 1 :], decision)
                continue
            except Exception as exc:  # noqa: BLE001 - every provider failure must fall through
                last_error = self._as_error(exc, pid, timeout_s)
                await self._note_failure(provider, last_error, candidates[index + 1 :])
                await self._emit_failed(
                    request, pid, str(last_error), candidates[index + 1 :], decision
                )
                continue
            response = self._finalize(response, decision, index, candidates)
            self._account(request.role, provider, response)
            await self._adopt_limit(provider, candidates[index + 1 :])
            await self._emit_ready(response)
            return response
        decision.notes.append("all candidates failed")
        self._decisions.append(decision)
        raise self._exhausted(last_error, withheld)

    async def stream(self, request: AiRequest) -> AsyncIterator[AiChunk]:
        candidates, decision = await self._select(request)
        deadline = self._clock() + request.timeout_s
        last_error: Exception | None = None
        withheld = ""
        for index, provider in enumerate(candidates):
            pid = provider.info.id
            if reason := self._cloud_withheld(provider, request):
                decision.notes.append(f"{pid}: skipped ({reason})")
                withheld = reason
                continue
            fixed = pid == RULES_PROVIDER_ID  # answers at once, so it needs no time limit
            left = deadline - self._clock()
            if left <= 0 and not fixed:
                decision.notes.append(f"{pid}: skipped (no time left)")  # not its failure
                continue
            await self._emit_started(request, pid)
            parts: list[str] = []
            started = time.perf_counter()
            yielded = False
            answering = False
            first_limit = self._first_chunk_limit(request, provider, candidates[index + 1 :], left)
            first_by = self._clock() + first_limit
            iterator = provider.stream(self._with_cloud_reason(request, provider)).__aiter__()
            try:
                while True:
                    limit = request.timeout_s if answering else first_limit
                    remaining = (deadline if answering else first_by) - self._clock()
                    if remaining <= 0 and not fixed:
                        raise ProviderTimeoutError(pid, f"timeout after {limit:.0f}s")
                    try:
                        chunk = await self._while_allowed(
                            provider, request, iterator.__anext__, None if fixed else remaining
                        )
                    except StopAsyncIteration:
                        break
                    except TimeoutError as exc:
                        if isinstance(exc, ProviderError):
                            raise
                        raise ProviderTimeoutError(pid, f"timeout after {limit:.0f}s") from exc
                    answering = True
                    if chunk.delta:
                        parts.append(chunk.delta)
                    if chunk.delta or chunk.tool_activity or chunk.tool_calls:
                        yielded = True
                    await self._emit_chunk(request, pid, chunk)
                    if chunk.done:
                        yield chunk
                        break
                    yield chunk
            except (asyncio.CancelledError, KeyboardInterrupt):
                await run_to_completion(self._give_up(iterator, request, pid))
                raise
            except CloudWithheldError as exc:  # see complete()
                await _aclose(iterator)
                withheld = exc.reason
                if not yielded:
                    decision.notes.append(f"{pid}: skipped ({withheld})")
                    await self._emit_failed(
                        request, pid, withheld, candidates[index + 1 :], decision
                    )
                    continue
                # Under a running answer: it ends here, and no other model starts a second one.
                decision.notes.append(f"{pid}: stopped ({withheld})")
                language = request.metadata.get("language", "de")[:2]
                notice = CLOUD_CUTOFF_NOTICE.get(language, CLOUD_CUTOFF_NOTICE["en"])
                parts.append(notice)
                chunk = AiChunk(request_id=request.request_id, delta=notice, done=True)
                await self._emit_chunk(request, pid, chunk)
                yield chunk
            except Exception as exc:  # noqa: BLE001 - see complete()
                await _aclose(iterator)
                last_error = self._as_error(exc, pid, request.timeout_s)
                fallback_ok = not yielded
                # The providers after this one - never the one that just failed, and none at all
                # once chunks have already been delivered.
                remaining_chain = candidates[index + 1 :] if fallback_ok else []
                await self._note_failure(provider, last_error, candidates[index + 1 :])
                await self._emit_failed(request, pid, str(last_error), remaining_chain, decision)
                if not fallback_ok:
                    decision.notes.append(f"{pid}: failed after streaming started, no fallback")
                    self._decisions.append(decision)
                    raise self._exhausted(last_error) from exc
                continue
            response = self._usage_after_stream(provider, request, parts, started)
            response = self._finalize(response, decision, index, candidates)
            self._account(request.role, provider, response)
            await self._adopt_limit(provider, candidates[index + 1 :])
            await self._emit_ready(response)
            return
        decision.notes.append("all candidates failed")
        self._decisions.append(decision)
        raise self._exhausted(last_error, withheld)

    def _first_chunk_limit(
        self,
        request: AiRequest,
        provider: AiProvider,
        later: Sequence[AiProvider],
        left: float,
    ) -> float:
        """How long `provider` may take to start (module docstring). The last local model keeps
        all the time there is: it may be loading, and nothing better follows it."""
        models_follow = any(
            other.info.id != RULES_PROVIDER_ID and not self._cloud_withheld(other, request)
            for other in later
        )
        limit = left - min(left / 2, FALLBACK_RESERVE_S) if models_follow else left
        if request.role is AiRole.CHAT and (models_follow or not provider.info.local):
            limit = min(limit, self._cfg.first_chunk_timeout_s)
        return limit

    # -- selection ------------------------------------------------------------------------------

    async def _select(self, request: AiRequest) -> tuple[list[AiProvider], Decision]:
        chain = self._cfg.chain_for(request.role)
        decision = Decision(
            request_id=request.request_id,
            role=request.role.value,
            privacy_mode=request.privacy_mode,
            chain=chain,
        )
        cloud_blocked_reason = self._cloud_block_reason(request)
        budget_blocked = self._budget_block_reason(request)
        candidates: list[AiProvider] = []
        for pid in chain:
            provider = self._providers.get(pid)
            if provider is None:
                decision.notes.append(f"{pid}: skipped (not configured)")
                continue
            info = provider.info
            if request.role not in info.roles:
                decision.notes.append(f"{pid}: skipped (role {request.role.value} not supported)")
                continue
            if not info.local and cloud_blocked_reason:
                decision.notes.append(f"{pid}: skipped ({cloud_blocked_reason})")
                continue
            if not info.local and budget_blocked:
                decision.notes.append(f"{pid}: skipped ({budget_blocked})")
                continue
            health = await self._probe(provider)
            if health.status is HealthStatus.UNAVAILABLE:
                decision.notes.append(f"{pid}: skipped (unavailable: {health.reason})")
                continue
            candidates.append(provider)
        if not candidates:
            self._decisions.append(decision)
            error = budget_blocked or cloud_blocked_reason or "no provider available"
            await self._bus.publish(
                Event(
                    name=E.AI_REQUEST_FAILED,
                    payload={
                        "request_id": request.request_id,
                        "provider": "router",
                        "error": error,
                        "fallback_to": None,
                    },
                    corr=request.request_id,
                    source="ai.router",
                )
            )
            if budget_blocked and request.role is AiRole.BACKGROUND:
                raise BudgetExceededError(budget_blocked)
            raise self._none_selected(chain, error, cloud_blocked_reason, budget_blocked)
        return candidates, decision

    def _none_selected(
        self, chain: Sequence[str], error: str, cloud_blocked: str, budget_blocked: str
    ) -> NoProviderAvailableError:
        """The error for a request whose chain had no usable provider, with the reason a user
        can act on: a limit that is used up, a privacy mode, a spent budget, or just nothing."""
        if cloud_blocked:  # the privacy mode is the reason the user can act on first
            return NoProviderAvailableError(error, cause=NoProviderCause.PRIVACY)
        limit = next((lim for pid in chain if (lim := self._active_limit(pid))), None)
        if limit is not None:
            return NoProviderAvailableError(error, cause=NoProviderCause.LIMIT, limit=limit)
        if budget_blocked:
            return NoProviderAvailableError(error, cause=NoProviderCause.BUDGET)
        return NoProviderAvailableError(error)

    @staticmethod
    def _exhausted(last_error: Exception | None, withheld: str = "") -> NoProviderAvailableError:
        """The error once every candidate failed or was withheld; `last_error` tells the user's
        reason, and a cloud provider kept back by the privacy mode names that first."""
        if withheld:
            return NoProviderAvailableError(withheld, cause=NoProviderCause.PRIVACY)
        message = str(last_error) if last_error else "chain exhausted"
        if isinstance(last_error, ProviderLimitedError):
            return NoProviderAvailableError(
                message, cause=NoProviderCause.LIMIT, limit=last_error.limit
            )
        if isinstance(last_error, ProviderTimeoutError):
            return NoProviderAvailableError(message, cause=NoProviderCause.TIMEOUT)
        return NoProviderAvailableError(message, cause=NoProviderCause.FAILED)

    async def _while_allowed[T](
        self,
        provider: AiProvider,
        request: AiRequest,
        step: Callable[[], Awaitable[T]],
        timeout_s: float | None,
    ) -> T:
        """Await `step()` within `timeout_s`. A cloud provider's step is given up as soon as the
        provider may no longer be asked (`CloudWithheldError`): a privacy switch ends what is
        already running, too."""
        if provider.info.local:
            return await asyncio.wait_for(step(), timeout_s)
        pid = provider.info.id
        if reason := self._cloud_block_reason(request):  # switched while nothing was awaited
            raise CloudWithheldError(pid, reason)
        lost = ""
        try:
            # In this task, not a new one per chunk: the provider's generator stays where it is.
            async with asyncio.timeout(None) as scope:

                async def watch() -> None:
                    nonlocal lost
                    # The gate is a function, not an event: there is nothing to await.
                    while not (lost := self._cloud_block_reason(request)):  # noqa: ASYNC110
                        await asyncio.sleep(CLOUD_RECHECK_S)
                    scope.reschedule(asyncio.get_running_loop().time())

                watcher = asyncio.create_task(watch())
                try:
                    return await asyncio.wait_for(step(), timeout_s)
                finally:
                    watcher.cancel()
        except TimeoutError:
            if not lost:
                raise  # the step's own time limit
            raise CloudWithheldError(pid, lost) from None

    def _cloud_withheld(self, provider: AiProvider, request: AiRequest) -> str:
        """Why `provider` may not be asked right now, "" when it may. Asked before every attempt,
        not only when the candidates are chosen: a privacy switch that comes on while a request
        is running must not let the fallback reach a cloud provider."""
        return "" if provider.info.local else self._cloud_block_reason(request)

    def _with_cloud_reason(self, request: AiRequest, provider: AiProvider) -> AiRequest:
        """`request` with why it goes to a cloud provider, for the cloud log: the escalation that
        asked for it, a local model that could not answer, or the configured order."""
        if provider.info.local:
            return request
        chain = self._cfg.chain_for(request.role)
        before = chain[: chain.index(provider.info.id)] if provider.info.id in chain else []
        local_before = any(
            (other := self._providers.get(pid)) is not None
            and other.info.local
            and pid != RULES_PROVIDER_ID
            for pid in before
        )
        why = request.metadata.get("escalation", "").split(" ")[0]
        why = why or ("local_unavailable" if local_before else "configured_first")
        metadata = {**request.metadata, "cloud_reason": f"{request.role.value}:{why}"}
        return request.model_copy(update={"metadata": metadata})

    def _cloud_block_reason(self, request: AiRequest) -> str:
        if request.metadata.get("escalation") == DECLINED_CLAUDE:
            return "cloud declined: you asked to leave Claude out"
        if request.privacy_mode in CLOUD_BLOCKING_MODES:
            return f"cloud blocked by privacy mode {request.privacy_mode}"
        if not self._cloud_allowed():
            return "cloud blocked by profile"
        return ""

    def _budget_block_reason(self, request: AiRequest) -> str:
        if request.role is not AiRole.BACKGROUND:
            return ""
        self._roll_day()
        cloud_total = self._usage.cloud_total()
        if cloud_total < self._cfg.budget_warmup_tokens:
            return ""
        share = self._usage.cloud_by_role.get(AiRole.BACKGROUND.value, 0) / cloud_total
        if share > self._cfg.background_budget_share:
            return (
                f"background cloud budget exhausted ({share:.0%} > "
                f"{self._cfg.background_budget_share:.0%})"
            )
        return ""

    async def _probe(self, provider: AiProvider) -> ProviderInfo:
        pid = provider.info.id
        limit = self._active_limit(pid)
        if limit is not None:
            # Out until the reset: not asked again, which would cost a process or a request.
            return provider.info.model_copy(
                update={
                    "status": HealthStatus.UNAVAILABLE,
                    "reason": describe_limit(limit),
                    "limited_until": limit.until,
                }
            )
        now = self._clock()
        cached = self._health.get(pid)
        if cached is not None and now - cached[0] < self._cfg.health_ttl_s:
            return cached[1]
        try:
            info = await provider.health()
        except (asyncio.CancelledError, KeyboardInterrupt):
            raise
        except Exception as exc:  # noqa: BLE001 - a broken health() must not break routing
            info = provider.info.model_copy(
                update={"status": HealthStatus.UNAVAILABLE, "reason": f"health failed: {exc}"}
            )
        previous = cached[1].status if cached else None
        self._health[pid] = (now, info)
        if previous is not None and previous != info.status:
            log.info("ai.provider_health", provider=pid, status=info.status, reason=info.reason)
        return info

    def _active_limit(self, pid: str) -> ProviderLimit | None:
        """The provider's limit if it still holds; one that has reset is forgotten, and the
        provider's health is asked again at the next probe."""
        limit = self._limits.get(pid)
        if limit is None or limit.active(self._wall_clock()):
            return limit
        del self._limits[pid]
        self._health.pop(pid, None)
        log.info("ai.provider_limit_over", provider=pid, kind=limit.kind)
        return None

    async def _note_failure(
        self, provider: AiProvider, error: Exception, remaining: Sequence[AiProvider]
    ) -> None:
        """Keep a failed provider out of the chain: for a minute, or until a plan limit resets."""
        if isinstance(error, ProviderLimitedError):
            await self._mark_limited(provider, error.limit, remaining)
        else:
            self._mark_unavailable(provider, str(error))

    async def _adopt_limit(self, provider: AiProvider, remaining: Sequence[AiProvider]) -> None:
        """A request that was answered can still have run into the limit on its way out (an answer
        cut short by it): the provider knows, and the router keeps it out from now on. One that
        answered cleanly has no limit any more, and a later one is announced again."""
        pid = provider.info.id
        limit = provider.active_limit() if isinstance(provider, _HasActiveLimit) else None
        if limit is None:
            self._announced.discard(pid)  # it answered: a later limit is a new one
        elif pid not in self._limits:
            await self._mark_limited(provider, limit, remaining)

    def _limit_met(self, provider: AiProvider, limit: ProviderLimit) -> None:
        others = [
            other
            for pid in self._cfg.chain_for(AiRole.CHAT)
            if pid != provider.info.id and (other := self._providers.get(pid)) is not None
        ]
        task = asyncio.ensure_future(self._mark_limited(provider, limit, others))
        self._announcing.add(task)
        task.add_done_callback(self._announcing.discard)

    async def _mark_limited(
        self, provider: AiProvider, limit: ProviderLimit, remaining: Sequence[AiProvider]
    ) -> None:
        """Lock the provider until `limit.until` and say so once: a request that meets the same
        limit again (a second turn already under way) does not announce it twice."""
        pid = provider.info.id
        self._limits[pid] = limit
        self._health.pop(pid, None)
        if pid in self._announced:
            return
        self._announced.add(pid)
        log.warning(
            "ai.provider_limited", provider=pid, kind=limit.kind, until=limit.until.isoformat()
        )
        await self._bus.publish(
            Event(
                name=E.AI_PROVIDER_LIMITED,
                payload={
                    "provider": pid,
                    "kind": limit.kind,
                    "until": limit.until.isoformat(),
                    "estimated": limit.estimated,
                    "fallback": _fallback_kind(remaining),
                },
                source="ai.router",
            )
        )

    def _mark_unavailable(self, provider: AiProvider, reason: str) -> None:
        pid = provider.info.id
        info = provider.info.model_copy(
            update={"status": HealthStatus.UNAVAILABLE, "reason": reason[:200]}
        )
        self._health[pid] = (self._clock(), info)

    # -- bookkeeping ----------------------------------------------------------------------------

    def _finalize(
        self, response: AiResponse, decision: Decision, index: int, candidates: Sequence[AiProvider]
    ) -> AiResponse:
        first = decision.chain[0] if decision.chain else candidates[0].info.id
        degraded = response.degraded
        reason = response.degraded_reason
        chosen = candidates[index].info.id
        if chosen != first:
            degraded = True
            fallback = f"fallback:{first}->{chosen}"
            reason = f"{fallback};{reason}" if reason else fallback
        decision.chosen = chosen
        decision.degraded = degraded
        decision.degraded_reason = reason
        self._decisions.append(decision)
        return response.model_copy(update={"degraded": degraded, "degraded_reason": reason})

    def _usage_after_stream(
        self, provider: AiProvider, request: AiRequest, parts: list[str], started: float
    ) -> AiResponse:
        recorded = (
            provider.last_response(request.request_id)
            if isinstance(provider, _HasLastResponse)
            else None
        )
        text = "".join(parts)
        if recorded is not None:
            return recorded.model_copy(update={"text": recorded.text or text})
        return AiResponse(
            request_id=request.request_id,
            provider=provider.info.id,
            text=text,
            latency_ms=int((time.perf_counter() - started) * 1000),
        )

    def _roll_day(self) -> None:
        today = self._today()
        if self._usage.day != today:
            self._usage = _Usage(day=today)

    def _account(self, role: AiRole, provider: AiProvider, response: AiResponse) -> None:
        self._roll_day()
        tokens = (response.tokens_in or 0) + (response.tokens_out or 0)
        if tokens == 0:
            tokens = max(1, len(response.text) // 4)
        key = role.value
        self._usage.by_role[key] = self._usage.by_role.get(key, 0) + tokens
        if not provider.info.local:
            self._usage.cloud_by_role[key] = self._usage.cloud_by_role.get(key, 0) + tokens

    @staticmethod
    def _as_error(exc: Exception, pid: str, timeout_s: float) -> Exception:
        if isinstance(exc, TimeoutError) and not isinstance(exc, ProviderError):
            return ProviderTimeoutError(pid, f"timeout after {timeout_s:.0f}s")
        return exc

    # -- events ---------------------------------------------------------------------------------

    async def _emit_started(self, request: AiRequest, pid: str) -> None:
        await self._bus.publish(
            Event(
                name=E.AI_REQUEST_STARTED,
                payload={
                    "request_id": request.request_id,
                    "provider": pid,
                    "role": request.role.value,
                    "mode": request.mode,
                },
                corr=request.request_id,
                source="ai.router",
            )
        )

    async def _give_up(
        self, iterator: AsyncIterator[AiChunk], request: AiRequest, pid: str
    ) -> None:
        """Let go of a cancelled request: close its stream, then say that nothing follows."""
        await _aclose(iterator)
        await self._emit_cancelled(request, pid)

    async def _emit_cancelled(self, request: AiRequest, pid: str) -> None:
        """No answer and no failure follows a given-up request: whoever shows "thinking" stops."""
        await self._bus.publish(
            Event(
                name=E.AI_REQUEST_CANCELLED,
                payload={"request_id": request.request_id, "provider": pid},
                corr=request.request_id,
                source="ai.router",
            )
        )

    async def _emit_chunk(self, request: AiRequest, pid: str, chunk: AiChunk) -> None:
        await self._bus.publish(
            Event(
                name=E.AI_RESPONSE_CHUNK,
                payload={
                    "request_id": request.request_id,
                    "provider": pid,
                    "delta": chunk.delta,
                    "done": chunk.done,
                },
                corr=request.request_id,
                source="ai.router",
            )
        )

    async def _emit_ready(self, response: AiResponse) -> None:
        await self._bus.publish(
            Event(
                name=E.AI_RESPONSE_READY,
                payload=response.model_dump(mode="json"),
                corr=response.request_id,
                source="ai.router",
            )
        )

    async def _emit_failed(
        self,
        request: AiRequest,
        pid: str,
        error: str,
        remaining: Sequence[AiProvider],
        decision: Decision,
    ) -> None:
        """`remaining` is the chain *after* the failed provider; its head is the fallback."""
        fallback_to = remaining[0].info.id if remaining else None
        decision.notes.append(f"{pid}: failed ({error[:120]})")
        await self._bus.publish(
            Event(
                name=E.AI_REQUEST_FAILED,
                payload={
                    "request_id": request.request_id,
                    "provider": pid,
                    "error": error,
                    "fallback_to": fallback_to,
                },
                corr=request.request_id,
                source="ai.router",
            )
        )
        if fallback_to is not None:
            await self._bus.publish(
                Event(
                    name=E.AI_PROVIDER_CHANGED,
                    payload={
                        "request_id": request.request_id,
                        "previous": pid,
                        "current": fallback_to,
                        "reason": error,
                    },
                    corr=request.request_id,
                    source="ai.router",
                )
            )


def _fallback_kind(remaining: Sequence[AiProvider]) -> str:
    """What answers while a provider is out: a local model, only the fixed rules, or nothing."""
    infos = [provider.info for provider in remaining]
    if any(info.local and info.id != RULES_PROVIDER_ID for info in infos):
        return "local"
    return "rules" if any(info.id == RULES_PROVIDER_ID for info in infos) else "none"


async def _aclose(iterator: AsyncIterator[AiChunk]) -> None:
    """Close an abandoned provider stream without masking the error that abandoned it."""
    try:
        await aclose(iterator)
    except Exception:  # noqa: BLE001 - closing a broken generator must not mask the error
        log.debug("ai.router.aclose_failed")
