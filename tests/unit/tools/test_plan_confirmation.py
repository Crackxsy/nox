"""The question before a plan starts shows every step, its target and its risk."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from nox.core.events import E
from nox.plans.book import PlanBook
from nox.security.audit import SqliteAuditLog
from nox.security.model import Decision
from nox.security.permissions import DefaultPermissionEngine
from tests.unit.fakes import FakeBus
from tests.unit.plans.doubles import FakeQueue, FakeTasks
from tests.unit.plans.test_approval_view import MADE_UP, propose, step, tools
from tests.unit.tools.conftest import FakeKillSwitch
from tests.unit.tools.test_executor import make_executor


async def test_the_confirmation_lists_every_step_with_target_and_risk(
    engine: DefaultPermissionEngine,
    audit: SqliteAuditLog,
    bus: FakeBus,
    killswitch: FakeKillSwitch,
) -> None:
    book = PlanBook(queue=FakeQueue(), tasks=FakeTasks())
    registry = tools(book)
    answer = await propose(
        registry, step(path="eins.txt", password=MADE_UP), step(path="zwei.txt")
    )
    executor = make_executor(registry, engine, audit, bus, killswitch)
    shown: list[dict[str, Any]] = []

    async def deny() -> None:
        event = await bus.wait_for(E.SECURITY_PERMISSION_REQUESTED)
        shown.append(event.payload)
        engine.reply(event.payload["request_id"], Decision.DENY)

    await asyncio.gather(
        executor.call("nox.chat", "plans.start", {"plan": answer["plan"]["id"]}, mode="coding"),
        deny(),
    )

    detail = shown[0]["detail"]
    for text in ("step 1", "step 2", "file.write", "medium", "eins.txt", "zwei.txt"):
        assert text in detail
    assert MADE_UP not in detail
    assert shown[0]["detail_masked"] is True


@pytest.fixture
def confirm_timeout_s() -> float:
    return 30.0


async def test_a_dialog_that_only_adds_the_steps_claims_nothing_hidden(
    engine: DefaultPermissionEngine,
    audit: SqliteAuditLog,
    bus: FakeBus,
    killswitch: FakeKillSwitch,
) -> None:
    book = PlanBook(queue=FakeQueue(), tasks=FakeTasks())
    registry = tools(book)
    answer = await propose(registry, step(path="eins.txt"))
    executor = make_executor(registry, engine, audit, bus, killswitch)
    shown: list[dict[str, Any]] = []

    async def deny() -> None:
        event = await bus.wait_for(E.SECURITY_PERMISSION_REQUESTED)
        shown.append(event.payload)
        engine.reply(event.payload["request_id"], Decision.DENY)

    await asyncio.gather(
        executor.call("nox.chat", "plans.start", {"plan": answer["plan"]["id"]}, mode="coding"),
        deny(),
    )

    assert shown[0]["detail_masked"] is False
