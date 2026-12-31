"""After an emergency stop plugins come back; a worker that never registers does not stay
"starting"; a plugin call names what it acts on."""

from __future__ import annotations

from pathlib import Path

from nox.core.events import E, Event
from nox.plugins.manager import PluginState, PluginToolDeclaration
from nox.security.model import Decision, PermissionRequest, PermissionResult, Risk

from .conftest import FakeEngine, write_manifest
from .test_lifecycle import build, wait_until


async def test_resume_starts_the_stopped_plugins_again(plugins_dir: Path) -> None:
    write_manifest(plugins_dir, "demo")
    built = build(plugins_dir)
    try:
        await built.manager.start()
        await built.register()
        await built.manager.stop_all("kill_switch", ack_timeout_s=0.05)
        await built.bus.publish(Event(name=E.SYSTEM_STARTED, payload={"resumed": True}))
        await wait_until(lambda: len(built.processes) == 2)
        assert built.manager.state_of("demo") is PluginState.SPAWNED
    finally:
        await built.manager.stop("test")


async def test_resume_starts_a_plugin_the_stop_kept_from_starting(plugins_dir: Path) -> None:
    write_manifest(plugins_dir, "demo")
    built = build(plugins_dir)
    engaged = {"value": True}
    built.manager._safe_mode = lambda: engaged["value"]  # type: ignore[assignment]
    try:
        await built.manager.start()
        engaged["value"] = False
        await built.bus.publish(Event(name=E.SYSTEM_STARTED, payload={"resumed": True}))
        await wait_until(lambda: len(built.processes) == 1)
    finally:
        await built.manager.stop("test")


async def test_resume_leaves_a_plugin_the_user_switched_off(plugins_dir: Path) -> None:
    write_manifest(plugins_dir, "demo")
    built = build(plugins_dir)
    try:
        await built.manager.start()
        await built.manager.disable("demo")
        await built.bus.publish(Event(name=E.SYSTEM_STARTED, payload={"resumed": True}))
        assert len(built.processes) == 1
    finally:
        await built.manager.stop("test")


async def test_a_worker_that_never_registers_fails(plugins_dir: Path) -> None:
    write_manifest(plugins_dir, "demo")
    built = build(plugins_dir, register_timeout_s=0.05)
    try:
        await built.manager.start()
        await wait_until(lambda: built.manager.state_of("demo") is PluginState.FAILED)
        assert built.processes[0].terminated
        assert "register" in built.manager.records()["demo"].reason
    finally:
        await built.manager.stop("test")


async def test_a_declared_target_argument_becomes_the_tool_target(plugins_dir: Path) -> None:
    write_manifest(
        plugins_dir,
        "demo",
        permissions=[{"tool": "demo.ping", "risk": "medium", "target": "entity_ids"}],
    )
    built = build(plugins_dir)
    try:
        await built.manager.start()
        await built.register(tools=[PluginToolDeclaration(name="demo.ping", risk=Risk.MEDIUM)])
        spec = built.manager.tools.get("demo.ping")
        assert spec.targets is not None
        assert spec.targets({"entity_ids": ["light.b", "light.a"]}) == "light.b, light.a"
        assert spec.targets({}) == ""
    finally:
        await built.manager.stop("test")


def test_every_shipped_tool_with_a_subject_declares_it() -> None:
    from nox.plugins.manifest import load_manifest

    root = Path(__file__).resolve().parents[3] / "plugins"
    expected = {
        "home": {
            "home.light": "entity_ids",
            "home.switch": "entity_ids",
            "home.media": "entity_ids",
            "home.climate": "entity_ids",
            "home.cover": "entity_ids",
            "home.scene": "entity_id",
            "home.script": "entity_id",
            "home.automation.trigger": "entity_id",
        },
        "obs": {"obs.scene.switch": "target"},
        "coding": {"coding.session.start": "target"},
        "telegram": {"telegram.send": "chat_id"},
    }
    for plugin_id, tools in expected.items():
        manifest = load_manifest(root / plugin_id / "manifest.yaml", expected_id=plugin_id)
        for tool, argument in tools.items():
            permission = manifest.declares_tool(tool)
            assert permission is not None and permission.target == argument, tool


async def test_every_item_of_a_list_target_is_judged_on_its_own(plugins_dir: Path) -> None:
    seen: list[str] = []

    class Engine(FakeEngine):
        def check(self, request: PermissionRequest) -> PermissionResult:
            seen.append(request.target)
            result = super().check(request)
            if request.target == "light.locked":
                return result.model_copy(update={"decision": Decision.DENY})
            return result

    write_manifest(
        plugins_dir,
        "demo",
        permissions=[{"tool": "demo.ping", "risk": "medium", "target": "entity_ids"}],
    )
    built = build(plugins_dir, engine=Engine())
    try:
        await built.manager.start()
        await built.register(tools=[PluginToolDeclaration(name="demo.ping", risk=Risk.MEDIUM)])
        result = await built.manager._executor.call(
            "assistant",
            "demo.ping",
            {"entity_ids": ["light.a", "light.locked"]},
            mode="companion",
        )
        assert result.ok is False
        assert seen == ["light.a", "light.locked"]
        assert built.tool_audit.entries[-1]["target"] == "light.a, light.locked"
        assert not [r for r in built.hub.requests if r[1] == "tool.call"]
    finally:
        await built.manager.stop("test")
