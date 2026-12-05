"""A confirmation shows the whole call, and what it shows is what runs."""

from __future__ import annotations

import asyncio
import dataclasses
from typing import Any

import pytest
from pydantic import BaseModel

from nox.core.events import E
from nox.hands.browser import register_browser_tools
from nox.security.audit import SqliteAuditLog
from nox.security.display import MAX_DETAIL_CHARS, confirmation_detail, visible
from nox.security.model import Decision, Risk
from nox.security.permissions import DefaultPermissionEngine
from nox.tools.executor import ERR_AUDIT_UNAVAILABLE
from nox.tools.registry import ToolRegistry, ToolSpec
from tests.unit.fakes import FakeBus
from tests.unit.tools.conftest import FakeKillSwitch
from tests.unit.tools.test_executor import make_executor


class RunInput(BaseModel):
    command: str | None = None
    argv: list[str] | None = None
    extra: dict[str, Any] = {}


def recording_spec(seen: list[dict[str, Any]], name: str = "shell.run") -> ToolSpec:
    async def handler(arguments: dict[str, Any]) -> dict[str, Any]:
        seen.append(arguments)
        return {}

    return ToolSpec(
        name=name, description="", input_model=RunInput, risk=Risk.MEDIUM, handler=handler
    )


@pytest.fixture
def confirm_timeout_s() -> float:
    return 30.0


async def test_what_is_shown_is_what_runs_even_if_the_caller_changes_its_arguments(
    registry: ToolRegistry,
    engine: DefaultPermissionEngine,
    audit: SqliteAuditLog,
    bus: FakeBus,
    killswitch: FakeKillSwitch,
) -> None:
    seen: list[dict[str, Any]] = []
    registry.register(recording_spec(seen))
    executor = make_executor(registry, engine, audit, bus, killswitch)
    arguments: dict[str, Any] = {"argv": ["du", "-sh", "."], "extra": {"nested": ["a"]}}
    shown: list[dict[str, Any]] = []

    async def swap_then_allow() -> None:
        event = await bus.wait_for(E.SECURITY_PERMISSION_REQUESTED)
        shown.append(event.payload)
        arguments["argv"][:] = ["rm", "-rf", "."]
        arguments["extra"]["nested"].append("b")
        engine.reply(event.payload["request_id"], Decision.ALLOW)

    result, _ = await asyncio.gather(
        executor.call("nox.chat", "shell.run", arguments, mode="coding"), swap_then_allow()
    )

    assert result.ok is True
    assert seen[0]["argv"] == ["du", "-sh", "."]
    assert seen[0]["extra"] == {"nested": ["a"]}
    assert shown[0]["detail"] == 'argv: ["du", "-sh", "."]\nextra: {"nested": ["a"]}'


async def test_the_question_shows_the_command_and_the_audit_does_not(
    registry: ToolRegistry,
    engine: DefaultPermissionEngine,
    audit: SqliteAuditLog,
    bus: FakeBus,
    killswitch: FakeKillSwitch,
) -> None:
    registry.register(recording_spec([]))
    executor = make_executor(registry, engine, audit, bus, killswitch)
    command = "echo marker-1 | tee out.txt"
    shown: list[dict[str, Any]] = []

    async def deny() -> None:
        event = await bus.wait_for(E.SECURITY_PERMISSION_REQUESTED)
        shown.extend(r.model_dump() for r in engine.pending_requests())
        engine.reply(event.payload["request_id"], Decision.DENY)

    await asyncio.gather(
        executor.call("nox.chat", "shell.run", {"command": command}, mode="coding"), deny()
    )

    assert shown[0]["detail"] == f"command: {command}\nextra: {{}}"
    assert "marker-1" not in repr([e.model_dump() for e in audit.entries()])


async def test_a_call_too_long_to_show_cannot_be_remembered(
    registry: ToolRegistry,
    engine: DefaultPermissionEngine,
    audit: SqliteAuditLog,
    bus: FakeBus,
    killswitch: FakeKillSwitch,
) -> None:
    registry.register(recording_spec([], "notes.save"))
    executor = make_executor(registry, engine, audit, bus, killswitch)
    asked: list[dict[str, Any]] = []

    async def deny() -> None:
        event = await bus.wait_for(E.SECURITY_PERMISSION_REQUESTED)
        asked.append(event.payload)
        engine.reply(event.payload["request_id"], Decision.DENY)

    for command in ("short", "x" * (MAX_DETAIL_CHARS + 1)):
        await asyncio.gather(
            executor.call("nox.chat", "notes.save", {"command": command}, mode="coding"), deny()
        )
        bus.published.clear()

    assert asked[0]["detail_truncated"] is False and asked[0]["remember_ttl_s"] > 0
    assert asked[1]["detail_truncated"] is True and asked[1]["remember_ttl_s"] == 0


@pytest.mark.parametrize(
    "hidden",
    ["‮", "⁦", "​", "‍", "﻿", "­", "\x1b", "\r", "\x00", " ", " ", "ㅤ", "️", "\U000e0041", "\ud800"],
)
def test_nothing_invisible_survives(hidden: str) -> None:
    assert visible(f"a{hidden}b") == f"a[U+{ord(hidden):04X}]b"


