"""`nox.day.reminders`: a reminder survives, fires once, and can be withdrawn."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from nox.day.reminders import ReminderRepository, ReminderRow, ReminderScheduler

NOW = datetime(2026, 10, 15, 7, 0, tzinfo=UTC)


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[ReminderRepository]:
    from nox.data.db import Database

    db = Database(tmp_path / "nox.db")
    db.migrate()
    yield ReminderRepository(db)
    db.close()


def test_a_reminder_is_stored_tidy_and_listed_soonest_first(repo: ReminderRepository) -> None:
    later = repo.add(text="  Zahnarzt   anrufen ", due_at=NOW + timedelta(hours=2), source="tool")
    sooner = repo.add(text="Wasser trinken", due_at=NOW + timedelta(minutes=5))
    assert later.text == "Zahnarzt anrufen" and later.open and later.due_at.tzinfo is not None
    assert [r.id for r in repo.list_open()] == [sooner.id, later.id]
    assert repo.list_due(NOW) == []
    assert [r.id for r in repo.list_due(NOW + timedelta(minutes=5))] == [sooner.id]
    with pytest.raises(ValueError):
        repo.add(text="   ", due_at=NOW)


def test_cancelling_removes_it_from_the_open_list_but_keeps_the_record(
    repo: ReminderRepository,
) -> None:
    row = repo.add(text="Müll raus", due_at=NOW + timedelta(hours=1))
    assert repo.cancel(row.id) and not repo.cancel(row.id)
    assert repo.list_open() == []
    kept = repo.get(row.id)
    assert kept is not None and kept.cancelled_at is not None
    # the dashboard's day view hides cancelled ones
    assert repo.list_between(NOW, NOW + timedelta(days=1)) == []


async def test_the_scheduler_fires_each_due_reminder_exactly_once(repo: ReminderRepository) -> None:
    spoken: list[str] = []

    async def fire(reminder: ReminderRow) -> None:
        spoken.append(reminder.text)

    repo.add(text="Jetzt", due_at=NOW - timedelta(seconds=30))
    repo.add(text="Später", due_at=NOW + timedelta(hours=1))
    scheduler = ReminderScheduler(repo, fire=fire, clock=lambda: NOW)
    assert len(await scheduler.tick()) == 1 and spoken == ["Jetzt"]
    assert await scheduler.tick() == [] and spoken == ["Jetzt"]
    fired = repo.list_between(NOW - timedelta(hours=1), NOW + timedelta(days=1))
    assert [(r.text, r.fired_at is not None) for r in fired] == [("Jetzt", True), ("Später", False)]


async def test_a_failing_callout_stays_open_for_a_retry_and_does_not_stop_the_others(
    repo: ReminderRepository,
) -> None:
    calls: list[str] = []

    async def fire(reminder: ReminderRow) -> None:
        calls.append(reminder.text)
        if reminder.text == "kaputt":
            raise RuntimeError("speaker down")

    repo.add(text="kaputt", due_at=NOW - timedelta(minutes=2))
    repo.add(text="heil", due_at=NOW - timedelta(minutes=1))
    scheduler = ReminderScheduler(repo, fire=fire, clock=lambda: NOW)
    assert [repo.get(i).text for i in await scheduler.tick()] == ["heil"]  # type: ignore[union-attr]
    assert calls == ["kaputt", "heil"]
    # not delivered, so not lost: still open, and the next tick tries it again
    assert [r.text for r in repo.list_open()] == ["kaputt"]
    assert await scheduler.tick() == [] and calls == ["kaputt", "heil", "kaputt"]


async def test_a_callout_that_keeps_failing_is_given_up_after_a_bounded_number_of_tries(
    repo: ReminderRepository,
) -> None:
    from nox.day.reminders import MAX_FIRE_ATTEMPTS

    calls: list[str] = []

    async def fire(reminder: ReminderRow) -> None:
        calls.append(reminder.text)
        raise RuntimeError("speaker down")

    repo.add(text="kaputt", due_at=NOW - timedelta(minutes=2))
    scheduler = ReminderScheduler(repo, fire=fire, clock=lambda: NOW)
    for _ in range(MAX_FIRE_ATTEMPTS + 2):
        await scheduler.tick()
    assert len(calls) == MAX_FIRE_ATTEMPTS
    assert repo.list_open() == []  # recorded as attempted, not retried forever


async def test_a_crashing_tick_is_counted_for_the_health_check_not_swallowed(
    repo: ReminderRepository,
) -> None:
    async def fire(_reminder: ReminderRow) -> None:
        return None

    broken = {"yes": True}

    def deliverable() -> bool:
        if broken["yes"]:
            raise RuntimeError("config gone")
        return True

    scheduler = ReminderScheduler(repo, fire=fire, deliverable=deliverable)
    assert scheduler.tick_failures == 0 and scheduler.last_tick_error == ""
    await scheduler.run_once()  # the loop body: must not raise
    await scheduler.run_once()
    assert scheduler.tick_failures == 2 and scheduler.last_tick_error == "RuntimeError"
    assert scheduler.failing
    broken["yes"] = False
    await scheduler.run_once()
    assert not scheduler.failing and scheduler.tick_failures == 2  # the total stays for the record


async def test_start_and_stop_leave_no_task_behind(repo: ReminderRepository) -> None:
    async def fire(_reminder: ReminderRow) -> None:
        return None

    scheduler = ReminderScheduler(repo, fire=fire, poll_s=0.01)
    scheduler.start()
    await scheduler.stop()
    await scheduler.stop()  # idempotent


async def test_nothing_is_marked_fired_while_nothing_could_deliver_it(
    repo: ReminderRepository,
) -> None:
    spoken: list[str] = []

    async def fire(reminder: ReminderRow) -> None:
        spoken.append(reminder.text)

    repo.add(text="Jetzt", due_at=NOW - timedelta(seconds=30))
    deliverable = {"ok": False}
    scheduler = ReminderScheduler(
        repo, fire=fire, clock=lambda: NOW, deliverable=lambda: deliverable["ok"]
    )
    assert await scheduler.tick() == [] and spoken == []
    assert [r.text for r in repo.list_open()] == ["Jetzt"]  # still open, not lost
    deliverable["ok"] = True
    assert len(await scheduler.tick()) == 1 and spoken == ["Jetzt"]


async def test_an_undelivered_callout_stays_open_and_is_not_repeated_every_poll(
    repo: ReminderRepository,
) -> None:
    calls: list[str] = []
    seen = {"yes": False}
    now = {"at": NOW}

    async def fire(reminder: ReminderRow) -> bool:
        calls.append(reminder.text)
        return seen["yes"]

    repo.add(text="Jetzt", due_at=NOW - timedelta(seconds=30), source="tool")
    scheduler = ReminderScheduler(repo, fire=fire, clock=lambda: now["at"])
    assert await scheduler.tick() == []
    assert await scheduler.tick() == [] and calls == ["Jetzt"]  # held back, not spammed
    assert [(r.text, r.source) for r in repo.list_open()] == [("Jetzt", "tool")]
    seen["yes"] = True
    now["at"] = NOW + timedelta(minutes=10)
    assert len(await scheduler.tick()) == 1 and repo.list_open() == []


async def test_a_callout_cut_off_by_a_crash_is_replayed_exactly_once(
    repo: ReminderRepository,
) -> None:
    class Crash(BaseException):
        pass

    calls: list[str] = []

    async def fire(reminder: ReminderRow) -> None:
        calls.append(reminder.source)
        raise Crash  # nothing after the callout runs, as in a killed process

    repo.add(text="Jetzt", due_at=NOW - timedelta(seconds=30), source="tool")
    for _restart in range(2):
        with pytest.raises(Crash):
            await ReminderScheduler(repo, fire=fire, clock=lambda: NOW).tick()
    assert await ReminderScheduler(repo, fire=fire, clock=lambda: NOW).tick() == []
    assert calls == ["tool", "tool"] and repo.list_open() == []


async def test_a_voice_that_never_works_is_not_retried_without_end(
    repo: ReminderRepository,
) -> None:
    from nox.day.reminders import MAX_FIRE_ATTEMPTS

    calls: list[str] = []
    screen = {"there": False}
    now = {"at": NOW}

    async def fire(reminder: ReminderRow) -> bool:
        calls.append(reminder.text)
        return screen["there"]

    repo.add(text="Jetzt", due_at=NOW - timedelta(seconds=30))
    scheduler = ReminderScheduler(
        repo, fire=fire, clock=lambda: now["at"], on_screen=lambda: screen["there"]
    )
    for _ in range(MAX_FIRE_ATTEMPTS * 4):
        await scheduler.tick()
        now["at"] += timedelta(minutes=10)
    assert len(calls) == MAX_FIRE_ATTEMPTS
    assert [r.text for r in repo.list_open()] == ["Jetzt"]  # kept for a screen
    screen["there"] = True
    assert len(await scheduler.tick()) == 1 and repo.list_open() == []
