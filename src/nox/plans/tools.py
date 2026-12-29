"""The `plans.*` tools: propose, look at, start, follow.

The split between them is the safety property. `plans.propose` writes nothing to the machine and
carries low risk; it produces a numbered list a person can read. `plans.start` carries high risk and
therefore falls to a confirmation in every profile that does not explicitly allow it - so the model
can suggest work all day and cannot set any of it going on its own.

Two details worth the closures they cost: the permission target of `plans.start` is the plan's
*title* ("Start: Downloads sortieren" is a question a person can answer; a twelve-character
identifier is not), and its confirmation lists every step with arguments and risk, because the
title is the model's own words and says nothing binding about what runs.
"""

from __future__ import annotations

from collections.abc import Callable
from difflib import get_close_matches
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field, ValidationError

from nox.core.logging import get_logger
from nox.plans.book import PlanBook
from nox.plans.model import MAX_STEPS, Plan, PlanStep, Taint, unknown_tools
from nox.security.model import Risk
from nox.tools.registry import ToolRegistry, ToolSpec

log = get_logger(__name__)

__all__ = ["register_plan_tools", "step_view"]


class StepInput(BaseModel):
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    why: str = Field(default="", max_length=200)


class ProposeInput(BaseModel):
    """`plans.propose` - a title a person can read and up to a dozen steps."""

    title: str = Field(min_length=1, max_length=80)
    steps: list[StepInput] = Field(min_length=1, max_length=MAX_STEPS)
    stop_on_error: bool = True


class WaitingInput(BaseModel):
    """`plans.waiting` takes no arguments; there are never many."""


class PlanInput(BaseModel):
    plan: str = Field(min_length=1, max_length=40)


class StatusInput(BaseModel):
    """`plans.status` - one plan, or the recent ones when no id is given."""

    plan: str = Field(default="", max_length=40)


def _title_of(book: PlanBook, plan_id: str) -> str:
    """What the confirmation dialog shows. Falls back to the id, which at least identifies it."""
    plan = book.proposed(plan_id)
    return plan.title if plan is not None else plan_id


def _similar(names: list[str], known: list[str]) -> list[str]:
    """A few registered names close to the invented ones - the whole catalogue would fill the
    conversation."""
    found: dict[str, None] = {}
    for name in names:
        found.update(dict.fromkeys(get_close_matches(name, known, n=3)))
    return list(found)[:6]


def _normalised(plan: Plan, registry: ToolRegistry) -> tuple[Plan, list[str]]:
    """The plan with each step's arguments as its tool will read them - the one version that is
    shown, stored and run - and what the tools would refuse. Values are never repeated.

    An argument a tool does not take is refused: it would be shown and then silently dropped, or
    say something only the core may say."""
    steps: list[PlanStep] = []
    errors: list[str] = []
    for number, step in enumerate(plan.steps, start=1):
        spec = registry.get(step.tool)
        if spec is None:  # named by `unknown_tools` before this runs
            continue
        model = spec.input_model
        known = set(model.model_fields)
        known |= {field.alias for field in model.model_fields.values() if field.alias}
        if model.model_config.get("extra") != "allow":
            for key in sorted(set(step.arguments) - known):
                errors.append(f"step {number} ({step.tool}) {key[:40]}: unknown argument")
        try:
            read = model.model_validate(step.arguments)
        except ValidationError as exc:
            for error in exc.errors(include_input=False, include_url=False):
                where = ".".join(str(part) for part in error["loc"]) or "arguments"
                errors.append(f"step {number} ({step.tool}) {where}: {error['type']}")
            continue
        arguments = read.model_dump(mode="json", exclude_unset=True, by_alias=True)
        steps.append(step.model_copy(update={"arguments": arguments}))
    if errors:
        return plan, errors[:8]
    return plan.model_copy(update={"steps": steps}), []


def step_view(step: PlanStep, registry: ToolRegistry) -> tuple[dict[str, Any], bool]:
    """A step's arguments as a person may see them, and whether its tool hid one of them.

    A tool's `preview` runs here without its `prepare`: what that would have found out is unknown,
    and a preview hides what it cannot judge."""
    spec = registry.get(step.tool)
    shown: dict[str, Any] = dict(step.arguments)
    if spec is not None and spec.preview is not None:
        shown = dict(spec.preview(dict(step.arguments)))
    hidden = any(key not in shown or shown[key] != value for key, value in step.arguments.items())
    return shown, hidden


def _risk_of(step: PlanStep, registry: ToolRegistry) -> str:
    spec = registry.get(step.tool)
    if spec is None:
        return "unknown"
    if spec.scope is None:
        return spec.risk.value
    try:
        payload = spec.input_model.model_validate(step.arguments).model_dump(mode="json")
        return spec.scope(payload).risk.value
    except ValueError:
        return "unknown"


