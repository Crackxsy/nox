"""Things that happen show on the figure for a moment (`PetService` reactions)."""

from __future__ import annotations

from datetime import datetime

import pytest

from nox.core.config import QuietHoursConfig
from nox.core.events import E, Event
from nox.pet.service import PetService
from tests.unit.fakes import FakeBus, FakeState

MOMENTS = [
    (E.CLIP_SAVED, {}, "proud"),
    (E.CODING_SESSION_ENDED, {"outcome": "ended"}, "celebrating"),
    (E.CODING_SESSION_FAILED, {}, "sad"),
    (E.OBS_CRASH_DETECTED, {}, "scared"),
    (E.OBS_AUTO_RESTARTED, {"succeeded": True}, "smug"),
    (E.TWITCH_EVENT, {"kind": "raid"}, "hype"),
    (E.PROACTIVE_NOTIFICATION, {}, "curious"),
]


async def _expressions(bus: FakeBus, name: str, payload: dict, **kwargs) -> list[str]:
    svc = PetService(bus, FakeState(), tick_seconds=1000, **kwargs)
    await svc.start()
    try:
        await bus.publish(Event(name=name, payload=payload))
        return [svc.snapshot().expression]
    finally:
        await svc.stop()


@pytest.mark.parametrize(("name", "payload", "expression"), MOMENTS)
async def test_a_moment_shows_on_the_figure(name, payload, expression):
    assert await _expressions(FakeBus(), name, payload) == [expression]


@pytest.mark.parametrize(
    ("name", "payload"),
    [
        (E.CODING_SESSION_ENDED, {"outcome": "cancelled"}),
        (E.OBS_AUTO_RESTARTED, {"succeeded": False}),
        (E.TWITCH_EVENT, {"kind": "command"}),
    ],
)
async def test_what_is_nothing_to_show_stays_calm(name, payload):
    assert await _expressions(FakeBus(), name, payload) == ["normal"]


async def test_nothing_is_cheered_in_the_quiet_hours():
    shown = await _expressions(
        FakeBus(),
        E.CLIP_SAVED,
        {},
        quiet_hours=QuietHoursConfig(start="22:00", end="08:00"),
        clock=lambda: datetime(2031, 3, 4, 23, 0).astimezone(),
    )
    assert shown != ["proud"]
