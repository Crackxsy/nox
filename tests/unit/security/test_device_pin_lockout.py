"""Wrong PINs from paired devices never close the door on this machine, and stay counted."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from nox.data.db import Database
from nox.ipc.errors import IpcError
from nox.security.device_pin import DEFAULT_PIN_FAILURES, DevicePinGuard
from nox.security.gate import SecurityChangeGate
from nox.security.pin_attempts import SqlitePinAttemptStore
from nox.security.secrets import InMemorySecretStore, PinManager
from tests.unit.security.test_device_pin import PIN, Revoked, ctx

WRONG = "902817"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def manager(
    secrets: InMemorySecretStore, database: Database | None = None, **kwargs: object
) -> PinManager:
    attempts = (
        None
        if database is None
        else SqlitePinAttemptStore(database.connection, lock=database.lock)
    )
    return PinManager(secrets, attempts=attempts, prefer_argon2=False, **kwargs)  # type: ignore[arg-type]


def guard_for(pin: PinManager, revoked: Revoked) -> DevicePinGuard:
    gate = SecurityChangeGate(pin, required=True)
    return DevicePinGuard(lambda: gate, revoked)


async def refusal(guard: DevicePinGuard, device: str, pin: str) -> str:
    with pytest.raises(IpcError) as refused:
        await guard.require(ctx("device", f"device:{device}"), pin, "lan.pair")
    return str(refused.value.details["reason"])


def with_pin() -> PinManager:
    pin = manager(InMemorySecretStore())
    pin.set_pin(PIN, by="test")
    return pin


async def test_many_devices_cannot_lock_the_local_entry() -> None:
    pin = with_pin()
    guard = guard_for(pin, Revoked())
    for number in range(4):
        for _ in range(DEFAULT_PIN_FAILURES):
            await refusal(guard, f"stolen{number}", WRONG)
    assert not pin.is_locked()
    assert pin.verify_pin(PIN).ok


async def test_all_devices_together_are_still_locked_out() -> None:
    """Separate counting must not mean unlimited guessing: devices share one lockout."""
    pin = with_pin()
    guard = guard_for(pin, Revoked())
    for number in range(5):
        await refusal(guard, f"phone{number}", WRONG)
    # The right PIN from a sixth device is not even looked at.
    assert await refusal(guard, "phone9", PIN) == "pin_wrong"
    assert pin.verify_pin(PIN).ok
    # The owner proved themself here, so their devices work again.
    await guard.require(ctx("device", "device:phone9"), PIN, "lan.pair")


async def test_a_device_lockout_ends(tmp_path: Path) -> None:
    clock = Clock()
    secrets = InMemorySecretStore()
    database = Database(tmp_path / "nox.db")
    pin = manager(secrets, database, monotonic_clock=clock, lockout_s=0.0)
    pin.set_pin(PIN, by="test")
    guard = guard_for(pin, Revoked())
    for number in range(5):
        await refusal(guard, f"phone{number}", WRONG)
    await guard.require(ctx("device", "device:phone9"), PIN, "lan.pair")
    database.close()


async def test_a_local_lockout_still_holds_for_devices() -> None:
    pin = with_pin()
    guard = guard_for(pin, Revoked())
    for _ in range(5):
        pin.verify_pin(WRONG)
    assert await refusal(guard, "abc", PIN) == "pin_wrong"
    # A right PIN that was never checked counts against nobody.
    assert guard.failures("abc") == 0


async def test_a_device_count_survives_a_restart(tmp_path: Path) -> None:
    secrets = InMemorySecretStore()
    database = Database(tmp_path / "nox.db")
    first = manager(secrets, database)
    first.set_pin(PIN, by="test")
    revoked = Revoked()
    for _ in range(DEFAULT_PIN_FAILURES - 1):
        await refusal(guard_for(first, revoked), "abc", WRONG)
    database.close()

    database = Database(tmp_path / "nox.db")
    guard = guard_for(manager(secrets, database), revoked)
    assert guard.failures("abc") == DEFAULT_PIN_FAILURES - 1
    assert await refusal(guard, "abc", WRONG) == "removed"
    assert revoked.calls == [("abc", "wrong_pin")]
    database.close()


async def test_guesses_sent_at_once_are_not_more_guesses() -> None:
    pin = with_pin()
    revoked = Revoked()
    guard = guard_for(pin, revoked)
    answers = await asyncio.gather(
        *(refusal(guard, "abc", f"81{number:04d}") for number in range(12))
    )
    assert pin.device_failures("abc") == DEFAULT_PIN_FAILURES
    assert "removed" in answers
    assert await refusal(guard, "abc", PIN) == "removed"


async def test_a_device_whose_removal_failed_gets_no_further_guess() -> None:
    pin = with_pin()
    calls: list[str] = []

    async def broken(device_id: str, reason: str) -> None:
        calls.append(device_id)
        if len(calls) == 1:
            raise OSError("the device list cannot be written")

    gate = SecurityChangeGate(pin, required=True)
    guard = DevicePinGuard(lambda: gate, broken)
    for _ in range(DEFAULT_PIN_FAILURES - 1):
        await refusal(guard, "abc", WRONG)
    with pytest.raises(OSError, match="device list"):
        await guard.require(ctx("device", "device:abc"), WRONG, "lan.pair")
    # Not even the right PIN, and the removal is tried again.
    assert await refusal(guard, "abc", PIN) == "removed"
    assert calls == ["abc", "abc"]


async def test_a_new_pin_starts_the_counts_again() -> None:
    pin = with_pin()
    guard = guard_for(pin, Revoked())
    await refusal(guard, "abc", WRONG)
    pin.set_pin("730518", by="test")
    assert guard.failures("abc") == 0
