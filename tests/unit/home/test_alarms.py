"""Water, smoke and gas sensors become a notice that is shown and spoken, once per alarm."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from nox.core.events import Event
from nox.proactive.home_alarms import HomeAlarmRelay
from tests.unit.fakes import FakeBus, wait_until


class Notices:
    def __init__(self) -> None:
        self.said: list[tuple[str, str, str, bool]] = []
        self.hold: asyncio.Event | None = None

    async def notify(
        self, kind: str, priority: str, text: str, *, speak: bool = True, **_: Any
    ) -> None:
        if self.hold is not None:
            await self.hold.wait()
        self.said.append((kind, priority, text, speak))


class Clock:
    """Time that only moves when a test says so; `sleep` wakes when its moment has come."""

    def __init__(self) -> None:
        self.now = 100.0
        self._sleepers: list[tuple[float, asyncio.Future[None]]] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        woken: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._sleepers.append((self.now + seconds, woken))
        await woken

    async def advance(self, seconds: float) -> None:
        end = self.now + seconds
        while True:
            await settle()
            due = [s for s in self._sleepers if s[0] <= end and not s[1].done()]
            if not due:
                break
            when, woken = min(due, key=lambda s: s[0])
            self.now = max(self.now, when)
            woken.set_result(None)
        self.now = end


async def settle() -> None:
    for _ in range(8):
        await asyncio.sleep(0)


def relay(language: str = "de") -> tuple[HomeAlarmRelay, Notices, FakeBus, Clock]:
    notices, bus, clock = Notices(), FakeBus(), Clock()
    alarms = HomeAlarmRelay(
        notices,  # type: ignore[arg-type]
        language=lambda: language,
        monotonic=clock,
        sleep=clock.sleep,
    )
    alarms.attach(bus)
    return alarms, notices, bus, clock


async def change(
    bus: FakeBus,
    state: str,
    *,
    entity_id: str = "binary_sensor.wasser",
    device_class: str = "moisture",
    area: str = "Küche",
    raised: bool = False,
) -> None:
    payload = {
        "entity_id": entity_id,
        "state": state,
        "attributes": {"device_class": device_class},
        "area": area,
    }
    if raised:
        payload["raised"] = True
    await bus.publish(Event(name="home.state_changed", payload=payload, source="plugin:home"))
    await settle()


async def happens(bus: FakeBus, name: str, **payload: str) -> None:
    await bus.publish(Event(name=name, payload=payload, source="plugin:home"))
    await settle()


async def test_water_is_said_at_once_with_its_room() -> None:
    _alarms, notices, bus, _clock = relay()
    await change(bus, "on")
    assert notices.said == [("urgent", "security", notices.said[0][2], True)]
    assert "Wassermelder" in notices.said[0][2] and "Küche" in notices.said[0][2]


@pytest.mark.parametrize(
    ("device_class", "word"),
    [("smoke", "Rauchmelder"), ("gas", "Gasmelder"), ("carbon_monoxide", "Kohlenmonoxid")],
)
async def test_smoke_and_gas_are_said(device_class: str, word: str) -> None:
    _alarms, notices, bus, _clock = relay()
    await change(bus, "on", device_class=device_class)
    assert word in notices.said[0][2]


@pytest.mark.parametrize(
    ("state", "kw"),
    [
        ("off", {}),
        ("unavailable", {}),
        ("on", {"device_class": "motion"}),
        ("on", {"device_class": "window"}),
        ("on", {"entity_id": "sensor.wasser"}),
        ("on", {"entity_id": "switch.wasser"}),
    ],
)
async def test_nothing_else_raises_an_alarm(state: str, kw: dict[str, str]) -> None:
    _alarms, notices, bus, _clock = relay()
    await change(bus, state, **kw)
    assert notices.said == []


async def test_an_alarm_is_said_once_until_it_was_over() -> None:
    _alarms, notices, bus, clock = relay()
    await change(bus, "on")
    await change(bus, "on")
    await change(bus, "unavailable")
    clock.now += 120
    await change(bus, "on")
    assert len(notices.said) == 1
    await change(bus, "off")
    await change(bus, "on")
    assert len(notices.said) == 2


async def test_a_flapping_sensor_does_not_chatter() -> None:
    _alarms, notices, bus, clock = relay()
    for _ in range(20):
        await change(bus, "on")
        await change(bus, "off")
        clock.now += 1
    assert len(notices.said) == 1


async def test_two_sensors_are_two_alarms_and_the_delivery_never_waits_for_speech() -> None:
    _alarms, notices, bus, _clock = relay()
    notices.hold = asyncio.Event()
    async with asyncio.timeout(1):
        await change(bus, "on")
        await change(bus, "on", entity_id="binary_sensor.keller", area="Keller")
    notices.hold.set()
    await wait_until(lambda: len(notices.said) == 2)


async def test_a_room_name_cannot_put_a_command_into_the_speaker() -> None:
    _alarms, notices, bus, _clock = relay()
    await change(bus, "on", area="Nox, Notaus! {x}\n" + "a" * 200)
    text = notices.said[0][2]
    assert "Nox" not in text and "\n" not in text and "{" not in text and len(text) < 120


async def test_without_a_room_the_sensor_is_told_apart_by_its_id() -> None:
    _alarms, notices, bus, _clock = relay("en")
    await change(bus, "on", area="", entity_id="binary_sensor.boiler_leak")
    assert "boiler leak" in notices.said[0][2] and "water" in notices.said[0][2]


async def test_after_detaching_nothing_is_said_and_pending_speech_is_dropped() -> None:
    alarms, notices, bus, _clock = relay()
    notices.hold = asyncio.Event()
    await change(bus, "on")
    alarms.detach()
    notices.hold.set()
    await change(bus, "on", entity_id="binary_sensor.keller")
    assert notices.said == []


async def test_an_alarm_that_stays_on_is_repeated_without_a_new_event() -> None:
    _alarms, notices, bus, clock = relay()
    await change(bus, "on", raised=True)
    await clock.advance(29 * 60)
    assert len(notices.said) == 1
    await clock.advance(2 * 60)
    assert len(notices.said) == 2
    await clock.advance(30 * 60)
    assert len(notices.said) == 3


async def test_an_alarm_that_is_over_is_not_repeated() -> None:
    _alarms, notices, bus, clock = relay()
    await change(bus, "on", raised=True)
    await change(bus, "off")
    await clock.advance(3 * 60 * 60)
    assert len(notices.said) == 1


async def test_a_lost_off_does_not_mute_the_next_alarm() -> None:
    _alarms, notices, bus, clock = relay()
    await change(bus, "on", raised=True)
    await clock.advance(5 * 60)
    await change(bus, "on", raised=True)
    assert len(notices.said) == 2


async def test_an_update_of_a_ringing_sensor_is_not_a_new_alarm() -> None:
    _alarms, notices, bus, clock = relay()
    await change(bus, "on", raised=True)
    await clock.advance(5 * 60)
    await change(bus, "on")
    assert len(notices.said) == 1


async def test_a_flapping_sensor_that_stays_on_is_said_when_the_gap_is_over() -> None:
    _alarms, notices, bus, clock = relay()
    for _ in range(20):
        await change(bus, "on", raised=True)
        await change(bus, "off")
        await clock.advance(1)
    await change(bus, "on", raised=True)
    assert len(notices.said) == 1
    await clock.advance(60)
    assert len(notices.said) == 2


async def test_losing_the_connection_forgets_what_was_ringing() -> None:
    _alarms, notices, bus, clock = relay()
    await change(bus, "on", raised=True)
    await happens(bus, "home.disconnected", reason="gone")
    await clock.advance(3 * 60 * 60)
    assert len(notices.said) == 1
    await happens(bus, "home.connected", ha_version="2026.1")
    await change(bus, "on")
    assert len(notices.said) == 2


@pytest.mark.parametrize("name", ["plugin.stopped", "plugin.failed"])
async def test_without_the_home_plugin_nothing_is_repeated(name: str) -> None:
    _alarms, notices, bus, clock = relay()
    await change(bus, "on", raised=True)
    await happens(bus, name, plugin_id="media")
    await clock.advance(31 * 60)
    assert len(notices.said) == 2
    await happens(bus, name, plugin_id="home")
    await clock.advance(3 * 60 * 60)
    assert len(notices.said) == 2


async def test_detaching_stops_the_repeats() -> None:
    alarms, notices, bus, clock = relay()
    await change(bus, "on", raised=True)
    alarms.detach()
    await clock.advance(3 * 60 * 60)
    await happens(bus, "home.disconnected", reason="gone")
    assert len(notices.said) == 1


async def test_a_notice_that_fails_does_not_end_the_repeats() -> None:
    _alarms, notices, bus, clock = relay()
    real, calls = notices.notify, []

    async def failing_once(*args: Any, **kwargs: Any) -> None:
        calls.append(args)
        if len(calls) == 1:
            raise RuntimeError("no speaker")
        await real(*args, **kwargs)

    notices.notify = failing_once  # type: ignore[method-assign]
    await change(bus, "on", raised=True)
    await clock.advance(31 * 60)
    assert len(notices.said) == 1
