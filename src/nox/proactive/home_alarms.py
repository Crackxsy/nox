"""Water, smoke and gas sensors of the home (`home.state_changed`) become security notices: shown,
spoken where speaking is allowed, and only the person dismisses them.

Only while Nox is connected to the home: in private and offline mode there is no connection, so
nothing is heard from a sensor. This is a second pair of ears, never the alarm itself.

An alarm that stays on is repeated by a timer of its own, not by waiting for another event. The
plugin marks the moment a sensor goes off (`raised`), so a lost "off" cannot mute the next alarm.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any, Final

from nox.core.events import Event, EventBus
from nox.core.logging import get_logger
from nox.home.boundary import raises_alarm
from nox.proactive.service import ProactiveService

log = get_logger(__name__)

__all__ = ["HomeAlarmRelay"]

#: An alarm that is still on is said again after this long.
REPEAT_AFTER_S: Final = 30 * 60.0
#: A sensor that flickers is not said more often than this.
MIN_GAP_S: Final = 60.0

_PHRASES: Final[dict[str, tuple[str, str, str, str]]] = {
    "smoke": ("Rauchmelder", "schlägt Alarm", "smoke detector", "is sounding"),
    "gas": ("Gasmelder", "schlägt Alarm", "gas detector", "is sounding"),
    "carbon_monoxide": (
        "Kohlenmonoxid-Melder",
        "schlägt Alarm",
        "carbon monoxide detector",
        "is sounding",
    ),
    "moisture": ("Wassermelder", "meldet Wasser", "water sensor", "reports water"),
}


def _plain(text: str, limit: int = 40) -> str:
    """A name out of Home Assistant, safe to say aloud: letters, digits, spaces and hyphens, and
    never Nox's own name (the microphone would hear it)."""
    kept = "".join(c if c.isalnum() or c in " -" else " " for c in text)
    return " ".join(word for word in kept.split() if "nox" not in word.lower())[:limit].strip()


class HomeAlarmRelay:
    def __init__(
        self,
        service: ProactiveService,
        *,
        language: Callable[[], str],
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._service = service
        self._language = language
        self._monotonic = monotonic
        self._sleep = sleep
        #: One timer per sensor that is still going off, and when each one was last said.
        self._ringing: dict[str, asyncio.Task[None]] = {}
        self._said_at: dict[str, float] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        self._unsubscribes: list[Callable[[], None]] = []

    def attach(self, bus: EventBus) -> None:
        self._unsubscribes = [
            bus.subscribe("home.state_changed", self._on_changed),
            bus.subscribe("home.disconnected", self._on_disconnected),
            bus.subscribe("plugin.stopped", self._on_plugin_gone),
            bus.subscribe("plugin.failed", self._on_plugin_gone),
        ]

    def detach(self) -> None:
        for unsubscribe in self._unsubscribes:
            unsubscribe()
        self._unsubscribes = []
        self._forget()
        for task in list(self._tasks):
            task.cancel()

    async def _on_disconnected(self, _event: Event) -> None:
        # Nobody can say any more whether a sensor is still on; a connect passes it on again.
        self._forget()

    async def _on_plugin_gone(self, event: Event) -> None:
        if event.payload.get("plugin_id") == "home":
            self._forget()

    def _forget(self, entity_id: str | None = None) -> None:
        """Stop repeating one sensor, or all of them."""
        for known in [entity_id] if entity_id is not None else list(self._ringing):
            timer = self._ringing.pop(known, None)
            if timer is not None:
                timer.cancel()

    async def _on_changed(self, event: Event) -> None:
        entity_id = str(event.payload.get("entity_id", ""))
        state = str(event.payload.get("state", ""))
        attributes = event.payload.get("attributes")
        if state == "off":
            self._forget(entity_id)
            return
        if not isinstance(attributes, dict) or not raises_alarm(entity_id, state, attributes):
            return
        if entity_id in self._ringing and not event.payload.get("raised"):
            return
        self._forget(entity_id)
        text = self._text(entity_id, str(attributes["device_class"]), event.payload.get("area"))
        self._ringing[entity_id] = asyncio.create_task(
            self._keep_saying(entity_id, text), name="nox-home-alarm-timer"
        )

    async def _keep_saying(self, entity_id: str, text: str) -> None:
        said = self._said_at.get(entity_id)
        if said is not None and said + MIN_GAP_S > self._monotonic():
            await self._sleep(said + MIN_GAP_S - self._monotonic())
        while True:
            self._said_at[entity_id] = self._monotonic()
            # In a task of its own: speaking takes seconds, and an "off" that stops the timer
            # must not cut a sentence off.
            task = asyncio.create_task(
                self._service.notify("urgent", "security", text), name="nox-home-alarm"
            )
            self._tasks.add(task)
            task.add_done_callback(self._done)
            await self._sleep(REPEAT_AFTER_S)

    def _done(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            log.error("proactive.home_alarm_failed", error=type(task.exception()).__name__)

    def _text(self, entity_id: str, device_class: str, area: object) -> str:
        sensor_de, does_de, sensor_en, does_en = _PHRASES[device_class]
        german = self._language().lower().startswith("de")
        room = _plain(str(area or ""))
        if room:
            where = f" im Raum {room}" if german else f" in {room}"
        else:
            name = _plain(entity_id.partition(".")[2].replace("_", " "))
            where = f" „{name}“" if german else f" '{name}'"
        if german:
            return f"Achtung: {sensor_de}{where} {does_de}."
        return f"Warning: the {sensor_en}{where} {does_en}."
