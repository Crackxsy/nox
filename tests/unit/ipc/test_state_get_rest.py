"""`state.get` tells the desktop pet - and only it - why the figure rests, so a page that loads or
reloads is right at once and not at the core's next mood tick."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest

from nox.core.config import QuietHoursConfig
from nox.core.events import E, Event
from nox.ipc.dispatch import RequestContext
from nox.ipc.handlers.core import CoreHandlers, StateGet
from nox.ipc.protocol import Envelope, Kind, Source
from nox.pet.service import PetService
from tests.unit.fakes import FakeBus, FakeState


def _ctx(role: str) -> RequestContext:
    envelope = Envelope(kind=Kind.REQUEST, name="state.get", src=Source(role=role, id=role))
    return RequestContext(client_id=role, role=role, request=envelope)


def _handlers(*, mic: bool = True, pet: bool = True) -> CoreHandlers:
    state = FakeState()
    service = (
        PetService(
            FakeBus(),
            state,
            tick_seconds=1000,
            quiet_hours=QuietHoursConfig(start="00:00", end="23:59"),
            clock=lambda: datetime(2026, 1, 15, 12, 0).astimezone(),
            microphone_allowed=lambda: mic,
        )
        if pet
        else None
    )
    core = SimpleNamespace(
        state=SimpleNamespace(snapshot=state.state.model_dump, get=state.get),
        security=SimpleNamespace(privacy=SimpleNamespace(mode=SimpleNamespace(value="balanced"))),
        pet=service,
    )
    return CoreHandlers(cast("Any", core))


async def test_the_pet_is_told_at_once_why_the_figure_rests() -> None:
    reply = await _handlers(mic=False).state_get(_ctx("pet"), StateGet())
    assert reply["pet_rest"] == {"rest": "microphone_off", "quiet": True, "posture": ""}


async def test_a_pet_without_a_reason_is_told_so() -> None:
    reply = await _handlers(mic=True).state_get(_ctx("pet"), StateGet())
    assert reply["pet_rest"]["rest"] in ("", "quiet_hours")  # never "microphone_off"
    assert reply["pet_rest"]["rest"] != "microphone_off"


async def test_a_reloaded_pet_is_told_a_question_is_open_not_only_that_the_mic_is_off() -> None:
    handlers = _handlers(mic=False)
    service = cast("Any", handlers)._core.pet
    await service.start()
    await service._bus.publish(
        Event(name=E.SECURITY_PERMISSION_REQUESTED, payload={"request_id": "q1", "tool": "t"})
    )
    reply = await handlers.state_get(_ctx("pet"), StateGet())
    assert reply["pet_rest"] == {"rest": "microphone_off", "quiet": True, "posture": "asking"}
    await service._bus.publish(
        Event(name=E.SECURITY_PERMISSION_DECIDED, payload={"request_id": "q1", "decision": "deny"})
    )
    reply = await handlers.state_get(_ctx("pet"), StateGet())
    assert reply["pet_rest"]["posture"] == ""
    await service.stop()


@pytest.mark.parametrize("role", ["overlay", "plugin", "dashboard", "shell"])
async def test_no_other_role_is_told(role: str) -> None:
    reply = await _handlers(mic=False).state_get(_ctx(role), StateGet())
    assert "pet_rest" not in reply


async def test_a_core_without_a_pet_service_answers_as_before() -> None:
    reply = await _handlers(pet=False).state_get(_ctx("pet"), StateGet())
    assert "pet_rest" not in reply and "assistant" in reply
