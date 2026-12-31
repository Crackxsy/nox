"""`state.get` reports the capture devices as they are in force, not the state tree's defaults: a
page that loads or reloads must not say "nothing is recorded" until the next change."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from nox.ipc.dispatch import RequestContext
from nox.ipc.handlers.core import CoreHandlers, StateGet
from nox.ipc.protocol import Envelope, Kind, Source
from nox.security.privacy import PrivacyMode, PrivacyService
from tests.unit.fakes import FakeState


def _ctx(role: str) -> RequestContext:
    envelope = Envelope(kind=Kind.REQUEST, name="state.get", src=Source(role=role, id=role))
    return RequestContext(client_id=role, role=role, request=envelope)


def _handlers(privacy: PrivacyService | None) -> CoreHandlers:
    state = FakeState()
    core = SimpleNamespace(
        state=SimpleNamespace(snapshot=state.state.model_dump, get=state.get),
        security=SimpleNamespace(privacy=privacy),
        pet=None,
    )
    return CoreHandlers(cast("Any", core))


@pytest.mark.parametrize("role", ["dashboard", "pet"])
async def test_the_snapshot_says_what_is_allowed_now(role: str) -> None:
    privacy = PrivacyService(capture={"microphone": True, "camera": False, "screen": True})
    reply = await _handlers(privacy).state_get(_ctx(role), StateGet())
    got = reply["privacy"]
    assert (got["microphone"], got["camera"], got["screen"]) == (True, False, True)


async def test_a_switched_off_microphone_is_not_reported_on() -> None:
    privacy = PrivacyService(capture={"microphone": False})
    reply = await _handlers(privacy).state_get(_ctx("dashboard"), StateGet())
    assert reply["privacy"]["microphone"] is False


@pytest.mark.parametrize(
    ("mode", "allowed"), [(PrivacyMode.BALANCED, True), (PrivacyMode.OFFLINE, False)]
)
async def test_the_snapshot_says_whether_the_cloud_is_allowed_as_the_events_do(
    mode: PrivacyMode, allowed: bool
) -> None:
    privacy = PrivacyService(mode=mode)
    reply = await _handlers(privacy).state_get(_ctx("dashboard"), StateGet())
    assert reply["privacy"]["cloud_request_active"] is allowed
    assert privacy.effective_capture().cloud is allowed


async def test_without_the_privacy_service_the_snapshot_is_not_taken_for_permission() -> None:
    reply = await _handlers(None).state_get(_ctx("dashboard"), StateGet())
    assert reply["privacy"]["microphone"] is False
    assert reply["privacy"]["camera"] is False
    assert reply["privacy"]["screen"] is False


@pytest.mark.parametrize(
    ("orchestrator", "session", "expected"),
    [(True, False, True), (False, True, True), (False, False, False), (None, False, True)],
)
async def test_a_plugin_may_ask_whether_a_stream_is_live(
    orchestrator: bool | None, session: bool, expected: bool
) -> None:
    handlers = _handlers(None)
    core = cast("Any", handlers)._core
    core.orchestrator = (
        None if orchestrator is None else SimpleNamespace(on_air=lambda: orchestrator)
    )
    core.stream_sessions = SimpleNamespace(is_active=lambda: session)

    reply = await handlers.state_get(_ctx("plugin"), StateGet(path="stream.on_air"))

    assert reply["value"] is expected
