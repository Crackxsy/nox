"""The dashboard's "Fähigkeiten" requests for external MCP servers.

List, add, approve the first start, switch on and off, remove. Only the two user-facing clients
(`shell`, `dashboard`) may call them - never a plugin, a worker, the MCP bridge or a phone - so a
model cannot add or approve a server for itself: approving runs code, and that is the user's call.

Adding, approving and switching on also pass the security PIN gate (`nox.security.gate`): with a
PIN set the request carries it in `pin`. Switching off and removing only narrow and stay free.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, ValidationError

from nox.core.config.hands import SERVER_ID_PATTERN, McpServerConfig
from nox.ipc.dispatch import EmptyPayload, RequestContext, RequestRegistry
from nox.ipc.errors import ERR_PERMISSION, IpcError
from nox.ipc.roles import LOCAL_UI_ROLES
from nox.mcp.servers import McpServerManager
from nox.security.gate import PinRequiredError

__all__ = ["register_mcp_client_ipc"]


class ServerAdd(BaseModel):
    id: str = Field(pattern=SERVER_ID_PATTERN)
    name: str = Field(default="", max_length=80)
    command: list[str] = Field(default_factory=list, max_length=32)
    url: str = Field(default="", max_length=500)
    version: str = Field(default="", max_length=64)
    env: dict[str, str] = Field(default_factory=dict, max_length=32)
    headers: dict[str, str] = Field(default_factory=dict, max_length=16)
    network: bool = True
    hosts: list[str] = Field(default_factory=list, max_length=32)
    read_only_tools: list[str] = Field(default_factory=list, max_length=64)
    pin: str | None = Field(default=None, max_length=128)


class ServerRef(BaseModel):
    id: str = Field(pattern=SERVER_ID_PATTERN)


class ServerApprove(ServerRef):
    pin: str | None = Field(default=None, max_length=128)


class ServerEnable(ServerApprove):
    enabled: bool


def _first_error(exc: ValidationError) -> str:
    error = exc.errors()[0]
    where = ".".join(str(part) for part in error.get("loc", ()))
    return f"{where}: {error.get('msg', 'invalid')}" if where else str(error.get("msg", "invalid"))


def register_mcp_client_ipc(registry: RequestRegistry, manager: McpServerManager) -> None:
    async def require_pin(ctx: RequestContext, pin: str | None, action: str) -> None:
        gate = registry.policy.pins.gate()
        if gate is None:  # not wired: nothing can be proven, so nothing is started
            raise IpcError(ERR_PERMISSION, f"{action} needs the security PIN, which is unavailable")
        try:
            await gate.require(pin, action=action, by=ctx.role)
        except PinRequiredError as exc:
            raise IpcError(ERR_PERMISSION, exc.reason) from exc

    async def list_servers(_ctx: RequestContext, _payload: EmptyPayload) -> dict[str, Any]:
        return {
            "sandboxed": manager.sandboxed,
            "unsandboxed": manager.unsandboxed,
            "servers": manager.status(),
        }

    async def add(ctx: RequestContext, payload: ServerAdd) -> dict[str, Any]:
        await require_pin(ctx, payload.pin, "mcp.servers.add")
        try:
            cfg = McpServerConfig.model_validate(payload.model_dump(exclude={"pin"}))
        except ValidationError as exc:
            return {"ok": False, "reason": _first_error(exc)}
        return await manager.add(cfg, by=ctx.role)

    async def approve(ctx: RequestContext, payload: ServerApprove) -> dict[str, Any]:
        await require_pin(ctx, payload.pin, "mcp.servers.approve")
        return await manager.approve(payload.id, by=ctx.role)

    async def enable(ctx: RequestContext, payload: ServerEnable) -> dict[str, Any]:
        if payload.enabled:
            await require_pin(ctx, payload.pin, "mcp.servers.enable")
        return await manager.set_enabled(payload.id, payload.enabled, by=ctx.role)

    async def remove(ctx: RequestContext, payload: ServerRef) -> dict[str, Any]:
        return await manager.remove(payload.id, by=ctx.role)

    registry.register("mcp.servers.list", EmptyPayload, list_servers, roles=LOCAL_UI_ROLES)
    registry.register("mcp.servers.add", ServerAdd, add, roles=LOCAL_UI_ROLES)
    registry.register("mcp.servers.approve", ServerApprove, approve, roles=LOCAL_UI_ROLES)
    registry.register("mcp.servers.enable", ServerEnable, enable, roles=LOCAL_UI_ROLES)
    registry.register("mcp.servers.remove", ServerRef, remove, roles=LOCAL_UI_ROLES)
