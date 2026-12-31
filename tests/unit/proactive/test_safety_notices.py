"""Safety notices: only the person takes them away, and they are shown where a stop or a switch
did not do what was asked."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from nox.core.bus import AsyncEventBus
from nox.core.config import NoxConfig
from nox.core.events import E, Event
from nox.proactive import install as proactive_install
from nox.proactive.models import UrgentCategory
from nox.proactive.safety_notices import SafetyNoticeRelay
from nox.tools.registry import ToolRegistry
from tests.unit.proactive.test_service import FakeSpeaker, make_service

DISMISSED = "proactive.notification.dismissed"


def _dismiss_tool(service: Any) -> Any:
    registry = ToolRegistry()
    core = SimpleNamespace(tool_registry=registry)
    proactive_install._register_tools(cast("Any", core), service)
    return registry.get("proactive.notification.dismiss").handler


@pytest.mark.parametrize("category", ["security", "data_loss"])
async def test_a_tool_call_cannot_dismiss_a_safety_notice(category: str) -> None:
    service, events, _ = make_service()
    await service.notify("urgent", category, "Backup fehlt")
    record = service.store.list_recent(1)[0]

    answer = await _dismiss_tool(service)({"id": record.id})

    assert answer["ok"] is False and answer["reason"]
    assert service.store.list_recent(1)[0].dismissed_at is None
    assert DISMISSED not in [name for name, _ in events]


async def test_a_tool_call_still_dismisses_an_ordinary_notice() -> None:
    service, events, _ = make_service()
    await service.notify("urgent", "resources", "Platte fast voll")
    record = service.store.list_recent(1)[0]

    assert await _dismiss_tool(service)({"id": record.id}) == {"ok": True}
    assert events[-1] == (DISMISSED, {"id": record.id})


async def test_an_unknown_id_is_not_dismissed() -> None:
    service, _, _ = make_service()
    assert (await _dismiss_tool(service)({"id": "nope"}))["ok"] is False


async def test_a_security_notice_is_shown_while_proactivity_is_off() -> None:
    speaker = FakeSpeaker()
    config = NoxConfig.model_validate({"proactive": {"enabled": False}})
    service, events, _ = make_service(config=config, speaker=speaker)

    decision = await service.notify("urgent", "security", "Stopp unvollstaendig")

    assert decision.channel == "toast" and speaker.calls == []
    assert events[0][0] == "proactive.notification"
    assert not (await service.notify("urgent", "resources", "x")).allowed


async def test_a_safety_notice_can_be_kept_off_the_speakers() -> None:
    speaker = FakeSpeaker()
    service, _, _ = make_service(speaker=speaker)
    decision = await service.notify("urgent", "security", "Szene fehlt", speak=False)
    assert decision.channel == "toast" and speaker.calls == []


class Relay:
    def __init__(self, language: str = "de") -> None:
        self.now = 0.0
        self.speaker = FakeSpeaker()
        self.service, self.events, _ = make_service(speaker=self.speaker)
        self.bus = AsyncEventBus()
        self.relay = SafetyNoticeRelay(
            self.service, language=lambda: language, monotonic=lambda: self.now
        )
        self.relay.attach(self.bus)

    async def send(self, name: str, **payload: Any) -> None:
        await self.bus.publish(Event(name=name, payload=payload))

    @property
    def texts(self) -> list[str]:
        return [p["text"] for n, p in self.events if n == "proactive.notification"]


def _missing(*, missing: bool = True, panic: bool = False) -> dict[str, Any]:
    return {"scene": "Pause", "missing": missing, "panic_failed": panic}


@pytest.mark.parametrize(("language", "word"), [("de", "Panik"), ("en", "panic")])
async def test_a_missing_privacy_scene_is_told_once_and_shown(language: str, word: str) -> None:
    relay = Relay(language)
    await relay.send(E.OBS_PRIVACY_SCENE_CHECKED, **_missing())
    await relay.send(E.OBS_PRIVACY_SCENE_CHECKED, **_missing())

    assert len(relay.texts) == 1
    assert "Pause" in relay.texts[0] and word.lower() in relay.texts[0].lower()
    assert relay.events[0][1]["priority"] == UrgentCategory.SECURITY.value
    assert relay.speaker.calls == []  # Nox's voice may be on stream


async def test_a_panic_is_answered_once_from_what_became_of_the_switch() -> None:
    relay = Relay()
    await relay.send(E.OBS_PRIVACY_SCENE_CHECKED, **_missing())
    await relay.send(E.OBS_PRIVACY_SCENE_CHECKED, **_missing(missing=False, panic=True))
    await relay.send(E.SECURITY_PANIC, by="hotkey", reason="t")

    assert len(relay.texts) == 2 and "NICHT" in relay.texts[1].upper()


async def test_a_panic_says_nothing_about_obs_once_the_scene_is_there() -> None:
    relay = Relay()
    await relay.send(E.OBS_PRIVACY_SCENE_CHECKED, **_missing())
    await relay.send(E.OBS_PRIVACY_SCENE_CHECKED, **_missing(missing=False))
    await relay.send(E.SECURITY_PANIC, by="hotkey", reason="t")
    assert len(relay.texts) == 1


async def test_a_failed_panic_switch_is_told_even_within_the_pause() -> None:
    relay = Relay()
    await relay.send(E.OBS_PRIVACY_SCENE_CHECKED, **_missing())
    await relay.send(E.OBS_PRIVACY_SCENE_CHECKED, **_missing(panic=True))
    assert len(relay.texts) == 2


@pytest.mark.parametrize("language", ["de", "en"])
@pytest.mark.parametrize("closed", [True, False])
async def test_a_failed_profile_switch_is_shown(language: str, closed: bool) -> None:
    relay = Relay(language)
    active = "offline" if closed else "stream"
    await relay.send(
        E.SECURITY_PROFILE_SWITCH_FAILED, target="companion", active=active, closed=closed
    )

    assert len(relay.texts) == 1
    assert "companion" in relay.texts[0] and active in relay.texts[0]
    assert ("Profil" if language == "de" else "profile") in relay.texts[0]
    assert relay.events[0][1]["priority"] == UrgentCategory.SECURITY.value


async def test_a_detached_relay_says_nothing() -> None:
    relay = Relay()
    relay.relay.detach()
    await relay.send(E.OBS_PRIVACY_SCENE_CHECKED, **_missing())
    assert relay.texts == []


async def test_an_incomplete_stop_is_a_security_notice_that_is_not_spoken() -> None:
    speaker = FakeSpeaker()
    service, _, _ = make_service(speaker=speaker)
    relay = SafetyNoticeRelay(service, language=lambda: "de")

    await relay.stop_incomplete()

    record = service.store.list_recent(1)[0]
    assert record.priority == "security" and record.text.startswith("Stopp unvollständig")
    assert speaker.calls == []
