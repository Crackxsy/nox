"""`security.pin.set`: how a PIN gets set, changed and removed outside Nox OS."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from nox.ipc.errors import ERR_PERMISSION, ERR_VALIDATION, IpcError
from nox.ipc.handlers.core import CoreHandlers, SecurityPinSet
from nox.security.secrets import InMemorySecretStore, PinManager

CTX = cast("Any", SimpleNamespace(role="shell"))


def setup() -> tuple[CoreHandlers, PinManager]:
    pin = PinManager(InMemorySecretStore(), prefer_argon2=False)
    core = SimpleNamespace(security=SimpleNamespace(pin=pin))
    return CoreHandlers(cast("Any", core)), pin


async def call(handlers: CoreHandlers, current: str = "", new: str = "") -> None:
    await handlers.pin_set(CTX, SecurityPinSet(current_pin=current, new_pin=new))


async def refusal(handlers: CoreHandlers, current: str, new: str) -> tuple[str, str]:
    with pytest.raises(IpcError) as caught:
        await call(handlers, current, new)
    return caught.value.code, str(caught.value.details["reason"])


async def test_a_first_pin_needs_no_proof_and_a_change_needs_the_old_one() -> None:
    handlers, pin = setup()
    await call(handlers, new="first-111")
    assert pin.verify_pin("first-111").ok

    assert await refusal(handlers, "wrong-000", "other-222") == (ERR_PERMISSION, "wrong_pin")
    assert await refusal(handlers, "", "") == (ERR_PERMISSION, "wrong_pin")
    await call(handlers, "first-111", "other-222")
    assert pin.verify_pin("other-222").ok

    await call(handlers, "other-222")
    assert not pin.is_set()


async def test_a_short_pin_is_refused_and_guessing_is_locked_out() -> None:
    handlers, pin = setup()
    assert await refusal(handlers, "", "123") == (ERR_VALIDATION, "too_short")
    assert not pin.is_set()

    await call(handlers, new="first-111")
    for _ in range(5):
        await refusal(handlers, "wrong-000", "other-222")
    assert await refusal(handlers, "first-111", "other-222") == (ERR_PERMISSION, "locked")
