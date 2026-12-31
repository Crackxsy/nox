"""Removing a self-built skill is the user's decision, not only the model's."""

from __future__ import annotations

from typing import Any, cast

from nox.security.model import Decision
from nox.security.permissions import DefaultPermissionEngine
from nox.skills.tools import register_skill_tools
from nox.tools.registry import ToolRegistry
from nox.tools.requests import build_request


def test_removing_a_skill_asks_first_and_is_never_remembered(
    engine: DefaultPermissionEngine,
) -> None:
    registry = ToolRegistry()
    register_skill_tools(registry, cast(Any, object()), lambda: ((), ()))
    spec = registry.get("skill.remove")
    assert spec is not None

    request = build_request(spec, {"id": "dice"}, agent="companion", mode="companion")

    assert engine.preview(request).decision is Decision.CONFIRM
    assert not request.rememberable
