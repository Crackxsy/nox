"""A plugin Nox does not ship cannot get past the privacy modes by declaring no egress: without
the sandbox nothing holds its process to that list."""

from __future__ import annotations

from pathlib import Path

import pytest

from nox.core.state import PrivacyMode
from nox.plugins.manager import PluginToolDeclaration
from nox.security.model import Decision, Risk
from nox.security.permissions import DefaultPermissionEngine
from nox.tools.requests import build_request
from tests.unit.plugins.conftest import write_manifest
from tests.unit.plugins.test_lifecycle import build

from .test_tool_effects import EffectPrivacy


@pytest.fixture
def privacy() -> EffectPrivacy:
    return EffectPrivacy()


@pytest.mark.parametrize("mode", [PrivacyMode.OFFLINE, PrivacyMode.PRIVATE])
async def test_a_foreign_coding_session_stays_blocked(
    tmp_path: Path, engine: DefaultPermissionEngine, privacy: EffectPrivacy, mode: PrivacyMode
) -> None:
    write_manifest(
        tmp_path,
        "coding",
        permissions=[{"tool": "coding.session.start", "risk": "medium"}],
        events={"emits": [], "listens": []},
        network={"egress": []},
    )
    built = build(tmp_path, enabled=["coding"])
    try:
        await built.manager.start()
        await built.register(
            "coding",
            tools=[PluginToolDeclaration(name="coding.session.start", risk=Risk.MEDIUM)],
        )
        spec = built.manager.tools.get("coding.session.start")
    finally:
        await built.manager.stop("test")
    privacy.mode = mode

    result = engine.preview(build_request(spec, {}, agent="companion", mode="companion"))

    assert (result.decision, result.rule_id) == (Decision.DENY, f"privacy.{mode.value}.cloud")
