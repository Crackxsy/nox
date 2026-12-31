"""The `file.*` tools behind the real permission engine: a profile's folders hold for routed
calls and for both ends of a move. Temporary folders only; nothing goes to the real bin."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from nox.core.config.files import FilesConfig
from nox.files.tools import register_file_tools
from nox.node.hub.router import core_only_spec, routed_spec
from nox.security.audit import SqliteAuditLog
from nox.security.model import Decision, ProfileRule, Risk
from nox.security.permissions import DefaultPermissionEngine
from nox.tools.registry import CallScope, ToolRegistry, ToolSpec
from tests.unit.fakes import FakeBus
from tests.unit.node.support import FakeRegistry
from tests.unit.tools.conftest import FakeKillSwitch
from tests.unit.tools.test_executor import make_executor


@pytest.fixture
def root(tmp_path: Path) -> Path:
    inside = tmp_path / "files"
    (inside / "erlaubt" / "unter").mkdir(parents=True)
    (inside / "anderswo").mkdir()
    (inside / "erlaubt" / "a.txt").write_text("harmlos", encoding="utf-8")
    (inside / "anderswo" / "b.txt").write_text("auch", encoding="utf-8")
    return inside


def limit(engine: DefaultPermissionEngine, **values: Any) -> None:
    engine._profile = engine.active_profile().model_copy(update=values)  # noqa: SLF001


def build(root: Path, how: str) -> ToolRegistry:
    core = ToolRegistry()
    register_file_tools(core, lambda: FilesConfig(roots=[str(root)]))
    if how == "direct":
        return core
    out = ToolRegistry()
    nodes: Any = FakeRegistry([])
    for name in ("file.read", "file.move"):
        spec = core.get(name)
        assert spec is not None
        if how == "routed":
            out.register(
                routed_spec(
                    name=name,
                    description=spec.description,
                    risk=spec.risk,
                    side_effects=spec.side_effects,
                    registry=nodes,
                    core=spec,
                )
            )
        else:
            out.register(core_only_spec(spec, nodes))
    return out


@pytest.mark.parametrize("how", ["direct", "routed", "core_only"])
@pytest.mark.parametrize("name", ["file.read", "file.move"])
async def test_the_profile_folders_hold_for_every_route(
    root: Path,
    how: str,
    name: str,
    engine: DefaultPermissionEngine,
    audit: SqliteAuditLog,
    bus: FakeBus,
    killswitch: FakeKillSwitch,
) -> None:
    limit(engine, filesystem_roots=[str(root / "erlaubt")])
    executor = make_executor(build(root, how), engine, audit, bus, killswitch)
    source = root / "anderswo" / "b.txt"
    arguments = {"path": str(source)}
    if name == "file.move":
        arguments["to"] = str(root / "erlaubt" / "c.txt")

    result = await executor.call("nox.chat", name, arguments, mode="companion", interactive=False)

    assert result.decision == Decision.DENY.value
    assert source.exists()


@pytest.mark.parametrize("how", ["direct", "routed"])
async def test_the_profile_folders_hold_for_the_destination_of_a_move(
    root: Path,
    how: str,
    engine: DefaultPermissionEngine,
    audit: SqliteAuditLog,
    bus: FakeBus,
    killswitch: FakeKillSwitch,
) -> None:
    allow = ProfileRule(id="t.move", tool="file*", decision=Decision.ALLOW)
    limit(engine, filesystem_roots=[str(root / "erlaubt")], rules=[allow])
    executor = make_executor(build(root, how), engine, audit, bus, killswitch)
    source = root / "erlaubt" / "a.txt"

    result = await executor.call(
        "nox.chat",
        "file.move",
        {"path": str(source), "to": str(root / "anderswo")},
        mode="companion",
    )

    assert result.decision == Decision.DENY.value
    assert source.exists()


async def test_a_rule_for_the_source_folder_does_not_cover_another_destination(
    root: Path,
    engine: DefaultPermissionEngine,
    audit: SqliteAuditLog,
    bus: FakeBus,
    killswitch: FakeKillSwitch,
) -> None:
    pattern = f"{(root / 'erlaubt').as_posix()}/*"
    rule = ProfileRule(id="t.move", tool="file*", target=pattern, decision=Decision.ALLOW)
    limit(engine, rules=[rule])
    executor = make_executor(build(root, "direct"), engine, audit, bus, killswitch)
    source = root / "erlaubt" / "a.txt"

    outside = await executor.call(
        "nox.chat",
        "file.move",
        {"path": str(source), "to": str(root / "anderswo" / "a.txt")},
        mode="companion",
        interactive=False,
    )
    assert outside.ok is False and source.exists()

    inside = await executor.call(
        "nox.chat",
        "file.move",
        {"path": str(source), "to": str(root / "erlaubt" / "unter" / "a.txt")},
        mode="companion",
        interactive=False,
    )
    assert inside.ok is True and not source.exists()


def test_a_core_scope_without_a_target_falls_back_to_the_tools_targets() -> None:
    async def handler(_payload: dict[str, Any]) -> dict[str, Any]:
        return {}

    spec = build(Path.cwd(), "direct").get("file.read")
    assert spec is not None
    bare = ToolSpec(
        name="file.read",
        description="",
        input_model=spec.input_model,
        risk=Risk.READ,
        handler=handler,
        targets=lambda _p: "ziel/ordner",
        scope=lambda _p: CallScope(action="read", risk=Risk.READ),
    )
    nodes: Any = FakeRegistry([])
    routed = routed_spec(
        name="file.read",
        description="",
        risk=Risk.READ,
        side_effects=False,
        registry=nodes,
        core=bare,
    )
    for wrapped in (routed, core_only_spec(bare, nodes)):
        assert wrapped.scope is not None
        assert wrapped.scope({"path": "x", "device": None}).target == "ziel/ordner"


async def test_reading_a_sensitive_file_needs_the_check_of_that_call(
    root: Path,
    engine: DefaultPermissionEngine,
    audit: SqliteAuditLog,
    bus: FakeBus,
    killswitch: FakeKillSwitch,
) -> None:
    secret = root / "erlaubt" / "notiz.txt"
    secret.write_text("passwort: beispiel1234", encoding="utf-8")
    registry = build(root, "direct")
    spec = registry.get("file.read")
    assert spec is not None

    unchecked = await spec.handler({"path": str(secret)})
    assert unchecked["ok"] is False and "sensitive" in unchecked["error"]

    allow = ProfileRule(id="t.read", tool="file*", decision=Decision.ALLOW)
    limit(engine, rules=[allow])
    executor = make_executor(registry, engine, audit, bus, killswitch)
    checked = await executor.call("nox.chat", "file.read", {"path": str(secret)}, mode="companion")
    assert checked.ok is True and checked.data["ok"] is True

    later = await spec.handler({"path": str(secret)})
    assert later["ok"] is False
