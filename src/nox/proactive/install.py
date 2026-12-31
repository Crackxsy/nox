"""Composition root for the proactive/attention layer and its two dashboard requests.

`install(core)` registers the `health.history` and `config.effective` requests, the two
`proactive.*` tools, and returns the runtime holding the service. `core` needs the attributes on
`_Core` below; they all exist once the core has finished registering its own handlers.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

from pydantic import BaseModel

from nox.core.events import Event
from nox.ipc.dispatch import EmptyPayload
from nox.ipc.roles import UI_ROLES
from nox.proactive.ai_notices import AiNoticeRelay
from nox.proactive.dashboard import (
    HealthErrorsRequest,
    HealthHistoryRequest,
    make_config_effective_handler,
    make_health_errors_handler,
    make_health_history_handler,
)
from nox.proactive.home_alarms import HomeAlarmRelay
from nox.proactive.safety_notices import SafetyNoticeRelay
from nox.proactive.service import ProactiveService
from nox.proactive.store import NotificationStore
from nox.security.model import Risk
from nox.tools.registry import ToolRegistry, ToolSpec
from nox.voice.base import TtsRequest


class NotificationDismissRequest(BaseModel):
    """Payload of `proactive.notification.dismiss`."""

    id: str


class _Core(Protocol):
    """The subset of the core this module needs."""

    bus: Any
    state: Any
    config: Any
    speech_policy: Any
    registry: Any
    tool_registry: ToolRegistry
    db: Any
    speaker: Any


@dataclass(slots=True)
class ProactiveRuntime:
    """Handle for the caller. Nothing here runs in the background: the service reacts to calls
    and events, and the registered requests live on the core's registry, so `stop` only ends the
    event subscriptions and exists so every extension is shut down the same way."""

    service: ProactiveService
    relay: AiNoticeRelay
    safety: SafetyNoticeRelay
    alarms: HomeAlarmRelay

    def stop(self) -> None:
        self.relay.detach()
        self.safety.detach()
        self.alarms.detach()


class _TextSpeaker:
    """Adapts the core's speaker (which speaks a `TtsRequest`) to the plain-text `Speaker`
    protocol this package uses, so `nox.proactive` stays decoupled from the voice request shape."""

    def __init__(self, speaker: Any, *, language: str) -> None:
        self._speaker = speaker
        self._language = language

    async def say(self, text: str, *, language: str = "") -> None:
        await self._speaker.say(
            TtsRequest(
                utterance_id=uuid4().hex,
                text=text,
                language=language or self._language,
            )
        )


def install(core: _Core) -> ProactiveRuntime:
    """Wire the proactive service into `core`, register its requests and tools, and return it."""
    service = _build_service(core)
    _register_requests(core)
    _register_tools(core, service)
    relay = AiNoticeRelay(
        service,
        language=lambda: str(core.config.identity.ui_language),
        mode=lambda: str(core.state.get("assistant.mode")),
    )
    relay.attach(core.bus)
    safety = SafetyNoticeRelay(service, language=lambda: str(core.config.identity.ui_language))
    safety.attach(core.bus)
    alarms = HomeAlarmRelay(service, language=lambda: str(core.config.identity.ui_language))
    alarms.attach(core.bus)
    return ProactiveRuntime(service=service, relay=relay, safety=safety, alarms=alarms)


def _build_service(core: _Core) -> ProactiveService:
    async def publish_event(name: str, payload: dict[str, Any]) -> None:
        await core.bus.publish(Event(name=name, payload=payload))

    speaker = None
    if core.speaker is not None:
        configured = core.config.identity.speech_language
        # TtsRequest wants a concrete "de"/"en"; "auto" (language-of-the-message) has no meaning
        # for a proactive utterance with no preceding user message to detect it from.
        language = configured if configured in ("de", "en") else "de"
        speaker = _TextSpeaker(core.speaker, language=language)

    pcfg = core.config.proactive
    return ProactiveService(
        state=core.state,
        config=core.config,
        speech_policy=core.speech_policy,
        publish_event=publish_event,
        speaker=speaker,
        store=NotificationStore(limit=pcfg.notification_store_limit, db=core.db),
    )


def _register_requests(core: _Core) -> None:
    reg = core.registry.register
    reg(
        "health.history",
        HealthHistoryRequest,
        make_health_history_handler(core.db),
        roles=UI_ROLES,
    )
    reg(
        "health.errors",
        HealthErrorsRequest,
        make_health_errors_handler(Path(core.config.paths.logs_dir)),
        roles=UI_ROLES,
    )
    reg(
        "config.effective",
        EmptyPayload,
        make_config_effective_handler(core.config),
        roles=UI_ROLES,
    )


def _register_tools(core: _Core, service: ProactiveService) -> None:
    async def tool_handler(_arguments: dict[str, Any]) -> dict[str, Any]:
        return service.status().model_dump(mode="json")

    core.tool_registry.register(
        ToolSpec(
            name="proactive.status.read",
            description="Focus mode, quiet hours, interruption budget and recent notifications.",
            input_model=EmptyPayload,
            risk=Risk.READ,
            side_effects=False,
            local=True,
            handler=tool_handler,
        )
    )

    async def dismiss_handler(arguments: dict[str, Any]) -> dict[str, Any]:
        notification_id = str(arguments.get("id", ""))
        if service.only_the_person_dismisses(notification_id):
            reason = "only the person can dismiss a security or data-loss notice"
            return {"ok": False, "reason": reason}
        dismissed = await service.dismiss(notification_id)
        return {"ok": dismissed}

    core.tool_registry.register(
        ToolSpec(
            name="proactive.notification.dismiss",
            description=(
                "Dismiss a notification by id. It stops showing as unread; security and "
                "data-loss notices are only dismissed by the person."
            ),
            input_model=NotificationDismissRequest,
            risk=Risk.LOW,
            side_effects=True,
            local=True,
            handler=dismiss_handler,
        )
    )


__all__ = ["ProactiveRuntime", "install"]