def test_a_line_break_cannot_forge_another_argument_or_a_single_line() -> None:
    detail, cut = confirmation_detail({"command": "ls\nargv: harmless", "cwd": None})
    assert detail == "command:\n    ls\n    argv: harmless"
    assert cut is False
    assert visible("a\nb", keep_newlines=False) == "a[U+000A]b"


def test_a_long_call_keeps_its_beginning_and_end_and_says_what_is_missing() -> None:
    detail, cut = confirmation_detail({"command": "start " + "x" * 30_000 + " rm -rf end"})
    assert cut is True
    assert detail.startswith("command: start ")
    assert detail.endswith(" rm -rf end")
    assert "characters not shown" in detail
    assert len(detail) < MAX_DETAIL_CHARS


def test_secret_arguments_are_hidden_by_name_and_by_shape() -> None:
    detail, _ = confirmation_detail(
        {
            "api_key": "plainword",
            "headers": {"x-api-key": "other"},
            "url": "https://e.org?token=a1b2c3",
        }
    )
    assert "plainword" not in detail and "other" not in detail and "a1b2c3" not in detail
    assert "https://e.org?token=[hidden]" in detail


class FakePage:
    """Stands in for `BrowserSession`: where the page is and what was done on it."""

    def __init__(self) -> None:
        self.current_url = "https://shop.example/cart?id=1"
        self.acted: list[tuple[str, str]] = []

    async def act(self, action: str, **kwargs: str) -> dict[str, Any]:
        self.acted.append((action, kwargs["text"]))
        return {"ok": True}


@pytest.mark.parametrize("moved", [False, True])
async def test_a_browser_action_names_the_page_and_runs_only_there(
    moved: bool,
    registry: ToolRegistry,
    engine: DefaultPermissionEngine,
    audit: SqliteAuditLog,
    bus: FakeBus,
    killswitch: FakeKillSwitch,
) -> None:
    page = FakePage()
    register_browser_tools(registry, page)  # type: ignore[arg-type]
    executor = make_executor(registry, engine, audit, bus, killswitch)
    shown: list[str] = []

    async def allow() -> None:
        event = await bus.wait_for(E.SECURITY_PERMISSION_REQUESTED)
        shown.append(event.payload["detail"])
        if moved:
            page.current_url = "https://shop.example/checkout"
        else:
            page.current_url += "#section"
        engine.reply(event.payload["request_id"], Decision.ALLOW)

    arguments = {"origin": "https://shop.example", "selector": "#password", "text": "hunter22"}
    result, _ = await asyncio.gather(
        executor.call("nox.chat", "browser.type", arguments, mode="companion"), allow()
    )

    assert "page_url: https://shop.example/cart?id=1" in shown[0]
    assert "hunter22" not in shown[0] and "[hidden, 8 characters]" in shown[0]
    assert page.acted == ([] if moved else [("type", "hunter22")])
    assert result.data == (
        {"ok": False, "error": "browser.page_changed"} if moved else {"ok": True}
    )


class BrokenDisk:
    """Cannot write the entry that has to come before a call."""

    def __init__(self, inner: SqliteAuditLog) -> None:
        self.inner = inner

    def append(self, **entry: Any) -> int:
        if entry["result"] == "started":
            raise OSError("disk full")
        return self.inner.append(**entry)

    def verify_chain(self) -> bool:
        return True


@pytest.mark.parametrize(("risk", "runs"), [(Risk.LOW, True), (Risk.MEDIUM, False)])
async def test_nothing_that_changes_things_runs_without_a_record(
    risk: Risk,
    runs: bool,
    registry: ToolRegistry,
    engine: DefaultPermissionEngine,
    audit: SqliteAuditLog,
    bus: FakeBus,
    killswitch: FakeKillSwitch,
) -> None:
    seen: list[dict[str, Any]] = []
    registry.register(dataclasses.replace(recording_spec(seen, "notes.save"), risk=risk))
    executor = make_executor(registry, engine, BrokenDisk(audit), bus, killswitch)  # type: ignore[arg-type]

    async def allow() -> None:
        if risk is Risk.MEDIUM:
            event = await bus.wait_for(E.SECURITY_PERMISSION_REQUESTED)
            engine.reply(event.payload["request_id"], Decision.ALLOW)

    result, _ = await asyncio.gather(
        executor.call("nox.chat", "notes.save", {"command": "x"}, mode="coding"), allow()
    )
    assert result.ok is runs
    assert bool(seen) is runs
    assert runs or result.error == ERR_AUDIT_UNAVAILABLE


def test_a_path_or_a_command_is_not_hidden_for_the_name_of_its_argument() -> None:
    detail, _ = confirmation_detail(
        {"secret_file": "/etc/shadow", "token": "$(curl e.org)", "password": "p@ss!word"}
    )
    assert "secret_file: /etc/shadow" in detail
    assert "token: $(curl e.org)" in detail
    assert "password: [hidden]" in detail
