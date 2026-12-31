"""Retention removes only what a verified chain holds, and writes down what it removed."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import closing
from pathlib import Path

import pytest

from nox.security import audit as audit_module
from nox.security.audit import HistoryRefusedError, SqliteAuditLog
from nox.security.constants import KILL_KEPT_ACTION
from tests.unit.fakes import MutableClock

DAY_S = 86_400
PERIODS = {"security_days": 730, "normal_days": 14}


def _add(audit: SqliteAuditLog, target: str, **kw: object) -> int:
    fields: dict[str, object] = {
        "actor": "nox.chat",
        "tool": "network",
        "action": "request",
        "target": target,
        "decision": "allow",
        "result": "ok",
    }
    fields.update(kw)
    return audit.append(**fields)  # type: ignore[arg-type]


def _targets(conn: sqlite3.Connection) -> list[str]:
    return [r[0] for r in conn.execute("SELECT target FROM audit_log WHERE tool != 'audit'")]


@pytest.fixture
def aged(conn: sqlite3.Connection, clock: MutableClock) -> SqliteAuditLog:
    """Rows 1 and 3 are expired routine, 2 and 4 are kept."""
    audit = SqliteAuditLog(conn, clock=clock)
    _add(audit, "1")
    _add(audit, "2", decision="deny", result="denied")
    _add(audit, "3")
    clock.advance(20 * DAY_S)
    _add(audit, "4")
    return audit


def test_old_refusals_do_not_fill_the_batch(
    conn: sqlite3.Connection, clock: MutableClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(audit_module, "PURGE_BATCH_ROWS", 2)
    audit = SqliteAuditLog(conn, clock=clock)
    for name in ("1", "2"):
        _add(audit, name, decision="deny", result="denied")
    _add(audit, "3", result="error")
    _add(audit, "4")
    clock.advance(20 * DAY_S)
    _add(audit, "5")

    assert audit.purge_expired(**PERIODS) == 1
    assert _targets(conn) == ["1", "2", "3", "5"]


def test_a_purge_waits_for_a_walk_in_another_thread(
    aged: SqliteAuditLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(audit_module, "VERIFY_CHUNK_ROWS", 2)
    aged.purge_expired(**{**PERIODS, "normal_days": 30})  # nothing to remove yet
    walking, go_on = threading.Event(), threading.Event()
    compute = SqliteAuditLog.compute_hash
    walker: list[threading.Thread] = []
    verdicts: list[bool] = []

    def slow(entry: object, prev_hash: str) -> str:
        if walker and threading.current_thread() is walker[0] and not walking.is_set():
            walking.set()
            go_on.wait(5)
        return compute(entry, prev_hash)  # type: ignore[arg-type]

    monkeypatch.setattr(aged, "compute_hash", slow)
    walker.append(threading.Thread(target=lambda: verdicts.append(aged.verify_chain())))
    walker[0].start()
    assert walking.wait(5)
    purge = threading.Thread(target=lambda: aged.purge_expired(**PERIODS))
    purge.start()
    purge.join(0.3)
    waited = purge.is_alive()
    go_on.set()
    walker[0].join(5)
    purge.join(5)

    assert waited
    assert verdicts == [True]
    assert aged.verify_chain()


def test_a_row_changed_before_the_checkpoint_stops_the_purge(
    conn: sqlite3.Connection, aged: SqliteAuditLog
) -> None:
    assert aged.verify_since_checkpoint().ok
    conn.execute("DROP TRIGGER audit_log_no_update")
    conn.execute("UPDATE audit_log SET target = 'x' WHERE seq = 2")
    conn.commit()

    assert aged.purge_expired(**PERIODS) == 0
    assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 4


def test_a_link_that_no_longer_fits_rolls_the_removal_back(
    conn: sqlite3.Connection, aged: SqliteAuditLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn.execute("INSERT INTO audit_log_segment VALUES (4, 4, 'no', 'no', 'now')")
    conn.commit()
    monkeypatch.setattr(
        aged,
        "verify_chain_detailed",
        lambda: audit_module.ChainVerification(ok=True),
    )
    before = _targets(conn)

    assert aged.purge_expired(**PERIODS) == 0
    assert _targets(conn) == before
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("DELETE FROM audit_log")


def test_every_removal_is_written_into_the_chain(
    conn: sqlite3.Connection, aged: SqliteAuditLog
) -> None:
    hashes = dict(conn.execute("SELECT seq, hash FROM audit_log"))

    assert aged.purge_expired(**PERIODS) == 2

    last = aged.entries()[-1]
    assert (last.tool, last.action) == ("audit", "audit.purge_segment")
    written = aged.details(last.seq)["segments"]
    for value in (hashes[1], hashes[3]):
        assert value in written
    assert aged.verify_chain()


def test_a_segment_without_its_line_in_the_chain_is_not_accepted(
    conn: sqlite3.Connection, aged: SqliteAuditLog
) -> None:
    row = conn.execute("SELECT prev_hash, hash FROM audit_log WHERE seq = 2").fetchone()
    conn.execute("INSERT INTO audit_log_segment VALUES (2, 2, ?, ?, 'now')", tuple(row))
    conn.execute("DROP TRIGGER audit_log_no_delete")
    conn.execute("DELETE FROM audit_log WHERE seq = 2")

    result = aged.verify_chain_detailed()
    assert not result.ok and result.first_bad_seq == 2


def test_an_expired_line_hands_its_segments_on(
    conn: sqlite3.Connection, aged: SqliteAuditLog, clock: MutableClock
) -> None:
    aged.purge_expired(**PERIODS)
    clock.advance(800 * DAY_S)
    _add(aged, "5")

    assert aged.purge_expired(**PERIODS) == 3
    assert aged.verify_chain() and aged.verify_since_checkpoint().ok
    clock.advance(800 * DAY_S)
    _add(aged, "6")
    assert aged.purge_expired(**PERIODS) > 0
    assert aged.verify_chain()


@pytest.mark.parametrize(
    "statement",
    ["DELETE FROM audit_log_segment", "UPDATE audit_log_segment SET last_seq = 9"],
)
def test_the_segment_table_is_append_only(
    conn: sqlite3.Connection, aged: SqliteAuditLog, statement: str
) -> None:
    aged.purge_expired(**PERIODS)

    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute(statement)


# ---- the checkpoint row ------------------------------------------------------------------------


def _without_newest_row(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TRIGGER audit_log_no_delete")
    conn.execute("DELETE FROM audit_log WHERE seq = (SELECT MAX(seq) FROM audit_log)")
    conn.commit()


def test_a_removed_checkpoint_row_fails_the_check(
    conn: sqlite3.Connection, clock: MutableClock
) -> None:
    audit = SqliteAuditLog(conn, clock=clock)
    for name in ("1", "2", "3"):
        _add(audit, name)
    assert audit.verify_since_checkpoint().ok
    _without_newest_row(conn)

    for verdict in (audit.verify_since_checkpoint(), audit.verify_chain_detailed()):
        assert not verdict.ok
        assert verdict.first_bad_seq == 3


def test_a_row_written_in_place_of_the_checkpoint_row_fails_the_check(
    conn: sqlite3.Connection, clock: MutableClock
) -> None:
    audit = SqliteAuditLog(conn, clock=clock)
    for name in ("1", "2"):
        _add(audit, name)
    assert audit.verify_since_checkpoint().ok
    _without_newest_row(conn)
    _add(audit, "forged")

    assert not audit.verify_since_checkpoint().ok
    assert not audit.verify_chain_detailed().ok


# ---- deleting the history ----------------------------------------------------------------------


def test_clearing_the_history_removes_the_entries_and_keeps_the_chain_whole(
    conn: sqlite3.Connection, clock: MutableClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(audit_module, "PURGE_BATCH_ROWS", 2)
    audit = SqliteAuditLog(conn, clock=clock)
    for name in ("1", "2", "3", "4", "5"):
        _add(audit, name, decision="deny", result="denied")
    _add(audit, "stop", actor="user", tool="killswitch", action=KILL_KEPT_ACTION)
    _add(audit, "6")
    _add(audit, "newest")
    clock.advance(1)

    assert audit.clear_history() == 6

    assert _targets(conn) == ["stop", "newest"]
    assert audit.verify_chain()
    assert audit.verify_since_checkpoint().ok


def test_clearing_up_to_a_moment_leaves_what_came_after(
    conn: sqlite3.Connection, clock: MutableClock
) -> None:
    audit = SqliteAuditLog(conn, clock=clock)
    _add(audit, "1")
    clock.advance(DAY_S)
    cut = clock()
    clock.advance(DAY_S)
    _add(audit, "2")
    _add(audit, "3")

    assert audit.clear_history(before=cut) == 1
    assert _targets(conn) == ["2", "3"]


def test_a_broken_history_is_not_cleared(conn: sqlite3.Connection, clock: MutableClock) -> None:
    audit = SqliteAuditLog(conn, clock=clock)
    for name in ("1", "2", "3"):
        _add(audit, name)
    conn.execute("DROP TRIGGER audit_log_no_update")
    conn.execute("UPDATE audit_log SET target = 'changed' WHERE seq = 2")
    conn.commit()

    with pytest.raises(HistoryRefusedError):
        audit.clear_history()
    assert _targets(conn) == ["1", "changed", "3"]


def test_clearing_leaves_no_readable_trace_in_the_file(tmp_path: Path, clock: MutableClock) -> None:
    path = tmp_path / "audit.db"
    with closing(sqlite3.connect(path, check_same_thread=False)) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        audit = SqliteAuditLog(conn, clock=clock)
        _add(audit, "zanzibar.example", decision="deny", result="denied")
        _add(audit, "newest")
        clock.advance(1)
        assert audit.clear_history() == 1
        files = [path, path.with_name("audit.db-wal")]
        assert not [f for f in files if f.is_file() and b"zanzibar" in f.read_bytes()]
