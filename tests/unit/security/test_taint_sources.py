"""Where untrusted words reach a conversation without a tool result: note text in the prompt, a
plan carried into the background, pasted text answered by a shortcut - and what stays closed on
air."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from nox.ai.tooluse import OfferedTool
from nox.core.config.files import FilesConfig
from nox.core.orchestrator import TurnContext
from nox.core.toolloop import REFUSED_ON_AIR, ToolLoop
from nox.files.tools import register_file_tools
from nox.memory.capture import heard_only_trusted_words, note_conversation_words, turn_origin
from nox.memory.tools import register_memory_tools
from nox.node.hub.install.routes import _hand_specs, install_routes
from nox.plans.book import PlanBook
from nox.plans.model import Plan, Taint
from nox.plans.runner import plan_handler
from nox.plans.tools import register_plan_tools
from nox.pm.tools import register_pm_tools
from nox.security.model import Decision, PermissionRequest, Risk, TemporaryGrant
from nox.security.permissions import DefaultPermissionEngine
from nox.security.taint import current_conversation
from nox.tools.registry import ToolRegistry
from tests.unit.fakes import MutableClock, make_orchestrator
from tests.unit.node.support import FakeRegistry
from tests.unit.plans.doubles import FakeQueue, FakeTasks, plan

QUESTION = "Erzähl mir etwas über Leuchttürme"


class _Outcome(BaseModel):
    ok: bool = True
    data: dict[str, Any] | None = None
    error: str | None = None


def _req(name: str, conversation: str, risk: Risk = Risk.LOW, **kw: Any) -> PermissionRequest:
    tool, _, action = name.partition(".")
    return PermissionRequest(
        agent="companion",
        tool=tool,
        action=action,
        mode="companion",
        risk=risk,
        conversation=conversation,
        **kw,
    )


def _loop(engine: DefaultPermissionEngine | None = None, *names: str) -> ToolLoop:
    async def call(name: str, arguments: dict[str, Any]) -> _Outcome:
        return _Outcome()

    offered = [OfferedTool(name=n, description=n, schema={}, private_content=True) for n in names]
    loop = ToolLoop(offer=lambda: offered, call=call)
    if engine is not None:
        loop.note_text = engine.mark_note_text
        loop.taint = engine.mark_tainted
    return loop


# -- note text in the prompt --------------------------------------------------------------------


@pytest.mark.parametrize("name", ["memory.write", "vault.append_inbox"])
def test_note_text_makes_saving_ask(engine: DefaultPermissionEngine, name: str) -> None:
    before = engine.check(_req(name, "chat:a"))
    engine.mark_note_text("chat:a")
    after = engine.check(_req(name, "chat:a"))

    assert before.decision is Decision.ALLOW
    assert after.decision is Decision.CONFIRM


def test_note_text_leaves_everything_else_quiet(engine: DefaultPermissionEngine) -> None:
    engine.mark_note_text("chat:a")

    result = engine.check(_req("web.search", "chat:a", network=True))

    assert result.decision is Decision.ALLOW
    assert not engine.is_tainted("chat:a")
    assert engine.check(_req("memory.write", "chat:b")).decision is Decision.ALLOW
    engine.clear_taint("chat:a")
    assert engine.check(_req("memory.write", "chat:a")).decision is Decision.ALLOW


def test_a_remembered_grant_does_not_save_past_note_text(
    engine: DefaultPermissionEngine, grants: Any, clock: MutableClock
) -> None:
    grants.add(
        TemporaryGrant(
            grant_id="g1",
            scope="session:memory/*",
            max_risk=Risk.MEDIUM,
            expires_at=clock() + timedelta(hours=1),
        )
    )
    before = engine.check(_req("memory.write", "chat:a", Risk.MEDIUM))
    engine.mark_note_text("chat:a")
    after = engine.check(_req("memory.write", "chat:a", Risk.MEDIUM))

    assert before.rule_id == "grant.session:memory/*"
    assert after.decision is Decision.CONFIRM


@pytest.mark.parametrize(
    ("mode", "notes", "expected"),
    [("companion", True, True), ("companion", False, False), ("stream", True, False)],
)
async def test_a_turn_with_note_text_marks_its_conversation(
    engine: DefaultPermissionEngine, mode: str, notes: bool, expected: bool
) -> None:
    orch = make_orchestrator()[0]
    orch.tool_loop = _loop(engine)
    await orch.state.update("assistant.mode", mode)

    async def context(_text: str) -> TurnContext:
        return TurnContext(block="[note:a.md#1] Alex Beispiel", items=1, notes=notes)

    orch.context_provider = context
    await orch.start()

    turn = await orch.handle_text(QUESTION, speak=False)

    saved = engine.check(_req("memory.write", turn.conversation))
    assert (saved.decision is Decision.CONFIRM) is expected
    await orch.stop()


# -- plans ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("level", ["notes", "untrusted"])
async def test_a_proposed_plan_keeps_the_burden(level: Taint) -> None:
    book = PlanBook(queue=FakeQueue(), tasks=FakeTasks())
    registry = ToolRegistry()
    register_plan_tools(registry, book, burden=lambda: level)

    spec = registry.get("plans.propose")
    assert spec is not None
    await spec.handler({"title": "Merken", "steps": [{"tool": "plans.waiting"}], "taint": ""})

    assert book.waiting()[0].taint == level


async def test_starting_adds_the_burden_and_never_removes_it() -> None:
    queue = FakeQueue()
    book = PlanBook(queue=queue, tasks=FakeTasks())
    book.propose(plan("p1"))
    book.propose(plan("p2").model_copy(update={"taint": "untrusted"}))

    await book.start("p1", taint="notes")
    await book.start("p2")

    assert [payload["taint"] for _, payload in queue.submitted] == ["notes", "untrusted"]


@pytest.mark.parametrize("level", ["notes", "untrusted"])
async def test_saving_steps_of_a_burdened_plan_ask(
    engine: DefaultPermissionEngine, level: Taint
) -> None:
    decisions: list[Decision] = []

    async def call(name: str, arguments: dict[str, Any]) -> _Outcome:
        decisions.append(engine.check(_req(name, current_conversation())).decision)
        return _Outcome()

    def mark(conversation: str, taint: str) -> None:
        if taint == "notes":
            engine.mark_note_text(conversation)
        else:
            engine.mark_tainted(conversation)

    proposed = Plan.model_validate(
        {
            "id": "p1",
            "title": "Merken",
            "taint": level,
            "steps": [{"tool": "memory.write"}, {"tool": "vault.append_inbox"}],
        }
    )
    queue = FakeQueue()
    row = await queue.submit("plan", proposed.model_dump())

    await plan_handler(call, mark=mark)(row, lambda _data: None)

    assert decisions == [Decision.CONFIRM, Decision.CONFIRM]
    assert current_conversation() == ""


async def test_a_burdened_plan_without_a_marker_runs_nothing() -> None:
    ran: list[str] = []

    async def call(name: str, arguments: dict[str, Any]) -> _Outcome:
        ran.append(name)
        return _Outcome()

    queue = FakeQueue()
    payload = plan("p1").model_copy(update={"taint": "notes"}).model_dump()
    row = await queue.submit("plan", payload)

    with pytest.raises(Exception, match="cannot"):
        await plan_handler(call)(row, lambda _data: None)

    assert ran == []


# -- on air ---------------------------------------------------------------------------------------


def test_every_tool_that_returns_note_text_is_marked(tmp_path: Path) -> None:
    registry = ToolRegistry()
    none: Any = None
    register_memory_tools(
        registry, retrieval=none, memory=none, writer=none, vault_dir=tmp_path, zones=none
    )
    register_pm_tools(registry, repo=none, index=none, focus=none, bus=none)
    register_file_tools(registry, FilesConfig)

    marked = {n for n in registry.names() if (s := registry.get(n)) and s.private_content}

    assert marked == {
        "memory.search",
        "vault.read",
        "file.list",
        "file.read",
        "file.search",
        "pm.project.list",
        "pm.epic.list",
        "pm.story.list",
        "pm.story.get",
        "pm.focus.today",
    }


@pytest.mark.parametrize("name", ["file.list", "file.read"])
def test_a_route_to_devices_only_keeps_the_mark(name: str) -> None:
    routed = ToolRegistry()
    install_routes(routed, _hand_specs(lambda _name: None, FakeRegistry([]), dict))

    spec = routed.get(name)

    assert spec is not None and spec.private_content


@pytest.mark.parametrize("name", ["memory.search", "vault.read", "file.read", "pm.story.get"])
async def test_notes_and_memory_are_closed_on_air(name: str) -> None:
    loop = _loop(None, name)
    live = [True]
    turn = loop.begin("t1", on_air=lambda: live[0])

    closed = await loop.execute(turn, name, {})
    live[0] = False
    opened = await loop.execute(turn, name, {})

    assert closed.refused and closed.error == REFUSED_ON_AIR
    assert opened.ok


async def test_the_orchestrator_tells_the_loop_when_it_is_on_air(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    orch = make_orchestrator()[0]
    orch.tool_loop = _loop(None, "memory.search")
    seen: list[bool] = []
    begin = ToolLoop.begin

    def spy(self: ToolLoop, *args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs["on_air"]())
        return begin(self, *args, **kwargs)

    monkeypatch.setattr(ToolLoop, "begin", spy)
    orch.set_live_source("obs", True)
    await orch.start()

    await orch.handle_text(QUESTION, speak=False)

    assert seen == [True]
    await orch.stop()


# -- shortcuts ------------------------------------------------------------------------------------


async def test_pasted_text_answered_by_a_shortcut_is_noted() -> None:
    class Gate:
        async def handle(self, text: str, language: str) -> str:
            return "Gemacht."

        def claims(self, text: str) -> bool:
            return True

    orch = make_orchestrator()[0]
    orch.tool_loop = loop = _loop(None)
    loop.heard = note_conversation_words
    orch.mode_gate = Gate()
    await orch.start()

    with turn_origin("chat"):
        turn = await orch.handle_text("a\nb\nc\nd\ne", speak=False)

    assert turn.fast_path == "mode"
    assert not heard_only_trusted_words(turn.conversation)
    await orch.stop()
