"""What the audit log keeps: targets without secrets, and only for as long as configured."""

from __future__ import annotations

import sqlite3

import pytest

from nox.security.audit import SqliteAuditLog
from tests.unit.fakes import FakeBus, MutableClock

DAY_S = 86_400


def _add(audit: SqliteAuditLog, target: str = "t", **kw: object) -> int:
    fields: dict[str, object] = {
        "actor": "nox.chat",
        "tool": "files",
        "action": "write",
        "target": target,
        "decision": "allow",
        "result": "ok",
    }
    fields.update(kw)
    return audit.append(**fields)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("target", "stored"),
    [
        (
            "https://feeds.example.org/cal.ics?user=robin&key=abc#top",
            "https://feeds.example.org/cal.ics?...",
        ),
        ("open http://example.org/a#section now", "open http://example.org/a#... now"),
        ("https://robin:hunter22@example.org/x", "https://example.org/x"),
        ("tool --token abcdef123456", "tool --token [hidden]"),
        ("notes/today?.md", "notes/today?.md"),
    ],
)
def test_the_target_is_stored_without_secrets(
    conn: sqlite3.Connection, clock: MutableClock, target: str, stored: str
) -> None:
    bus = FakeBus()
    audit = SqliteAuditLog(conn, bus=bus, clock=clock)
    _add(audit, target)
    assert audit.entries()[0].target == stored
    assert conn.execute("SELECT target FROM audit_log").fetchone()[0] == stored
    assert audit.verify_chain()


def _old_and_new(audit: SqliteAuditLog, clock: MutableClock) -> None:
    _add(audit, "1 routine", tool="network", action="request")
    _add(audit, "2 refused", tool="network", decision="deny", result="denied")
    _add(audit, "3 read", details={"risk": "read"})
    _add(audit, "4 changed", details={"risk": "medium"})
    _add(audit, "5 routine", tool="network", action="request")
    clock.advance(20 * DAY_S)
    _add(audit, "6 fresh", tool="network", action="request")


def test_each_kind_of_entry_is_kept_for_its_own_period(
    conn: sqlite3.Connection, clock: MutableClock
) -> None:
    audit = SqliteAuditLog(conn, clock=clock)
    _old_and_new(audit, clock)

    assert audit.purge_expired(security_days=730, normal_days=14) == 3

    kept = [e.target for e in audit.entries() if e.tool != "audit"]
    assert kept == ["2 refused", "4 changed", "6 fresh"]
    assert audit.verify_chain()
    assert audit.verify_since_checkpoint().ok
    _add(audit, "7")
    assert audit.verify_since_checkpoint().ok and audit.verify_chain()
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("DELETE FROM audit_log")


def test_a_second_run_joins_what_the_first_one_left(
    conn: sqlite3.Connection, clock: MutableClock
) -> None:
    audit = SqliteAuditLog(conn, clock=clock)
    _old_and_new(audit, clock)
    audit.purge_expired(security_days=730, normal_days=14)
    clock.advance(800 * DAY_S)
    _add(audit, "7 newest")

    # Three entries and the row the first run wrote about its removals.
    assert audit.purge_expired(security_days=730, normal_days=14) == 4

    assert [e.target for e in audit.entries() if e.tool != "audit"] == ["7 newest"]
    assert audit.verify_chain() and audit.verify_since_checkpoint().ok


def test_the_newest_entry_and_the_newest_stop_stay(
    conn: sqlite3.Connection, clock: MutableClock
) -> None:
    audit = SqliteAuditLog(conn, clock=clock)
    _add(audit, tool="killswitch", action="kill_switch.kept")
    _add(audit)
    _add(audit)
    clock.advance(800 * DAY_S)

    assert audit.purge_expired(security_days=730, normal_days=14) == 1

    assert [e.seq for e in audit.entries()] == [1, 3, 4]  # 4 names the removal
    assert audit.stop_left_in_force() == "kill_switch.kept"
    assert audit.verify_chain()


def test_a_removed_row_that_was_never_expired_is_still_noticed(
    conn: sqlite3.Connection, clock: MutableClock
) -> None:
    audit = SqliteAuditLog(conn, clock=clock)
    _old_and_new(audit, clock)
    audit.purge_expired(security_days=730, normal_days=14)
    conn.execute("DROP TRIGGER audit_log_no_delete")
    conn.execute("DELETE FROM audit_log WHERE seq = 4")

    assert not audit.verify_chain()


def test_a_changed_row_stops_the_purge(conn: sqlite3.Connection, clock: MutableClock) -> None:
    audit = SqliteAuditLog(conn, clock=clock)
    _old_and_new(audit, clock)
    conn.execute("DROP TRIGGER audit_log_no_update")
    conn.execute("UPDATE audit_log SET target = 'changed' WHERE seq = 1")

    assert audit.purge_expired(security_days=730, normal_days=14) == 0
    assert audit.count() == 6
