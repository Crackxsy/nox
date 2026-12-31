"""Building the language-model providers and the router in front of them.

Every provider that speaks HTTP is constructed with a client factory from the egress guard, so
there is exactly one way out of this process and the privacy mode decides whether even the local
model server is reachable.

`ProviderCard` answers the dashboard's provider card. The live probe gets a short budget, and
whatever it does not deliver in time is answered from the health service's last observation of the
very same providers. A card that says "checked a moment ago" is honest; a card that says nothing
because a slow probe outran the UI's request timeout is not.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import httpx

from nox.ai.base import AiProvider, ProviderInfo
from nox.ai.billing import CostKind
from nox.ai.cloudlog import CloudCall, CloudRecorder, record_call
from nox.ai.config import AiConfig
from nox.ai.providers.claude_code import ClaudeCodeProvider
from nox.ai.providers.ollama import OllamaProvider
from nox.ai.providers.rules import RulesProvider
from nox.ai.router import DefaultRouter
from nox.core.events import E, Event, EventBus
from nox.core.logging import get_logger
from nox.security.egress import EgressGuard

log = get_logger(__name__)

__all__ = [
    "PROVIDERS_PROBE_BUDGET_S",
    "ProviderCard",
    "build_providers",
    "build_router",
    "free_gpu_for_games",
    "record_coding_sessions",
]

#: Budget for the live provider probe behind `ai.providers`, chosen well below the UI clients'
#: 10 s request timeout. A slower probe is answered from health instead.
PROVIDERS_PROBE_BUDGET_S = 3.0

#: The provider clients' own timeouts: a connection that has not succeeded in 5 s will not, and a
#: request that has not answered in 10 s is past what a chat turn can wait for.
_HTTP_TIMEOUT = httpx.Timeout(10.0, connect=5.0)


def build_providers(
    ai_config: AiConfig,
    *,
    egress: EgressGuard,
    status_source: Callable[[], Mapping[str, Any]],
    claude_workdir: Path | None = None,
    recorder: CloudRecorder | None = None,
) -> list[AiProvider]:
    """The provider chain, in fallback order, each with its network access already guarded."""
    return [
        RulesProvider(status_source=lambda: dict(status_source())),
        OllamaProvider(
            ai_config.providers.ollama,
            client_factory=lambda: egress.client(timeout=_HTTP_TIMEOUT),
        ),
        ClaudeCodeProvider(
            ai_config.providers.claude_code, workdir=claude_workdir, recorder=recorder
        ),
    ]


def build_router(
    providers: list[AiProvider],
    ai_config: AiConfig,
    *,
    bus: EventBus,
    cloud_allowed: Callable[[], bool],
) -> DefaultRouter:
    return DefaultRouter(providers, bus, ai_config.router, cloud_allowed=cloud_allowed)


def free_gpu_for_games(bus: EventBus, providers: list[AiProvider]) -> None:
    """Tell the local model when a watched game (`sensors.game.process_names`) starts and ends."""
    local = [p for p in providers if isinstance(p, OllamaProvider)]

    async def started(event: Event) -> None:
        for provider in local:
            provider.game_started(str(event.payload.get("process", "")))

    async def ended(event: Event) -> None:
        for provider in local:
            provider.game_ended(str(event.payload.get("process", "")))

    # The game plugin's own detection too: the mode may stay "work" while the game runs, and
    # `gpu_allowed_modes` must not hand it the graphics memory then.
    async def detected(event: Event) -> None:
        for provider in local:
            provider.game_started(str(event.payload.get("game", "")))

    async def over(event: Event) -> None:
        for provider in local:
            provider.game_ended(str(event.payload.get("game", "")))

    # A stopped game plugin never says `game.ended`; the process sensor still holds its own.
    async def plugin_gone(event: Event) -> None:
        if event.payload.get("plugin_id") == "rl":
            for provider in local:
                provider.game_ended("rocket_league")

    bus.subscribe(E.PLUGIN_STOPPED, plugin_gone)
    bus.subscribe(E.PLUGIN_FAILED, plugin_gone)
    bus.subscribe(E.SENSOR_PROCESS_STARTED, started)
    bus.subscribe(E.SENSOR_PROCESS_ENDED, ended)
    bus.subscribe(E.GAME_DETECTED, detected)
    bus.subscribe(E.GAME_ENDED, over)


def record_coding_sessions(
    bus: EventBus,
    recorder: CloudRecorder,
    *,
    on_billed: Callable[[CostKind, float | None], None] | None = None,
) -> None:
    """Coding sessions run in the plugin's own process, which cannot write the audit log: their
    start and end events are the cloud record. `on_billed` hears of a session the plugin ended for
    its cost, so that no other way to Claude starts either."""
    open_sessions: set[str] = set()

    async def started(event: Event) -> None:
        open_sessions.add(str(event.payload.get("session_id", "")))
        record_call(
            recorder,
            CloudCall("coding_session_start", "coding", CostKind.SUBSCRIPTION, outcome="ok"),
        )

    async def ended(event: Event) -> None:
        data = event.payload
        session_id = str(data.get("session_id", ""))
        if session_id not in open_sessions:
            return
        open_sessions.discard(session_id)
        outcome = str(data.get("outcome", "error"))
        try:
            cost = CostKind(data.get("cost") or CostKind.SUBSCRIPTION)
        except ValueError:
            cost = CostKind.UNKNOWN
        if on_billed is not None and cost in (CostKind.EXTRA_USAGE, CostKind.API):
            on_billed(cost, data.get("limit_resets_at") or None)
        record_call(
            recorder,
            CloudCall(
                "coding_session",
                str(data.get("model", "") or "coding"),
                cost,
                chars_in=int(data.get("chars_in", 0) or 0),
                chars_out=int(data.get("chars_out", 0) or 0),
                input_units=data.get("input_units"),
                output_units=data.get("output_units"),
                outcome={"ended": "ok", "cancelled": "cancelled"}.get(outcome, "error"),
            ),
        )

    bus.subscribe(E.CODING_SESSION_STARTED, started)
    bus.subscribe(E.CODING_SESSION_ENDED, ended)
    bus.subscribe(E.CODING_SESSION_FAILED, ended)


class ProviderCard:
    """Answers `ai.providers` from a live probe, falling back to the last health observation."""

    def __init__(
        self,
        providers: list[AiProvider],
        *,
        probe: Callable[[], Any],
        health_entry: Callable[[str], Any],
        budget_s: float = PROVIDERS_PROBE_BUDGET_S,
    ) -> None:
        self._providers = providers
        self._probe = probe
        self._health_entry = health_entry
        self._budget_s = budget_s
        self._running: asyncio.Task[list[ProviderInfo]] | None = None

    async def read(self) -> list[dict[str, Any]]:
        infos = await self._infos()
        return [info.model_dump(mode="json") for info in infos]

    async def cancel(self) -> None:
        """Stop a probe that is still running, during shutdown."""
        task, self._running = self._running, None
        if task is not None and not task.done():
            task.cancel()

    async def _infos(self) -> list[ProviderInfo]:
        task = self._running
        if task is None or task.done():
            # Shielded and left running: a probe that misses the budget still finishes and fills
            # the router's health cache, so the next request is answered from live data.
            task = asyncio.ensure_future(self._probe())
            task.add_done_callback(_retrieve_exception)
            self._running = task
        try:
            return await asyncio.wait_for(asyncio.shield(task), self._budget_s)
        except TimeoutError:
            log.warning("ai.providers_probe_slow", budget_s=self._budget_s)
        except Exception as exc:  # noqa: BLE001 - a broken probe must still answer the UI
            log.warning("ai.providers_probe_failed", error=f"{type(exc).__name__}: {exc}")
        return [self._from_health(provider) for provider in self._providers]

    def _from_health(self, provider: AiProvider) -> ProviderInfo:
        """The provider's static info plus the last `ai.<id>` health result, or its own status."""
        entry = self._health_entry(f"ai.{provider.info.id}")
        if entry is None:
            return provider.info
        return provider.info.model_copy(update={"status": entry.status, "reason": entry.reason})


def _retrieve_exception(task: asyncio.Task[Any]) -> None:
    """Consume a background task's exception so asyncio does not report it as never retrieved."""
    if not task.cancelled():
        task.exception()
