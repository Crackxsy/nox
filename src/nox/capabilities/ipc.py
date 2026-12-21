"""The `capabilities.report` request behind the dashboard's control centre.

The dashboard gets the whole report, descriptions and all, because it is drawing a page for the
person who owns the machine. That is the opposite of what the `capabilities.list` *tool* sends: the
model already has the descriptions and needs only the states. Same data, two audiences, and
pretending one payload fits both is what makes such pages either useless or wasteful.

Read-only, like every other honest mirror of state. Nothing here changes a permission - that is
done by switching profile or mode, and those requests already exist.
"""

from __future__ import annotations

from typing import Any

from nox.capabilities.tools import ReportProvider
from nox.core.logging import get_logger
from nox.ipc.dispatch import EmptyPayload, RequestContext, RequestRegistry
from nox.ipc.errors import ERR_UNAVAILABLE, IpcError
from nox.ipc.roles import UI_ROLES, is_owner_role

log = get_logger(__name__)

__all__ = ["register_capability_ipc"]

#: The two user-facing clients, never a plugin or a worker.


def register_capability_ipc(
    registry: RequestRegistry,
    report_of: ReportProvider,
    *,
    device_report: ReportProvider | None = None,
) -> None:
    """Register `capabilities.report` for the UI roles.

    The shell and the dashboard on this computer get the whole report; a paired device gets
    `device_report` - plugin ids in the shape `/health` shows and no plugin's own failure text.
    Without one, a device gets no plugin detail at all rather than the owner's.
    """

    async def h_report(ctx: RequestContext, _payload: EmptyPayload) -> dict[str, Any]:
        if is_owner_role(ctx.role):
            return report_of().model_dump(mode="json")
        if device_report is None:
            raise IpcError(ERR_UNAVAILABLE, "the capability report is not available here")
        return device_report().model_dump(mode="json")

    registry.register("capabilities.report", EmptyPayload, h_report, roles=UI_ROLES)
