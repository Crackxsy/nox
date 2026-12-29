"""What a person sees before approving a plan, and what proposing checks up front."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from nox.data.db import Database
from nox.data.repos import TaskRepository, TaskStatus
from nox.plans.book import KIND, PlanBook
from nox.plans.model import Plan
from nox.plans.tools import register_plan_tools
from nox.security.model import Risk
from nox.tools.registry import ToolRegistry, ToolSpec
from tests.unit.plans.doubles import FakeQueue, FakeTasks


class WriteInput(BaseModel):
    path: str
    content: str = ""
    password: str = ""


async def _noop(_payload: dict[str, Any]) -> dict[str, Any]:
    return {}


def write_spec(name: str = "file.write", **extra: Any) -> ToolSpec:
    return ToolSpec(
        name=name,
        description=name,
        input_model=WriteInput,
        risk=Risk.MEDIUM,
        handler=_noop,
        **extra,
    )


def tools(book: PlanBook, *specs: ToolSpec) -> ToolRegistry:
    registry = ToolRegistry()
    for spec in specs or (write_spec(),):
        registry.register(spec)
    register_plan_tools(registry, book)
    return registry


async def propose(registry: ToolRegistry, *steps: dict[str, Any]) -> dict[str, Any]:
    handler = registry.get("plans.propose").handler
    return await handler({"title": "Aufraeumen", "steps": list(steps)})


def step(tool: str = "file.write", **arguments: Any) -> dict[str, Any]:
    return {"tool": tool, "arguments": arguments, "why": "weil"}


def test_the_review_names_each_steps_target_with_secrets_hidden() -> None:
    plan = Plan.model_validate(
        {"id": "p1", "title": "t", "steps": [step(path="C:/a/b.txt", password="hunter2")]}
    )

    shown = plan.review()["steps"][0]["arguments"]

    assert "C:/a/b.txt" in shown
    assert "hunter2" not in shown


async def test_the_model_does_not_get_the_arguments_back() -> None:
    """A plan written in one conversation must not carry its text into another through a read."""
    registry = tools(PlanBook(queue=FakeQueue(), tasks=FakeTasks()))
    answer = await propose(registry, step(path="a.txt", content="note words"))
    waiting = await registry.get("plans.waiting").handler({})

    assert "note words" not in repr(answer)
    assert "note words" not in repr(waiting)


async def test_a_value_a_steps_own_preview_hides_is_reported_as_hidden() -> None:
    spec = write_spec(preview=lambda args: {**args, "content": "[hidden]"})
    registry = tools(PlanBook(queue=FakeQueue(), tasks=FakeTasks()), spec)
    answer = await propose(registry, step(path="a.txt", content="geheim"))
    plan_id = answer["plan"]["id"]
    preview = registry.get("plans.start").preview
    assert preview is not None

    shown = preview({"plan": plan_id})

    assert "geheim" not in repr(shown)
    assert shown["plan"] != plan_id


async def test_wrong_arguments_are_refused_when_proposing() -> None:
    book = PlanBook(queue=FakeQueue(), tasks=FakeTasks())
    registry = tools(book)

    answer = await propose(registry, step(content="ohne Pfad"))

    assert answer["ok"] is False
    assert "path" in answer["error"]
    assert "ohne Pfad" not in answer["error"]
    assert book.waiting() == []


async def test_an_unknown_tool_gets_similar_names_not_the_whole_list() -> None:
    many = [write_spec(f"area{index}.something_long") for index in range(80)]
    registry = tools(PlanBook(queue=FakeQueue(), tasks=FakeTasks()), write_spec(), *many)

    answer = await propose(registry, step("file.writ", path="a"))

    assert answer["similar"][0] == "file.write"
    assert len(repr(answer)) < 500


def test_history_keeps_paused_and_cancelled_plans_among_many_other_tasks() -> None:
    database = Database(":memory:")
    database.migrate()
    repo = TaskRepository(database)
    for _ in range(150):
        repo.add("other", {})
    for plan_id, status in (("p1", TaskStatus.PAUSED), ("p2", TaskStatus.CANCELLED)):
        row = repo.add(KIND, {"id": plan_id, "title": plan_id, "steps": []})
        repo.set_status(row.id, status)

    book = PlanBook(queue=FakeQueue(), tasks=repo)

    assert {entry["id"] for entry in book.history()} == {"p1", "p2"}
