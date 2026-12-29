"""What a call does decides which rules apply to it, not what the tool is called."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from nox.capabilities.catalog import build_report
from nox.core.state import PrivacyMode
from nox.plugins.manifest import discover_manifest_paths, load_manifest
from nox.security.model import Decision, PermissionRequest, Risk
from nox.security.permissions import DefaultPermissionEngine, PrivacySnapshot
from nox.tools.effects import TOOL_EFFECTS
from nox.tools.executor import ToolExecutor
from nox.tools.registry import ToolRegistry, ToolSpec
from nox.tools.requests import build_request
from tests.unit.tools.conftest import FakePrivacy

PLUGINS = Path(__file__).resolve().parents[3] / "plugins"


class _Input(BaseModel):
    text: str = ""


async def _handler(_payload: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True}


def spec(name: str, risk: Risk = Risk.LOW, **declared: Any) -> ToolSpec:
    return ToolSpec(
        name=name,
        description=name,
        input_model=_Input,
        risk=risk,
        handler=_handler,
        **declared,
    )


def request(tool: ToolSpec, **call: Any) -> PermissionRequest:
    return build_request(tool, {}, agent="companion", mode="companion", **call)


class EffectPrivacy(FakePrivacy):
    private_session = False
    capture_disabled: frozenset[str] = frozenset()

    def snapshot(self) -> PrivacySnapshot:
        return PrivacySnapshot(
            mode=self.mode,
            zone_active=self.zone_active,
            private_session=self.private_session,
            capture_disabled=self.capture_disabled,
        )


@pytest.fixture
def privacy() -> EffectPrivacy:
    return EffectPrivacy()


# ---- network -------------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", [PrivacyMode.OFFLINE, PrivacyMode.PRIVATE])
def test_a_tool_that_does_not_say_whether_it_uses_the_network_counts_as_if_it_did(
    engine: DefaultPermissionEngine, privacy: EffectPrivacy, mode: PrivacyMode
) -> None:
    privacy.mode = mode

    unknown = engine.preview(request(spec("example.lookup", Risk.READ)))
    local = engine.preview(request(spec("example.lookup", Risk.READ, network=False)))

    assert (unknown.decision, unknown.rule_id) == (Decision.DENY, f"privacy.{mode.value}.cloud")
    assert local.decision is Decision.ALLOW


@pytest.mark.parametrize("name", ["coding.session.start", "extend.propose", "skill.learn"])
def test_work_handed_to_an_online_model_is_a_network_call(name: str) -> None:
    assert request(spec(name)).network


def test_a_declaration_that_cannot_answer_counts_as_network() -> None:
    assert request(spec("example.lookup", network=lambda p: p["missing"])).network


# ---- what stays ----------------------------------------------------------------------------------


def test_private_mode_refuses_a_tool_that_does_not_say_it_keeps_nothing(
    engine: DefaultPermissionEngine, privacy: EffectPrivacy
) -> None:
    privacy.private_session = True

    unknown = engine.preview(request(spec("example.note", network=False)))
    keeps = engine.preview(request(spec("example.note", network=False, persists_content=True)))
    keeps_nothing = engine.preview(
        request(spec("example.note", network=False, persists_content=False))
    )
    reads = engine.preview(request(spec("example.note", Risk.READ, network=False)))

    assert unknown.rule_id == keeps.rule_id == "privacy.private_session.write"
    assert keeps_nothing.decision is reads.decision is Decision.ALLOW


def test_private_mode_still_switches_a_lamp(
    engine: DefaultPermissionEngine, privacy: EffectPrivacy
) -> None:
    privacy.private_session = True
    assert engine.preview(request(spec("home.light", Risk.MEDIUM))).decision is Decision.CONFIRM


def test_a_kept_answer_asks_in_a_conversation_with_foreign_content(
    engine: DefaultPermissionEngine,
) -> None:
    engine.mark_tainted("chat:a", "text of a web page")
    asked = engine.preview(
        request(spec("example.note", network=False, persists_content=True), conversation="chat:a")
    )
    assert (asked.decision, asked.rule_id) == (Decision.CONFIRM, "taint.memory_write")


# ---- pictures and sound --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name", ["browser.screenshot", "obs.screenshot", "rl.calibrate", "creative.screenshot.analyze"]
)
def test_a_picture_of_the_screen_follows_the_screen_rules_whatever_the_name(
    engine: DefaultPermissionEngine, privacy: EffectPrivacy, name: str
) -> None:
    call = request(spec(name, Risk.READ))
    privacy.capture_disabled = frozenset({"screen"})
    assert engine.preview(call).rule_id == "privacy.capture.screen"

    privacy.capture_disabled = frozenset()
    privacy.zone_active = True
    assert engine.preview(call).rule_id == "privacy.zone_active"


@pytest.mark.parametrize("kind", ["screen", "camera", "microphone"])
def test_a_declared_capture_is_refused_when_that_kind_is_off(
    engine: DefaultPermissionEngine, privacy: EffectPrivacy, kind: str
) -> None:
    privacy.capture_disabled = frozenset({kind})
    call = request(spec("example.look", Risk.READ, network=False, captures=kind))
    assert engine.preview(call).rule_id == f"privacy.capture.{kind}"


def test_private_and_offline_take_no_picture_through_another_tool(
    engine: DefaultPermissionEngine, privacy: EffectPrivacy
) -> None:
    privacy.mode = PrivacyMode.OFFLINE
    result = engine.preview(request(spec("obs.screenshot", Risk.READ)))
    assert result.rule_id == "privacy.offline.screen"


# ---- declarations --------------------------------------------------------------------------------


def test_every_tool_of_a_plugin_that_ships_with_nox_is_declared() -> None:
    names = {
        permission.tool
        for path in discover_manifest_paths(PLUGINS)
        for permission in load_manifest(path).permissions
        if not permission.tool.startswith("echo.")
    }
    assert names and names <= set(TOOL_EFFECTS)


# ---- the report says what a call would get -------------------------------------------------------


@pytest.mark.parametrize("mode", list(PrivacyMode))
async def test_the_report_and_the_call_agree(
    registry: ToolRegistry,
    engine: DefaultPermissionEngine,
    audit: Any,
    bus: Any,
    killswitch: Any,
    privacy: EffectPrivacy,
    mode: PrivacyMode,
) -> None:
    registry.register(spec("example.unknown", Risk.READ))
    registry.register(spec("example.remote", Risk.READ, network=True))
    registry.register(spec("example.local", Risk.READ, network=False))
    registry.register(spec("obs.screenshot", Risk.READ))
    privacy.mode = mode
    executor = ToolExecutor(registry, engine, audit, bus, killswitch)

    report = build_report(tools=registry, engine=engine, mode="companion", privacy_mode=mode.value)

    for capability in report.capabilities:
        result = await executor.call("companion", capability.name, {}, mode="companion")
        assert result.decision == capability.decision.value, capability.name


# ---- "remember" is offered only where it does something ------------------------------------------


def _asked(risk: Risk, conversation: str) -> PermissionRequest:
    return request(
        spec("example.act", risk, network=False, persists_content=False),
        conversation=conversation,
    )


async def test_remember_is_not_offered_when_the_calls_own_result_would_undo_it(
    engine: DefaultPermissionEngine,
) -> None:
    engine.request_confirmation(_asked(Risk.MEDIUM, "chat:a"))
    assert engine.pending_requests()[0].remember_ttl_s == 0


@pytest.mark.parametrize(("risk", "conversation"), [(Risk.MEDIUM, ""), (Risk.LOW, "chat:a")])
async def test_remember_stays_where_it_works(
    engine: DefaultPermissionEngine, risk: Risk, conversation: str
) -> None:
    engine.request_confirmation(_asked(risk, conversation))
    assert engine.pending_requests()[0].remember_ttl_s > 0
