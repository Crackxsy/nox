"""A handler that reports its failure as data (`{"ok": False, ...}`) is a failed call: in the
result, in the audit log and in what the model reads."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from nox.ai.tooluse import render_result
from nox.files.ops import write_text
from nox.security.audit import SqliteAuditLog
from nox.security.model import Decision, Risk
from nox.security.permissions import DefaultPermissionEngine
from nox.tools.executor import ERR_FAILED, ToolExecutor, ToolResult, failure_reason
from nox.tools.registry import ToolRegistry, ToolSpec
from tests.unit.fakes import FakeBus
from tests.unit.tools.conftest import FakeKillSwitch
from tests.unit.tools.test_executor import TextInput


async def run_returning(
    answer: dict[str, Any],
    registry: ToolRegistry,
    engine: DefaultPermissionEngine,
    audit: SqliteAuditLog,
    bus: FakeBus,
    killswitch: FakeKillSwitch,
) -> ToolResult:
    async def handler(_arguments: dict[str, Any]) -> dict[str, Any]:
        return answer

    registry.register(
        ToolSpec(
            name="demo.act",
            description="",
            input_model=TextInput,
            risk=Risk.LOW,
            handler=handler,
        )
    )
    executor = ToolExecutor(registry, engine, audit, bus, killswitch)
    return await executor.call("nox.chat", "demo.act", {"text": "x"}, mode="companion")


@pytest.mark.parametrize(
    "answer",
    [
        {"ok": False, "error": "no such file"},
        {"ok": False, "reason": "not found"},
        # What a call routed to a paired device answers when it did not run.
        {"error": "device_offline", "device": "Kitchen"},
    ],
)
async def test_a_reported_failure_is_a_failed_call(
    answer: dict[str, Any],
    registry: ToolRegistry,
    engine: DefaultPermissionEngine,
    audit: SqliteAuditLog,
    bus: FakeBus,
    killswitch: FakeKillSwitch,
) -> None:
    result = await run_returning(answer, registry, engine, audit, bus, killswitch)
    assert result.ok is False
    assert result.error == ERR_FAILED
    assert result.decision == Decision.ALLOW.value
    assert result.data == answer
    assert audit.entries()[-1].result == "failed"


@pytest.mark.parametrize(
    "answer",
    [{"ok": True}, {"text": "hi"}, {"ok": True, "error": "old"}, {"error": ""}, {"error": None}],
)
async def test_an_answer_without_a_failure_stays_ok(
    answer: dict[str, Any],
    registry: ToolRegistry,
    engine: DefaultPermissionEngine,
    audit: SqliteAuditLog,
    bus: FakeBus,
    killswitch: FakeKillSwitch,
) -> None:
    result = await run_returning(answer, registry, engine, audit, bus, killswitch)
    assert result.ok is True
    assert result.error is None
    assert audit.entries()[-1].result == "ok"


async def test_a_rejected_file_write_is_recorded_as_failed(
    tmp_path: Path,
    registry: ToolRegistry,
    engine: DefaultPermissionEngine,
    audit: SqliteAuditLog,
    bus: FakeBus,
    killswitch: FakeKillSwitch,
) -> None:
    async def handler(arguments: dict[str, Any]) -> dict[str, Any]:
        return await write_text(
            str(tmp_path / "note.txt"), arguments["text"], [str(tmp_path)], max_bytes=1
        )

    registry.register(
        ToolSpec(
            name="file.write",
            description="",
            input_model=TextInput,
            risk=Risk.LOW,
            handler=handler,
        )
    )
    executor = ToolExecutor(registry, engine, audit, bus, killswitch)
    result = await executor.call("nox.chat", "file.write", {"text": "too long"}, mode="companion")
    assert result.ok is False
    assert audit.entries()[-1].result == "failed"


def test_the_model_reads_why_a_call_failed_as_data() -> None:
    text = render_result("demo.act", ok=False, data={"reason": "not found"}, error=ERR_FAILED)
    assert text.startswith("demo.act did not work: tool.error")
    assert "[[DATA" in text and "not found" in text


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({"ok": False, "error": "no such file"}, "no such file"),
        ({"ok": False, "reason": "not found"}, "not found"),
        ({"ok": False}, ERR_FAILED),
        (None, ERR_FAILED),
    ],
)
def test_failure_reason(data: dict[str, Any] | None, expected: str) -> None:
    result = ToolResult(ok=False, data=data, error=ERR_FAILED)
    assert failure_reason(result) == expected
