"""A log that cannot be written is visible, and nothing that changes things runs without it."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from typing import Any

import pytest

from nox.core.events import HealthStatus
from nox.health.checks import make_audit_write_check, make_pin_check
from nox.security.audit_sink import QueuedAuditLog
from nox.security.secrets import InMemorySecretStore, PinManager
from tests.unit.fakes import record_health_details


class Disk:
    """An audit log whose disk can be pulled away."""

    def __init__(self) -> None:
        self.full = False
        self.written: list[str] = []

    def append(self, **entry: Any) -> int:
        if self.full:
            raise sqlite3.OperationalError("database or disk is full")
        self.written.append(f"{entry['action']}:{entry['result']}")
        return len(self.written)

    def verify_chain(self) -> bool:
        return True


def entry(action: str) -> dict[str, Any]:
    return {
        "actor": "a",
        "tool": "t",
        "action": action,
        "target": "",
        "decision": "allow",
        "result": "ok",
    }


async def test_a_failed_write_is_counted_and_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    details = record_health_details(monkeypatch)
    disk = Disk()
    audit = QueuedAuditLog(disk)
    check = make_audit_write_check(audit)
    try:
        assert (await check.probe())[0] is HealthStatus.AVAILABLE
        disk.full = True
        audit.append(**entry("lost"))
        audit.flush()
        audit.stop()  # waits for the writer thread to finish the entry
        assert (audit.failed_writes, audit.failing) == (1, True)
        assert (await check.probe())[0] is HealthStatus.UNAVAILABLE
        disk.full = False
        audit.append(**entry("back"))
        assert audit.failing is False
        status, reason = await check.probe()
        # The health line shows a fixed code, the count is in the local log.
        assert status is HealthStatus.LIMITED and reason == "audit_entries_lost"
        assert "1 lost" in details.text()
    finally:
        audit.stop()


def test_append_now_writes_in_order_and_raises_when_it_cannot() -> None:
    disk = Disk()
    audit = QueuedAuditLog(disk)
    try:
        audit.append(**entry("first"))
        audit.append_now(**entry("second"))
        assert disk.written == ["first:ok", "second:ok"]
        disk.full = True
        with pytest.raises(sqlite3.OperationalError):
            audit.append_now(**entry("third"))
        assert audit.failing is True
    finally:
        audit.stop()


def _pins() -> PinManager:
    return PinManager(
        InMemorySecretStore(), prefer_argon2=False, clock=lambda: datetime(2026, 12, 2, tzinfo=UTC)
    )


def test_a_new_pin_needs_six_characters() -> None:
    pins = _pins()
    with pytest.raises(ValueError, match="at least 6"):
        pins.set_pin("12345")
    pins.set_pin("123456")
    assert pins.verify_pin("123456").ok


async def test_an_older_short_pin_stays_valid_and_gets_a_hint() -> None:
    store = InMemorySecretStore()
    PinManager(store, prefer_argon2=False, min_length=4).set_pin("4711")
    pins = PinManager(store, prefer_argon2=False)
    check = make_pin_check(pins)
    assert (await check.probe())[0] is HealthStatus.AVAILABLE
    assert pins.verify_pin("4711").ok
    status, reason = await check.probe()
    # A fixed code; the dashboard words it as the hint to set a longer PIN.
    assert status is HealthStatus.LIMITED and reason == "pin_weak"
    pins.set_pin("471147")
    assert (await check.probe())[0] is HealthStatus.AVAILABLE


def test_a_correct_pin_starts_the_failure_count_again() -> None:
    pins = _pins()
    pins.set_pin("135790")
    for _ in range(4):
        assert not pins.verify_pin("000000").ok
    assert pins.verify_pin("135790").ok
    for _ in range(4):
        status = pins.verify_pin("000000")
    assert status.locked is False and status.remaining_attempts == 1
