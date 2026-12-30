"""Storing a consent: `consent.grant/list/revoke` over dashboard IPC, and `consent.grant` as a tool.

`mic.record_long` refuses unless a consent for its context is stored, so there has to be a way to
store one - and it must not be one the model can use on its own. Two ways in, both deliberate:

* **The dashboard** (`consent.grant` over IPC, the `shell`/`dashboard` roles only): the user types
  who agreed and the exact wording. While a PIN is configured it is required, the same rule as
  relaxing privacy.
* **The tool** (`consent.grant`), for "Nox, note that the class agreed to ...": HIGH risk and never
  rememberable, so every single grant waits for the user's confirmation in the local dashboard
  (confirmations are answered only by the desktop shell). The model cannot store consent by itself.
  Where the dashboard would ask for the PIN, the tool refuses and points there: a PIN given in a
  conversation would reach the model.

Every row records who agreed, the wording, when, and how it was recorded (`recorded_by`), so the
record shows whether a person typed it or confirmed a sentence the model proposed. Revoking needs no
PIN or confirmation: anyone may make Nox *more* careful.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from nox.core.logging import get_logger
from nox.hands.consents import ConsentRepository, ConsentRow
from nox.ipc.roles import LOCAL_UI_ROLES
from nox.security.model import Risk
from nox.tools.registry import ToolRegistry, ToolSpec

log = get_logger(__name__)

__all__ = ["ConsentGrant", "ConsentRevoke", "register_consent_ipc", "register_consent_tools"]


class ConsentGrant(BaseModel):
    context: str = Field(min_length=1, max_length=200)
    who: str = Field(min_length=1, max_length=200)
    wording: str = Field(min_length=1, max_length=2000)
    #: IPC only: the PIN, required while one is configured.
    pin: str | None = None


class ConsentRevoke(BaseModel):
    context: str = Field(min_length=1, max_length=200)


def _row(row: ConsentRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "context": row.context,
        "who": row.who,
        "wording": row.wording,
        "granted_at": row.granted_at,
        "expires_at": row.expires_at,
        "recorded_by": row.recorded_by,
    }


def _grant_target(p: dict[str, Any]) -> str:
    """What the confirmation shows: the context, who agreed and the exact wording."""
    return f"{p.get('context', '')} | who: {p.get('who', '')} | wording: {p.get('wording', '')}"


def register_consent_tools(
    registry: ToolRegistry, consents: ConsentRepository, gate: Any = None
) -> None:
    """`consent.grant` as a tool; `gate` is the PIN gate."""
    from nox.security.gate import PinRequiredError

    async def grant(payload: dict[str, Any]) -> dict[str, Any]:
        model = ConsentGrant.model_validate(payload)
        if gate is not None:
            try:
                await gate.require(None, action="consent.grant", by="conversation")
            except PinRequiredError:
                return {
                    "ok": False,
                    "error": "consent.pin_required",
                    "message": "A PIN is set: the consent has to be entered in the dashboard, "
                    "with the PIN. Nothing was stored.",
                }
        row = consents.grant(
            context=model.context,
            who=model.who,
            wording=model.wording,
            recorded_by="conversation, confirmed by the user",
        )
        log.info("consent.granted", via="tool")
        return {"ok": True, "consent": _row(row)}

    class _GrantInput(BaseModel):
        context: str = Field(min_length=1, max_length=200)
        who: str = Field(min_length=1, max_length=200)
        wording: str = Field(min_length=1, max_length=2000)

    registry.register(
        ToolSpec(
            name="consent.grant",
            description="Store who agreed to be recorded in a context, verbatim.",
            input_model=_GrantInput,
            risk=Risk.HIGH,
            handler=grant,
            side_effects=True,
            local=True,
            rememberable=False,
            targets=_grant_target,
        )
    )
    # Listing and withdrawing live in the dashboard (`register_consent_ipc`); the model only
    # needs the grant, and every tool in the offer costs tokens on every turn.


def register_consent_ipc(registry: Any, consents: ConsentRepository, gate: Any) -> None:
    """`consent.list/grant/revoke` for the dashboard; `gate` is the PIN gate."""
    from nox.ipc.dispatch import EmptyPayload, RequestContext
    from nox.ipc.errors import ERR_PERMISSION, IpcError
    from nox.security.gate import PinRequiredError

    async def h_list(_ctx: RequestContext, _p: EmptyPayload) -> dict[str, Any]:
        return {"consents": [_row(r) for r in consents.list_active()]}

    async def h_grant(ctx: RequestContext, p: ConsentGrant) -> dict[str, Any]:
        if gate is not None and gate.is_required():
            try:
                await gate.require(p.pin, action="consent.grant", by=ctx.role)
            except PinRequiredError as exc:
                raise IpcError(ERR_PERMISSION, exc.reason) from exc
        row = consents.grant(
            context=p.context, who=p.who, wording=p.wording, recorded_by=f"dashboard ({ctx.role})"
        )
        log.info("consent.granted", via="dashboard")
        return {"ok": True, "consent": _row(row)}

    async def h_revoke(_ctx: RequestContext, p: ConsentRevoke) -> dict[str, Any]:
        return {"ok": True, "revoked": consents.revoke(p.context)}

    # Consent to record other people is administration of the machine Nox runs on (§ 201 StGB):
    # never from a paired device (`nox.ipc.roles`).
    registry.register("consent.list", EmptyPayload, h_list, roles=LOCAL_UI_ROLES)
    registry.register("consent.grant", ConsentGrant, h_grant, roles=LOCAL_UI_ROLES)
    registry.register("consent.revoke", ConsentRevoke, h_revoke, roles=LOCAL_UI_ROLES)