def _confirmation_of(
    book: PlanBook, registry: ToolRegistry, payload: dict[str, Any]
) -> dict[str, Any]:
    plan = book.proposed(str(payload.get("plan") or ""))
    if plan is None:
        return payload
    shown = dict(payload)
    for number, step in enumerate(plan.steps, start=1):
        arguments, hidden = step_view(step, registry)
        view = {"tool": step.tool, "risk": _risk_of(step, registry), "arguments": arguments}
        if step.why:
            view["why"] = step.why
        shown[f"step {number}"] = view
        if hidden:
            # A changed argument is what tells the dialog that not everything is visible.
            shown["plan"] = f"{plan.id} (some values are hidden)"
    return shown


#: What the calling conversation holds right now.
Burden = Callable[[], Taint]


def _build_propose(book: PlanBook, registry: ToolRegistry, burden: Burden) -> ToolSpec:
    async def handler(payload: dict[str, Any]) -> dict[str, Any]:
        plan = Plan(
            # The id is ours, never the model's: an id from outside could collide with a waiting
            # plan and quietly replace what the user was about to approve.
            id=uuid4().hex[:12],
            title=str(payload["title"]),
            steps=[PlanStep.model_validate(step) for step in payload["steps"]],
            stop_on_error=bool(payload.get("stop_on_error", True)),
            taint=burden(),
        )
        missing = unknown_tools(plan, registry.names())
        if missing:
            return {
                "ok": False,
                "error": f"no such tool: {', '.join(missing)}"[:200],
                "similar": _similar(missing, registry.names()),
            }
        plan, invalid = _normalised(plan, registry)
        if invalid:
            return {"ok": False, "error": "; ".join(invalid)[:400]}
        book.propose(plan)
        log.info("plans.proposed", plan=plan.id, steps=len(plan.steps))
        return {
            "ok": True,
            "plan": plan.review(),
            "note": "nothing has run; the user has to approve this with plans.start",
        }

    return ToolSpec(
        name="plans.propose",
        description=(
            "Write down a sequence of tool calls for the user to approve. Nothing runs. Use this "
            "for work with several steps, or work that should carry on in the background."
        ),
        input_model=ProposeInput,
        risk=Risk.LOW,
        side_effects=False,
        local=True,
        handler=handler,
    )


def _build_start(book: PlanBook, registry: ToolRegistry, burden: Burden) -> ToolSpec:
    async def handler(payload: dict[str, Any]) -> dict[str, Any]:
        plan_id = str(payload["plan"])
        try:
            row = await book.start(plan_id, taint=burden())
        except KeyError:
            return {"ok": False, "error": f"there is no plan waiting with the id {plan_id!r}"}
        return {"ok": True, "plan": plan_id, "task": row.id, "status": row.status.value}

    return ToolSpec(
        name="plans.start",
        description=(
            "Start an approved plan. It then runs in the background, survives a restart and pauses "
            "while a game is running. The user is asked before this happens."
        ),
        input_model=PlanInput,
        risk=Risk.HIGH,
        side_effects=True,
        local=True,
        handler=handler,
        targets=lambda payload: _title_of(book, str(payload.get("plan") or "")),
        preview=lambda payload: _confirmation_of(book, registry, payload),
    )


def _build_waiting(book: PlanBook) -> ToolSpec:
    async def handler(_payload: dict[str, Any]) -> dict[str, Any]:
        return {"waiting": [plan.review() for plan in book.waiting()]}

    return ToolSpec(
        name="plans.waiting",
        description="The plans you proposed that the user has not approved yet.",
        input_model=WaitingInput,
        risk=Risk.READ,
        side_effects=False,
        local=True,
        handler=handler,
    )


def _build_status(book: PlanBook) -> ToolSpec:
    async def handler(payload: dict[str, Any]) -> dict[str, Any]:
        plan_id = str(payload.get("plan") or "")
        if not plan_id:
            return {"plans": book.history()}
        progress = book.progress(plan_id)
        if progress is None:
            return {"ok": False, "error": f"no plan with the id {plan_id!r} has been started"}
        # The plan's own `error` is part of the answer: asking for it worked.
        return {"ok": True, **progress}

    return ToolSpec(
        name="plans.status",
        description=(
            "How far a started plan got, step by step, including which steps failed and why. "
            "Without an id: the plans that ran recently."
        ),
        input_model=StatusInput,
        risk=Risk.READ,
        side_effects=False,
        local=True,
        handler=handler,
    )


def register_plan_tools(
    registry: ToolRegistry, book: PlanBook, *, burden: Burden = lambda: ""
) -> None:
    """Register the four `plans.*` tools."""
    for spec in (
        _build_propose(book, registry, burden),
        _build_waiting(book),
        _build_start(book, registry, burden),
        _build_status(book),
    ):
        registry.register(spec)
    log.info("plans.tools_registered", count=4)
