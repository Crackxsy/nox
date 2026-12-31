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
    now = 100.0

    def __call__(self) -> float:
        return self.now


def relay(language: str = "de") -> tuple[HomeAlarmRelay, Notices, FakeBus, Clock]:
    notices, bus, clock = Notices(), FakeBus(), Clock()
    alarms = HomeAlarmRelay(notices, language=lambda: language, monotonic=clock)  # type: ignore[arg-type]
    alarms.attach(bus)
    return alarms, notices, bus, clock


async def change(
    bus: FakeBus,
    state: str,
    *,
    entity_id: str = "binary_sensor.wasser",
    device_class: str = "moisture",
    area: str = "Küche",
) -> None:
    payload = {
        "entity_id": entity_id,
        "state": state,
        "attributes": {"device_class": device_class},
        "area": area,
    }
    await bus.publish(Event(name="home.state_changed", payload=payload, source="plugin:home"))
    for _ in range(5):
        await asyncio.sleep(0)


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


async def test_an_alarm_still_on_after_a_long_time_is_said_again() -> None:
    _alarms, notices, bus, clock = relay()
    await change(bus, "on")
    clock.now += 31 * 60
    await change(bus, "on")
    assert len(notices.said) == 2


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
