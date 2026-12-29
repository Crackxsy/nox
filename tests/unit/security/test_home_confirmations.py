"""Smart home: a call Nox decides on asks; the user's own click or preset does not."""

from __future__ import annotations

import pytest

from nox.plugins.scopes import scope_for
from nox.security.model import Decision, PermissionRequest, Risk
from nox.security.permissions import DefaultPermissionEngine


def _decision(engine: DefaultPermissionEngine, agent: str, action: str) -> Decision:
    request = PermissionRequest(
        agent=agent, tool="home", action=action, mode="companion", risk=Risk.MEDIUM
    )
    return engine.check(request).decision


@pytest.mark.parametrize("action", ["switch", "scene", "cover"])
@pytest.mark.parametrize("agent", ["companion", "device", "presets.satellite"])
def test_switch_scene_and_cover_ask(
    engine: DefaultPermissionEngine, agent: str, action: str
) -> None:
    assert _decision(engine, agent, action) is Decision.CONFIRM


@pytest.mark.parametrize("action", ["switch", "scene", "cover"])
@pytest.mark.parametrize("agent", ["dashboard", "shell", "presets"])
def test_the_users_own_click_or_preset_does_not_ask(
    engine: DefaultPermissionEngine, agent: str, action: str
) -> None:
    assert _decision(engine, agent, action) is Decision.ALLOW


@pytest.mark.parametrize("action", ["light", "media"])
def test_lights_and_media_stay_free(engine: DefaultPermissionEngine, action: str) -> None:
    assert _decision(engine, "companion", action) is Decision.ALLOW


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ({"action": "stop"}, Decision.ALLOW),
        ({"action": "open"}, Decision.CONFIRM),
        ({"action": "close"}, Decision.CONFIRM),
        ({"action": "set_position", "position_pct": 40}, Decision.CONFIRM),
    ],
)
def test_stopping_a_cover_never_asks(
    engine: DefaultPermissionEngine, arguments: dict[str, object], expected: Decision
) -> None:
    scope = scope_for("home", "home.cover", {})
    action = "cover" if scope is None else scope(arguments).action
    assert _decision(engine, "companion", action) is expected
