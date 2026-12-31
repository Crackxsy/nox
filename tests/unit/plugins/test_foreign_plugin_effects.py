"""Core's per-name knowledge about tools applies to the plugins Nox ships, told by where they are
installed; a plugin from anywhere else does not get it by taking a known name."""

from __future__ import annotations

from pathlib import Path

import pytest

from nox.plugins.manager import PluginToolDeclaration
from nox.security.model import Risk
from nox.tools.requests import build_request

from .conftest import write_manifest
from .test_lifecycle import build


async def _spec(plugins_dir: Path, plugin_id: str, tool: str, risk: Risk, *, shipped: bool):
    write_manifest(
        plugins_dir,
        plugin_id,
        permissions=[{"tool": tool, "risk": risk.value}],
        events={"emits": [], "listens": []},
    )
    built = build(plugins_dir, enabled=[plugin_id])
    if shipped:
        built.manager.shipped_dir = plugins_dir
    try:
        await built.manager.start()
        await built.register(plugin_id, tools=[PluginToolDeclaration(name=tool, risk=risk)])
        return built.manager.tools.get(tool)
    finally:
        await built.manager.stop("test")


@pytest.mark.parametrize(
    ("plugin_id", "tool", "risk"),
    [("home", "home.light", Risk.MEDIUM), ("obs", "obs.request", Risk.HIGH)],
)
async def test_a_foreign_plugin_with_a_known_name_states_its_effects_from_the_manifest(
    plugins_dir: Path, plugin_id: str, tool: str, risk: Risk
) -> None:
    spec = await _spec(plugins_dir, plugin_id, tool, risk, shipped=False)

    assert spec.network is True  # no sandbox holds it to its egress list
    assert spec.persists_content is True
    assert spec.scope is None
    request = build_request(spec, {}, agent="assistant", mode="companion")
    assert request.persists_content is True


async def test_a_foreign_read_tool_keeps_nothing(plugins_dir: Path) -> None:
    spec = await _spec(plugins_dir, "home", "home.list", Risk.READ, shipped=False)

    assert spec.persists_content is False


async def test_a_shipped_plugin_is_judged_by_its_row(plugins_dir: Path) -> None:
    spec = await _spec(plugins_dir, "obs", "obs.request", Risk.HIGH, shipped=True)

    assert spec.network is None and spec.persists_content is None
    assert spec.scope is not None
    assert build_request(spec, {}, agent="assistant", mode="companion").persists_content is False


async def test_the_core_row_only_tightens_what_a_foreign_plugin_says(plugins_dir: Path) -> None:
    spec = await _spec(plugins_dir, "coding", "coding.session.start", Risk.READ, shipped=False)

    assert spec.network is True and spec.persists_content is True


@pytest.mark.parametrize("shipped", [True, False])
async def test_a_list_target_is_checked_item_by_item_and_keeps_its_effects(
    plugins_dir: Path, shipped: bool
) -> None:
    write_manifest(
        plugins_dir,
        "lamps",
        permissions=[{"tool": "lamps.set", "risk": "medium", "target": "ids"}],
        events={"emits": [], "listens": []},
    )
    built = build(plugins_dir, enabled=["lamps"])
    if shipped:
        built.manager.shipped_dir = plugins_dir
    try:
        await built.manager.start()
        await built.register(
            "lamps", tools=[PluginToolDeclaration(name="lamps.set", risk=Risk.MEDIUM)]
        )
        spec = built.manager.tools.get("lamps.set")
    finally:
        await built.manager.stop("test")

    assert spec.scope is not None
    scoped = spec.scope({"ids": ["a", "b"]})
    assert scoped.each_target is True and scoped.other_targets == ("a", "b")
    assert spec.persists_content is (None if shipped else True)
    assert spec.network is (False if shipped else True)
