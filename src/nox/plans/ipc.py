"""The `plans.*` requests the dashboard calls.

Approving from the dashboard needs no confirmation dialog, and that is not a shortcut: the click
*is* the confirmation. The `plans.start` tool exists for the other direction - the model asking -
and that one carries high risk precisely because nobody clicked anything.

The steps themselves are checked either way. A plan approved with one click still runs every step
through the permission engine, so a step that needs confirming asks when it gets there.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, Field

from nox.core.logging import get_logger
from nox.ipc.dispatch import EmptyPayload, RequestContext, RequestRegistry
from nox.ipc.errors import ERR_NOT_FOUND, ERR_PERMISSION, IpcError
from nox.ipc.roles import DEVICE_ROLE, UI_ROLES, is_owner_role
from nox.plans.book import PlanBook
from nox.plans.tools import step_view
from nox.tools.registry import ToolRegistry

log = get_logger(__name__)

__all__ = ["register_plan_ipc"]

#: The two user-facing clients, never a plugin or a worker.


class PlanRef(BaseModel):
    plan: str = Field(min_length=1, max_length=40)
    #: Needed when a paired device approves a plan (`nox.security.device_pin`).
    pin: str | None = Field(default=None, max_length=128)


def register_plan_ipc(
    registry: RequestRegistry,
    book: PlanBook,
    *,
    tools: ToolRegistry,
    device_guard: Callable[[], Any] | None = None,
) -> None:
    """Register the three `plans.*` requests for the UI roles. `device_guard` returns the core's
    `DevicePinGuard` once network access installed one: approving a plan starts work in the
    background, so from a paired device it needs the PIN."""

    async def p_list(ctx: RequestContext, _payload: EmptyPayload) -> dict[str, Any]:
        # Arguments can carry note text and file contents: for this computer's own windows only.
        show = (lambda step: step_view(step, tools)[0]) if is_owner_role(ctx.role) else None
        return {
            "waiting": [plan.review(show=show) for plan in book.waiting()],
            "started": book.history(),
        }

    async def p_approve(ctx: RequestContext, payload: PlanRef) -> dict[str, Any]:
        if ctx.role == DEVICE_ROLE:
            guard = device_guard() if device_guard is not None else None
            if guard is None:
                raise IpcError(ERR_PERMISSION, "a paired device cannot approve plans here")
            await guard.require(ctx.client, payload.pin, "plans.approve")
        try:
            row = await book.start(payload.plan)
        except KeyError as exc:
            raise IpcError(
                ERR_NOT_FOUND, f"there is no plan waiting with the id {payload.plan!r}"
            ) from exc
        log.info("plans.approved", plan=payload.plan, task=row.id, by=ctx.client_id or ctx.role)
        return {"ok": True, "plan": payload.plan, "task": row.id}

    async def p_discard(_ctx: RequestContext, payload: PlanRef) -> dict[str, Any]:
        if not book.forget(payload.plan):
            raise IpcError(ERR_NOT_FOUND, f"there is no plan waiting with the id {payload.plan!r}")
        return {"ok": True, "plan": payload.plan}

    registry.register("plans.list", EmptyPayload, p_list, roles=UI_ROLES)
    registry.register("plans.approve", PlanRef, p_approve, roles=UI_ROLES)
    registry.register("plans.discard", PlanRef, p_discard, roles=UI_ROLES)
