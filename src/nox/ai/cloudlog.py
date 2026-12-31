"""The lasting record of cloud calls: when, why, which model, how much, what kind of cost.

Never content: no prompt, no answer, no picture. A record goes into the audit log as a network
entry, so it is kept and forgotten like the other network records
(`security.audit.retention_days_normal`, failed calls `retention_days_security`), shows up in the
dashboard's history while it is open, and the same line is in the local log.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Protocol

from nox.ai._log import get_logger
from nox.ai.billing import CostKind
from nox.ai.errors import CloudWithheldError, ProviderLimitedError, ProviderTimeoutError

__all__ = ["CloudCall", "CloudRecorder", "audit_recorder", "record_call", "recorded"]

log = get_logger(__name__)


@dataclass
class CloudCall:
    reason: str
    model: str
    cost: CostKind
    chars_in: int = 0
    chars_out: int = 0
    #: Tokens, when the CLI reported them.
    input_units: int | None = None
    output_units: int | None = None
    #: ok | error | limited | timeout | cancelled
    outcome: str = "cancelled"


CloudRecorder = Callable[[CloudCall], None]


class _Audit(Protocol):
    def append(
        self,
        *,
        actor: str,
        tool: str,
        action: str,
        target: str,
        decision: str,
        result: str,
        task_id: str | None = None,
        details: dict[str, str] | None = None,
    ) -> int: ...


def record_call(recorder: CloudRecorder | None, call: CloudCall) -> None:
    """Hand `call` to `recorder`. A record that cannot be written is logged and costs nothing
    else: the answer is already on its way."""
    if recorder is None:
        return
    try:
        recorder(call)
    except Exception as exc:  # noqa: BLE001 - see the docstring
        log.error("ai.cloud_record_failed", error=f"{type(exc).__name__}: {exc}")


@contextmanager
def recorded(
    recorder: CloudRecorder | None, *, reason: str, model: str, cost: CostKind, chars_in: int
) -> Iterator[CloudCall]:
    """Around one call: whatever way it ends, it is recorded. Set `outcome` to "ok" at its end."""
    call = CloudCall(reason=reason, model=model, cost=cost, chars_in=chars_in)
    try:
        yield call
    except CloudWithheldError:
        raise  # given up for the privacy settings: stays "cancelled", nothing failed
    except ProviderLimitedError:
        call.outcome = "limited"
        raise
    except ProviderTimeoutError:
        call.outcome = "timeout"
        raise
    except Exception:
        call.outcome = "error"
        raise
    finally:
        record_call(recorder, call)


def audit_recorder(audit: _Audit) -> CloudRecorder:
    def record(call: CloudCall) -> None:
        result = {"ok": "ok", "cancelled": "aborted"}.get(call.outcome, "failed")
        details = {
            "reason": call.reason,
            "model": call.model,
            "cost": call.cost.value,
            "outcome": call.outcome,
            "chars_in": str(call.chars_in),
            "chars_out": str(call.chars_out),
        }
        if call.input_units is not None:
            details["input_units"] = str(call.input_units)
        if call.output_units is not None:
            details["output_units"] = str(call.output_units)
        log.info("ai.cloud_call", **details)
        audit.append(
            actor="ai.cloud",
            tool="network",
            action="request",
            target=(
                f"cloud {call.model} {call.reason} {call.cost.value} "
                f"{call.chars_in}+{call.chars_out} chars"
            ),
            decision="allow",
            result=result,
            details=details,
        )

    return record
