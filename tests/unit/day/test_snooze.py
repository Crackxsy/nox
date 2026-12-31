""" "In zehn Minuten nochmal": a reminder that just went off comes back (BEF-gedaechtnis-G083)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from nox.data.db import Database
from nox.day.reminders import ReminderRepository, ReminderRow, ReminderScheduler
from nox.day.snooze import SnoozeGate
from tests.unit.fakes import MutableClock


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "nox.db")
    database.migrate()
    yield database
    database.close()


class Day:
    def __init__(self, db: Database) -> None:
        self.clock = MutableClock()
        self.repo = ReminderRepository(db)
        self.spoken: list[str] = []
        self.scheduler = ReminderScheduler(self.repo, fire=self.fire, clock=self.clock)
        self.gate = SnoozeGate(self.repo, clock=self.clock)

    async def fire(self, reminder: ReminderRow) -> bool:
        self.spoken.append(reminder.text)
        return True

    async def fired(self, text: str = "Tee abgiessen") -> ReminderRow:
        row = self.repo.add(text=text, due_at=self.clock())
        await self.scheduler.tick()
        return row

    async def say(self, text: str, *, on_air: bool = False) -> str | None:
        return await self.gate.handle(text, "de", "c", on_air=on_air)


@pytest.mark.parametrize(
    ("sentence", "minutes"),
    [
        ("In 10 Minuten nochmal", 10),
        ("in zehn Minuten noch mal.", 10),
        ("Nox, erinnere mich in 5 Minuten nochmal", 5),
        ("Erinner mich nochmal in einer Stunde", 60),
        ("Erinnere mich bitte in einer halben Stunde wieder daran", 30),
        ("nochmal in 15 Minuten", 15),
        ("in zwei Stunden nochmal erinnern", 120),
        ("Schlummern", 10),
        ("Schlummern für 20 Minuten", 20),
        ("Snooze", 10),
        ("Remind me again in 3 minutes", 3),
        ("In 25 minutes again", 25),
        ("Erinner mich später nochmal", 10),
    ],
)
async def test_the_reminder_that_went_off_comes_back(
    db: Database, sentence: str, minutes: int
) -> None:
    day = Day(db)
    row = await day.fired()

    answer = await day.say(sentence)

    assert answer is not None and "Tee abgiessen" in answer
    again = day.repo.get(row.id)
    assert again is not None and again.open
    assert again.due_at == day.clock() + timedelta(minutes=minutes)
    day.clock.advance(minutes * 60 - 1)
    await day.scheduler.tick()
    assert day.spoken == ["Tee abgiessen"]
    day.clock.advance(1)
    await day.scheduler.tick()
    assert day.spoken == ["Tee abgiessen"] * 2


@pytest.mark.parametrize(
    "sentence",
    [
        "Erinnere mich in 10 Minuten an den Müll",
        "Erinnere mich in 10 Minuten nochmal an den Müll",
        "Sag das nochmal",
        "in 10 Minuten",
        "nochmal",
        "in 0 Minuten nochmal",
        "in 100000 Minuten nochmal",
    ],
)
async def test_other_sentences_are_left_to_the_conversation(db: Database, sentence: str) -> None:
    day = Day(db)
    await day.fired()
    assert day.gate.claims(sentence) is False
    assert await day.say(sentence) is None


async def test_nothing_that_went_off_lately_means_nothing_to_snooze(db: Database) -> None:
    day = Day(db)
    day.repo.add(text="morgen", due_at=day.clock() + timedelta(days=1))
    assert await day.say("In 10 Minuten nochmal") is None
    await day.fired()
    day.clock.advance(3601)
    assert day.gate.claims("Schlummern") is False
    assert await day.say("Schlummern") is None


async def test_the_one_that_went_off_last_is_meant(db: Database) -> None:
    day = Day(db)
    await day.fired("erstens")
    day.clock.advance(120)
    await day.fired("zweitens")

    await day.say("Schlummern")

    assert [r.text for r in day.repo.list_open()] == ["zweitens"]


async def test_on_air_the_text_is_not_said(db: Database) -> None:
    day = Day(db)
    await day.fired("Arzt anrufen")
    answer = await day.say("Schlummern", on_air=True)
    assert answer is not None and "Arzt" not in answer


def waiting(day: Day) -> list[tuple[str, int]]:
    """Open reminders with the minutes until they are due."""
    return [
        (r.text, round((r.due_at - day.clock()).total_seconds() / 60)) for r in day.repo.list_open()
    ]


async def two_went_off(db: Database) -> Day:
    day = Day(db)
    await day.fired("alt")
    day.clock.advance(120)
    await day.fired("neu")
    return day


async def test_snoozing_twice_moves_the_same_one_and_no_older_one_returns(db: Database) -> None:
    day = await two_went_off(db)
    await day.say("Schlummern")
    day.clock.advance(5)
    assert day.gate.claims("Schlummern") is True

    answer = await day.say("Schlummern für 20 Minuten")

    assert answer is not None and "neu" in answer
    assert waiting(day) == [("neu", 20)]


async def test_after_it_went_off_again_it_can_be_put_off_again(db: Database) -> None:
    day = await two_went_off(db)
    await day.say("Schlummern")
    day.clock.advance(600)
    await day.scheduler.tick()
    await day.say("Schlummern")
    assert waiting(day) == [("neu", 10)]


async def test_a_callout_after_the_snooze_is_the_one_meant(db: Database) -> None:
    day = await two_went_off(db)
    await day.say("Schlummern")
    day.clock.advance(60)
    await day.fired("dazwischen")

    await day.say("Schlummern für 30 Minuten")

    assert waiting(day) == [("neu", 9), ("dazwischen", 30)]


async def test_a_cancelled_snooze_does_not_fall_back_to_an_older_one(db: Database) -> None:
    day = await two_went_off(db)
    await day.say("Schlummern")
    [row] = day.repo.list_open()
    assert day.repo.cancel(row.id)

    assert day.gate.claims("Schlummern") is False
    assert await day.say("Schlummern") is None
    assert day.repo.list_open() == []
