"""Foreground window/process sensor and privacy-zone wiring.

Polls `Win32Probe.foreground`, emits `sensor.foreground_changed` only when the (title, process)
pair actually changes, updates `user.application`/`user.window_title` in `NoxState`, and calls
`PrivacyService.observe_foreground` so zone enter/leave takes effect and `privacy.zone_changed` is
published - `PrivacyService` itself owns the zone matcher (`match_zone`) and the event; this sensor
only supplies the raw signal, on the local machine, within one poll cycle (DoD). finding (see the
spike note's `Result`/`Decision`): `NoxState` is checkpointed to SQLite, so writing the raw title
to `user.window_title` unconditionally would let a zoned window's title hit disk between the state
write and the zone becoming active. This sensor checks the zone itself
(`PrivacyService.match_zone`, a pure/sync lookup) *before* deciding what to persist: while zoned,
`user.window_title` and the `sensor.foreground_changed` payload carry an empty string - only
`user.application` (the process/app identity, "an app was open") and the zone id ever persist, the
title text never does, in or out of a zone check. Changed zones make the next poll take the same
window in again. In privacy mode private (private mode included) and offline no title is persisted
or published at all; switching into one of them takes the current title out at once
(`NoxStateManager` also removes it from the checkpoint history). A stop (kill switch) takes the
current title out at the next poll. `PrivacyService.observe_foreground` still gets the real title
(it needs it to match), but never stores or forwards it either.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from nox.core.events import E, Event, EventBus
from nox.core.state import PrivacyMode, StateManager
from nox.security.privacy import PrivacyService
from nox.sensors.history import SensorHistoryStore
from nox.sensors.win32 import ForegroundInfo, Win32Probe
from nox.util.aio import poll_loop


class ForegroundSensor:
    def __init__(
        self,
        probe: Win32Probe,
        bus: EventBus,
        state: StateManager,
        privacy: PrivacyService,
        *,
        history: SensorHistoryStore | None = None,
        poll_interval_s: float = 1.0,
        safe_mode: Callable[[], bool] = lambda: False,
    ) -> None:
        self._probe = probe
        self._bus = bus
        self._state = state
        self._privacy = privacy
        self._history = history
        self._interval = poll_interval_s
        self._safe_mode = safe_mode
        self._last: ForegroundInfo | None = None
        self._last_local_only = False
        self._last_zones = privacy.zones
        self._task: asyncio.Task[None] | None = None
        self.last_error = ""

    @property
    def last(self) -> ForegroundInfo | None:
        return self._last

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop(), name="sensor-foreground")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    def _note_error(self, exc: BaseException) -> None:
        self.last_error = f"{type(exc).__name__}: {exc}"

    async def _loop(self) -> None:
        await poll_loop(
            self.poll,
            self._interval,
            name="sensor-foreground",
            on_error=self._note_error,
            on_success=lambda: setattr(self, "last_error", ""),
        )

    async def poll(self) -> ForegroundInfo | None:
        """One sampling cycle; also callable directly (tests, `sensors.status.read` warm-up)."""
        if self._safe_mode():
            await self._drop_title()
            return self._last
        info = self._probe.foreground()
        if self._history is not None:
            self._history.record("foreground", {"process": info.process_name, "changed": False})
        local_only = self._privacy.mode in (PrivacyMode.PRIVATE, PrivacyMode.OFFLINE)
        zones = self._privacy.zones  # changed zones: the same window counts differently
        if (
            self._last is not None
            and zones == self._last_zones
            and local_only == self._last_local_only
            and info.title == self._last.title
            and (info.process_name == self._last.process_name)
        ):
            return self._last
        # Nothing counts as sampled until it is written down: a sample that fails half way, and
        # whatever window follows it, is taken in full again.
        self._last = None

        # First of all: the zone takes effect even if a later step fails. PrivacyService gets the
        # real title only to match against - it never stores or forwards it.
        await self._privacy.observe_foreground(info.title, info.process_name)

        #: decide what may persist *before* writing anything - `NoxState` is checkpointed to
        # SQLite, so a zoned title must never reach it even for one write. `match_zone` is a pure
        # lookup (no side effects), safe to call ahead of the actual `observe_foreground()`.
        await self._state.update("user.application", info.process_name, reason="sensor.foreground")
        # Asked after that write: zones or mode may have changed while this sample was taken.
        zoned = self._privacy.match_zone(info.title, info.process_name) is not None
        local_only = self._privacy.mode in (PrivacyMode.PRIVATE, PrivacyMode.OFFLINE)
        visible_title = "" if zoned or local_only else info.title
        await self._state.update("user.window_title", visible_title, reason="sensor.foreground")
        if visible_title and self._privacy.mode in (PrivacyMode.PRIVATE, PrivacyMode.OFFLINE):
            # Switched while the title was being written: it goes out with neither.
            local_only, visible_title = True, ""
            await self._state.update("user.window_title", "", reason="sensor.foreground")
        await self._bus.publish(
            Event(
                name=E.SENSOR_FOREGROUND_CHANGED,
                payload={"process": info.process_name, "title": visible_title},
                source="sensors",
            )
        )
        if self._history is not None:
            self._history.record(
                "foreground",
                {
                    "process": info.process_name,
                    "changed": True,
                    "zone_active": self._privacy.active_zone is not None,
                },
            )
        self._last = info
        self._last_local_only = local_only
        self._last_zones = zones
        return info

    async def _drop_title(self) -> None:
        """While Nox is stopped the last title does not stay, neither in the state nor here. The
        next sample after the stop is taken in full again."""
        if self._state.state.user.window_title:
            await self._state.update("user.window_title", "", reason="privacy.stop")
        self._last = None
