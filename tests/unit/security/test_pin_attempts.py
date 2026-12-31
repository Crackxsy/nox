"""`nox.security.pin_attempts`: the failure counter shares the core's connection safely."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from nox.data.db import Database
from nox.security.pin_attempts import PinAttemptState, SqlitePinAttemptStore
from nox.security.secrets import InMemorySecretStore, PinManager


def test_the_counter_survives_a_new_store_on_the_same_database(tmp_path: Path) -> None:
    db = Database(tmp_path / "nox.db")
    until = datetime(2026, 10, 19, 12, 0, tzinfo=UTC)
    SqlitePinAttemptStore(db.connection, lock=db.lock).save(PinAttemptState(3, until))
    again = SqlitePinAttemptStore(db.connection, lock=db.lock)
    assert again.load() == PinAttemptState(failed=3, locked_until=until)
    again.clear()
    assert again.load() == PinAttemptState()
    db.close()


def test_a_save_inside_another_transaction_does_not_commit_it(tmp_path: Path) -> None:
    """The store used to call COMMIT on the shared connection - ending whatever transaction was
    open on it, so that transaction's rollback (or commit) then failed."""
    db = Database(tmp_path / "nox.db")
    db.execute("CREATE TABLE notes (x INTEGER)")
    store = SqlitePinAttemptStore(db.connection, lock=db.lock)
    with pytest.raises(RuntimeError, match="abort"), db.transaction():
        db.execute("INSERT INTO notes VALUES (1)")
        store.save(PinAttemptState(failed=1))
        raise RuntimeError("abort")
    assert db.fetch_one("SELECT count(*) FROM notes")[0] == 0  # type: ignore[index]
    db.close()


def test_a_save_from_another_thread_waits_for_a_transaction_on_the_shared_connection(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "nox.db")
    db.execute("CREATE TABLE notes (x INTEGER)")
    store = SqlitePinAttemptStore(db.connection, lock=db.lock)
    saver = threading.Thread(target=store.save, args=(PinAttemptState(failed=2),))
    with db.transaction():
        db.execute("INSERT INTO notes VALUES (1)")
        saver.start()
        saver.join(0.3)
        # It must still be waiting: a store with a lock of its own wrote (and committed) here.
        assert saver.is_alive()
        db.execute("INSERT INTO notes VALUES (2)")
    saver.join(5)
    assert not saver.is_alive()
    assert db.fetch_one("SELECT count(*) FROM notes")[0] == 2  # type: ignore[index]
    assert store.load().failed == 2
    db.close()


@pytest.mark.parametrize(
    ("table", "column", "garbage"),
    [
        ("pin_attempts", "locked_until", "not a date"),
        ("pin_attempts", "locked_until", "2026-10-19T12:00:00"),  # no time zone
        ("pin_attempts", "failed", "many"),
        ("pin_attempts", "failed", -1000),
        ("pin_guard", "locked_mono", "soon"),
        ("pin_guard", "locked_mono", float("inf")),
    ],
)
def test_a_damaged_lockout_entry_counts_as_one_lockout_that_ends(
    tmp_path: Path, table: str, column: str, garbage: object
) -> None:
    db = Database(tmp_path / "nox.db")
    now = [datetime(2026, 10, 19, 12, 0, tzinfo=UTC)]
    run = [1000.0]
    pin = PinManager(
        InMemorySecretStore(),
        attempts=SqlitePinAttemptStore(
            db.connection, lock=db.lock, clock=lambda: now[0], monotonic=lambda: run[0]
        ),
        clock=lambda: now[0],
        monotonic_clock=lambda: run[0],
    )
    pin.set_pin("246810")
    db.execute(f"UPDATE {table} SET {column} = ?", (garbage,))  # noqa: S608 - fixed names

    refused = pin.verify_pin("246810")

    assert not refused.ok and refused.locked
    # One lockout, not a new one with every look: the owner is never shut out for good.
    now[0] += timedelta(minutes=16)
    run[0] += 16 * 60
    assert pin.verify_pin("246810").ok
    db.close()


def test_a_restart_with_the_clock_set_forward_does_not_end_a_lockout(tmp_path: Path) -> None:
    db = Database(tmp_path / "nox.db")
    now = [datetime(2026, 10, 19, 12, 0, tzinfo=UTC)]
    run = [50_000.0]
    secrets = InMemorySecretStore()

    def manager() -> PinManager:
        return PinManager(
            secrets,
            attempts=SqlitePinAttemptStore(db.connection, lock=db.lock),
            clock=lambda: now[0],
            monotonic_clock=lambda: run[0],
        )

    pin = manager()
    pin.set_pin("246810")
    for _ in range(5):
        pin.verify_pin("000000")

    # The computer is restarted and its date set a day ahead.
    run[0], now[0] = 40.0, now[0] + timedelta(days=1)
    refused = manager().verify_pin("246810")
    assert not refused.ok and refused.locked
    assert refused.locked_until == now[0] + timedelta(seconds=15 * 60 - 40)

    # Once the computer has run as long as a lockout lasts, the owner is let in: never longer.
    run[0] = 15 * 60
    assert manager().verify_pin("246810").ok
    db.close()


def test_an_ended_lockout_does_not_come_back_after_a_restart(tmp_path: Path) -> None:
    db = Database(tmp_path / "nox.db")
    now = [datetime(2026, 10, 19, 12, 0, tzinfo=UTC)]
    run = [1800.0]
    secrets = InMemorySecretStore()

    def manager() -> PinManager:
        return PinManager(
            secrets,
            attempts=SqlitePinAttemptStore(db.connection, lock=db.lock),
            clock=lambda: now[0],
            monotonic_clock=lambda: run[0],
        )

    pin = manager()
    pin.set_pin("246810")
    for _ in range(5):
        pin.verify_pin("000000")

    # A day later the computer starts again; Nox starts with it, nobody enters a PIN yet.
    run[0], now[0] = 20.0, now[0] + timedelta(days=1)
    later = manager()

    # Its running time has passed the point the lockout was set at in the earlier run.
    run[0] = 2000.0
    assert later.verify_pin("246810").ok
    db.close()


def test_a_look_after_a_restart_keeps_the_lockout_counting_from_that_start(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "nox.db")
    now = [datetime(2026, 10, 19, 12, 0, tzinfo=UTC)]
    run = [30.0]
    store = SqlitePinAttemptStore(db.connection, lock=db.lock)
    pin = PinManager(
        InMemorySecretStore(),
        attempts=store,
        clock=lambda: now[0],
        monotonic_clock=lambda: run[0],
    )
    # Written by the run before this start of the computer.
    store.save(PinAttemptState(5, now[0] + timedelta(minutes=15), locked_mono=1800.0))

    assert pin.is_locked()
    assert store.load().locked_mono == 0.0
    db.close()
