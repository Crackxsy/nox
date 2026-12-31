"""What a person sees before approving a plan, and what proposing checks up front."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import BaseModel

from nox.data.db import Database
from nox.data.repos import TaskRepository, TaskStatus
from nox.hands.browser import register_browser_tools
from nox.ipc.dispatch import EmptyPayload, RequestContext, RequestRegistry
from nox.ipc.errors import ERR_PERMISSION, IpcError
from nox.ipc.protocol import Envelope, Kind, Source
from nox.plans.book import KIND, PlanBook
from nox.plans.ipc import register_plan_ipc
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


#: A value that must never be shown. Invented.
MADE_UP = "never-to-be-shown"


def step(tool: str = "file.write", **arguments: Any) -> dict[str, Any]:
    return {"tool": tool, "arguments": arguments, "why": "weil"}


def test_the_review_leaves_arguments_out_unless_asked_to_show_them() -> None:
    plan = Plan.model_validate(
        {"id": "p1", "title": "t", "steps": [step(path="a/b.txt", password=MADE_UP)]}
    )

    assert "arguments" not in plan.review()["steps"][0]
    shown = plan.review(show=lambda item: item.arguments)["steps"][0]["arguments"]
    assert "a/b.txt" in shown
    assert MADE_UP not in shown


@pytest.mark.parametrize("role", ["dashboard", "shell", "device"])
async def test_only_the_local_ui_gets_the_arguments_in_the_list(role: str) -> None:
    book = PlanBook(queue=FakeQueue(), tasks=FakeTasks())
    registry = tools(book)
    await propose(registry, step(path="a/b.txt", password=MADE_UP))
    requests = RequestRegistry()
    register_plan_ipc(requests, book, tools=registry)
    context = RequestContext(
        client_id=f"{role}:1",
        role=role,
        request=Envelope(kind=Kind.REQUEST, name="plans.list", src=Source(role=role, id="1")),
    )

    listing = await requests.get("plans.list").handler(context, EmptyPayload())

    entry = listing["waiting"][0]["steps"][0]
    assert ("a/b.txt" in entry.get("arguments", "")) is (role != "device")
    assert MADE_UP not in repr(listing)


async def test_typed_text_stays_hidden_while_the_field_is_unknown() -> None:
    """A plan is shown before the page is there, so nothing can say what the field is."""
    book = PlanBook(queue=FakeQueue(), tasks=FakeTasks())
    registry = ToolRegistry()
    register_browser_tools(registry, object())  # type: ignore[arg-type]
    register_plan_tools(registry, book)
    answer = await propose(
        registry,
        step("browser.type", origin="https://shop.example", selector="#f", text="hunter22"),
    )
    preview = registry.get("plans.start").preview
    assert preview is not None

    shown = preview({"plan": answer["plan"]["id"]})

    assert "hunter22" not in repr(shown)
    assert "#f" in repr(shown)
    assert shown["plan"] != answer["plan"]["id"]


@pytest.mark.parametrize("extra", ["secret_field", "recursive"])
async def test_an_argument_the_tool_does_not_take_is_refused(extra: str) -> None:
    book = PlanBook(queue=FakeQueue(), tasks=FakeTasks())
    registry = tools(book)

    answer = await propose(registry, step(path="a.txt", **{extra: False}))

    assert answer["ok"] is False
    assert extra in answer["error"]
    assert book.waiting() == []


class CountInput(BaseModel):
    count: int
    note: str = "leer"


async def test_the_stored_arguments_are_the_ones_the_tool_will_read() -> None:
    book = PlanBook(queue=FakeQueue(), tasks=FakeTasks())
    spec = ToolSpec(
        name="count.up", description="", input_model=CountInput, risk=Risk.MEDIUM, handler=_noop
    )
    registry = tools(book, spec)

    await propose(registry, step("count.up", count="5"))

    assert book.waiting()[0].steps[0].arguments == {"count": 5}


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


class _Guard:
    """A paired device's PIN door, as the access policy holds it."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str | None, str]] = []

    async def require(self, client: Any, pin: str | None, action: str) -> None:
        self.asked.append((client.client_id, pin, action))
        if pin != "135790":
            raise IpcError(ERR_PERMISSION, "wrong PIN")


@pytest.mark.parametrize(
    ("role", "pin", "guarded", "approved", "asked"),
    [
        ("dashboard", None, True, True, 0),  # this computer: no PIN asked
        ("device", "135790", True, True, 1),
        ("device", "000000", True, False, 1),
        ("device", "135790", False, False, 0),  # no PIN door installed: refused
    ],
)
async def test_approving_a_plan_asks_the_access_policy(
    role: str, pin: str | None, guarded: bool, approved: bool, asked: int
) -> None:
    book = PlanBook(queue=FakeQueue(), tasks=FakeTasks())
    registry = tools(book)
    proposed = await propose(registry, step(path="a.txt"))
    requests = RequestRegistry()
    guard = _Guard()
    if guarded:
        requests.policy.pins.device_guard = guard
    register_plan_ipc(requests, book, tools=registry)

    reply = await requests.dispatch(
        RequestContext(
            client_id=f"{role}:1",
            role=role,
            request=Envelope(
                kind=Kind.REQUEST, name="plans.approve", src=Source(role=role, id="1")
            ),
        ),
        Envelope(
            kind=Kind.REQUEST,
            name="plans.approve",
            src=Source(role=role, id="1"),
            payload={"plan": proposed["plan"]["id"], **({"pin": pin} if pin else {})},
        ),
    )

    assert (reply.kind is Kind.RESPONSE) is approved, reply.payload
    assert len(guard.asked) == asked
