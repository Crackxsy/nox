"""Wiring for the user's day: calendar feeds, reminders, their tools, requests and health check.

The two feed URLs live in the Windows Credential Manager (`nox/calendar/*`), never in a config
file: a private iCal address is a bearer credential for the whole calendar. Reminders fire
through `nox.proactive`, looked up lazily because `core.extensions` is only filled after every
extension has installed - and because a reminder set at 09:00 must still be spoken if the
proactive extension was restarted in between.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, cast

import httpx
from dateutil import tz

from nox.core.events import HealthStatus
from nox.core.health import Check
from nox.core.health_reasons import OK, note_detail
from nox.core.logging import get_logger
from nox.day.calendar import CalendarService, CalendarSource
from nox.day.ipc import register_day_ipc
from nox.day.reminders import ReminderRepository, ReminderRow, ReminderScheduler
from nox.day.snooze import SnoozeGate
from nox.day.tools import register_day_tools

log = get_logger(__name__)

#: Roles that show `proactive.notification` on a screen (the shell and the pet do not).
_NOTICE_VIEWERS = frozenset({"dashboard", "device"})

#: First retention run after boot, then the interval between runs.
_PURGE_DELAY_S = 60.0
_PURGE_INTERVAL_S = 6 * 3600.0

__all__ = ["CALENDAR_SECRETS", "DayRuntime", "GOOGLE_URL_SECRET", "SCHOOL_URL_SECRET", "install"]

GOOGLE_URL_SECRET = "nox/calendar/google_ics_url"  # noqa: S105 - a secret *name*, not a value
SCHOOL_URL_SECRET = "nox/calendar/school_ics_url"  # noqa: S105 - a secret *name*, not a value

#: The feeds a user can connect. Labels are what the dashboard and the model show.
SOURCES: tuple[CalendarSource, ...] = (
    CalendarSource("google", "Google Kalender", GOOGLE_URL_SECRET),
    CalendarSource("school", "Stundenplan", SCHOOL_URL_SECRET),
)
CALENDAR_SECRETS: tuple[str, ...] = tuple(source.secret for source in SOURCES)


class _SecurityLike(Protocol):
    secrets: Any
    egress: Any


class _Core(Protocol):
    """The subset of the core this module needs (structural, so a test needs no real core)."""

    config: Any
    db: Any
    security: _SecurityLike
    tool_registry: Any
    registry: Any
    extensions: Any
    health: Any


@dataclass
class DayRuntime:
    calendar: CalendarService
    reminders: ReminderRepository
    scheduler: ReminderScheduler
    purge: Callable[[], None]
    refresh_task: asyncio.Task[None] | None = None
    purge_task: asyncio.Task[None] | None = None

    async def stop(self) -> None:
        for task in (self.refresh_task, self.purge_task):
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        await self.calendar.aclose()
        await self.scheduler.stop()


def _local_now() -> datetime:
    """Now, in the machine's zone - `tzlocal()`, not today's fixed offset, so a reminder set in
    October for a date after the DST change lands on the hour the user said."""
    return datetime.now(tz.tzlocal())


def install(core: _Core) -> DayRuntime | None:
    cfg = core.config.day
    if not cfg.enabled:
        log.info("day.disabled")
        return None

    def read_secret(name: str) -> str | None:
        # An unavailable keyring raises through to `CalendarService`, which reports it on the feed
        # instead of pretending no calendar is connected.
        value = core.security.secrets.get(name)
        return None if value is None else str(value)

    def client_factory(**kwargs: Any) -> httpx.AsyncClient:
        """Every fetch goes through the core's egress guard, like every other outbound request."""
        return cast(httpx.AsyncClient, core.security.egress.client(**kwargs))

    calendar = CalendarService(
        list(SOURCES),
        secret=read_secret,
        client_factory=client_factory,
        refresh_s=cfg.refresh_minutes * 60.0,
        lookahead_days=cfg.lookahead_days,
        clock=_local_now,
        verify_stored=True,
    )
    repo = ReminderRepository(core.db)

    def on_screen() -> bool:
        hub = getattr(core, "hub", None)
        return hub is not None and any(c.role in _NOTICE_VIEWERS for c in hub.clients())

    def can_speak() -> bool:
        speaker = getattr(core, "speaker", None)
        policy = getattr(core, "speech_policy", None)
        if speaker is None or not speaker.ready or policy is None:
            return False
        return bool(policy.may_speak("proactive")[0])

    async def fire(reminder: ReminderRow) -> bool:
        proactive = core.extensions.get("proactive") if core.extensions else None
        text = f"{cfg.reminder_prefix} {reminder.text}".strip()
        if proactive is None:
            log.warning("day.reminder_unspoken", id=reminder.id, reason="proactive not installed")
            return False
        # A speaker without a worker returns as if it had spoken, so ask before and after.
        voice_before = can_speak()
        decision = await proactive.service.notify(
            "urgent", "reminder", text, context_key=f"reminder:{reminder.id}"
        )
        spoken = voice_before and "speech" in decision.channel and can_speak()
        return bool(decision.allowed and (spoken or on_screen()))

    def deliverable() -> bool:
        """Whether a reminder fired now would be heard or seen at all."""
        proactive = core.extensions.get("proactive") if core.extensions else None
        if proactive is None or not core.config.proactive.enabled:
            return False
        return can_speak() or on_screen()

    def purge() -> None:
        """Retention for old reminders and notices; neither has another caller."""
        repo.purge()
        proactive = core.extensions.get("proactive") if core.extensions else None
        if proactive is not None:
            proactive.service.purge_expired()

    async def purge_loop() -> None:
        await asyncio.sleep(_PURGE_DELAY_S)
        while True:
            try:
                purge()
            except Exception as exc:  # noqa: BLE001 - retried at the next interval
                log.warning("day.purge_failed", error=type(exc).__name__)
            await asyncio.sleep(_PURGE_INTERVAL_S)

    scheduler = ReminderScheduler(
        repo,
        fire=fire,
        poll_s=cfg.reminder_poll_s,
        deliverable=deliverable,
        on_screen=on_screen,
    )
    register_day_tools(core.tool_registry, calendar=calendar, reminders=repo, clock=_local_now)
    register_day_ipc(core.registry, calendar=calendar, reminders=repo, clock=_local_now)
    gates = getattr(getattr(core, "orchestrator", None), "command_gates", None)
    if gates is not None:
        gates.append(SnoozeGate(repo, clock=_local_now))

    runtime = DayRuntime(calendar=calendar, reminders=repo, scheduler=scheduler, purge=purge)
    runtime.purge_task = asyncio.get_running_loop().create_task(purge_loop(), name="nox-day-purge")
    if cfg.reminders_enabled:
        scheduler.start()
    runtime.refresh_task = asyncio.get_running_loop().create_task(
        calendar.run(), name="nox-calendar-refresh"
    )
    _add_health_check(core, runtime)
    log.info("day.installed", reminders=cfg.reminders_enabled, refresh_minutes=cfg.refresh_minutes)
    return runtime


def _add_health_check(core: _Core, runtime: DayRuntime) -> None:
    """`limited` until a calendar is connected, and while one cannot be fetched - honest, never a
    faked `available`."""
    health = getattr(core, "health", None)
    if health is None:
        return

    async def probe() -> tuple[HealthStatus, str]:
        scheduler = runtime.scheduler
        # Codes only (`nox.core.health_reasons`): a calendar's name and its error text can say
        # whose calendar it is, and `/health` needs no authentication. They go to the local log.
        if scheduler.failing:
            detail = f"failed {scheduler.tick_failures} times (last: {scheduler.last_tick_error})"
            return HealthStatus.LIMITED, note_detail("day", "reminders_failing", detail)
        feeds = runtime.calendar.status()
        failing = [f for f in feeds if f.error]
        if failing:
            detail = "; ".join(f"{f.label}: {f.error}" for f in failing)
            return HealthStatus.LIMITED, note_detail("day", "calendar_failing", detail)
        configured = [f for f in feeds if f.configured]
        if not configured:
            return HealthStatus.LIMITED, "no_calendar"
        return HealthStatus.AVAILABLE, OK

    try:
        health.add_check(Check("day", probe))
    except ValueError:  # the check exists already (a second install in one process, in tests)
        pass
