""" "Vergiss, dass ...": the list, the question back and the deletion (BEF-gedaechtnis-G004).
All facts are made up."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from nox.core.feedback import Unrecorded
from nox.core.orchestrator import Orchestrator
from nox.data.db import Database
from nox.data.repos import MemoryItemRepository
from nox.memory.forget import ForgetGate
from nox.memory.items import MemoryService
from tests.unit.fakes import MonotonicClock, make_orchestrator

FACTS = [
    "Der Nutzer mag Kaffee ohne Zucker.",
    "Der Nutzer trinkt abends Kamillentee.",
    "Die Katze heisst Minka.",
    "Der Hund heisst Bello.",
    "Die Schwester Lena wohnt in Musterstadt.",
    "Der Bruder Tom wohnt in Beispielhausen.",
    "Der Nutzer hat eine Allergie gegen Haselnüsse.",
    "Das Auto ist ein blauer Kombi.",
    "Der Ersatzschlüssel liegt bei Frau Sommer.",
    "Der Nutzer spielt freitags Badminton.",
    "Der Zahnarzt ist Doktor Winter.",
    "Die Lieblingsfarbe ist Grün.",
    "Der Nutzer arbeitet dienstags von zuhause.",
    "Der Geburtstag von Mama ist im Mai.",
    "Der Nutzer lernt Spanisch.",
    "Das Fahrrad steht im Keller.",
    "Der Nutzer mag keine Oliven.",
    "Die Wohnung liegt im dritten Stock.",
    "Der Nutzer sammelt alte Landkarten.",
    "Der Nachbar Herr Vogel gießt im Urlaub die Pflanzen.",
]

#: (sentence, index of the one fact it means)
SENTENCES: list[tuple[str, int]] = [
    ("Vergiss, dass ich Kaffee ohne Zucker mag.", 0),
    ("Nox, vergiss bitte, dass ich abends Kamillentee trinke", 1),
    ("vergiss dass die Katze Minka heißt", 2),
    ("Vergiss alles über Bello", 3),
    ("Vergiss was du über Lena weißt", 4),
    ("Vergiss, was ich dir über Tom gesagt habe.", 5),
    ("Vergiss, dass ich eine Haselnuss Allergie habe", 6),
    ("Lösche aus deinem Gedächtnis, dass das Auto ein blauer Kombi ist", 7),
    ("Vergiss, dass der Ersatzschlüssel bei Frau Sommer liegt", 8),
    ("Vergiss bitte dass ich Badminton spiele", 9),
    ("Vergiss, dass mein Zahnarzt Doktor Winter ist", 10),
    ("Vergiss, dass meine Lieblingsfarbe Grün ist", 11),
    ("Vergiss, dass ich dienstags von zuhause arbeite", 12),
    ("Vergiss alles über den Geburtstag von Mama", 13),
    ("Vergiss, dass ich Spanisch lerne", 14),
    ("forget that the Fahrrad is in the Keller", 15),
    ("Vergiss, dass ich keine Oliven mag", 16),
    ("Vergiss, dass die Wohnung im dritten Stock liegt", 17),
    ("Vergiss, dass ich alte Landkarten sammle", 18),
    ("Forget everything about Herr Vogel", 19),
]


class Privacy:
    def allows_memory_write(self) -> bool:
        return True


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "nox.db")
    database.migrate()
    yield database
    database.close()


class Audit:
    def __init__(self) -> None:
        self.lines: list[dict[str, Any]] = []

    def append(self, **line: Any) -> None:
        self.lines.append(line)


async def setup(
    db: Database, facts: list[str] = FACTS
) -> tuple[ForgetGate, MemoryService, MonotonicClock, Audit]:
    memory = MemoryService(MemoryItemRepository(db), Privacy())
    for fact in facts:
        await memory.create(fact, type="user", source="test")
    clock, audit = MonotonicClock(), Audit()
    return ForgetGate(memory, clock=clock, audit=audit), memory, clock, audit


def texts(db: Database) -> set[str]:
    return {str(r["text"]) for r in db.fetch_all("SELECT text FROM memory_items")}


async def say(gate: ForgetGate, text: str, conversation: str = "c") -> str | None:
    return await gate.handle(text, "de", conversation, on_air=False)


@pytest.mark.parametrize(("sentence", "meant"), SENTENCES)
async def test_the_meant_entry_is_asked_about_and_only_it_goes(
    db: Database, sentence: str, meant: int
) -> None:
    gate, _, _, audit = await setup(db)

    asked = await say(gate, sentence)

    assert isinstance(asked, Unrecorded) and FACTS[meant] in asked
    assert texts(db) == set(FACTS)  # nothing goes before the yes
    if "Nummer" in asked:
        number = asked[: asked.index(FACTS[meant])].rstrip().rsplit(" ", 1)[-1].rstrip(")")
        done = await say(gate, f"Nummer {number}")
    else:
        done = await say(gate, "Ja, vergiss es.")
    assert done == "Vergessen."
    assert texts(db) == set(FACTS) - {FACTS[meant]}
    assert [line["action"] for line in audit.lines] == ["forget"]
    assert FACTS[meant] not in str(audit.lines)


async def test_several_matches_are_listed_and_one_yes_is_not_enough(db: Database) -> None:
    facts = ["Lena mag Tee.", "Lena wohnt in Musterstadt.", "Tom mag Tee."]
    gate, _, _, _ = await setup(db, facts)

    asked = await say(gate, "Vergiss alles über Lena")
    again = await say(gate, "Ja")

    assert asked is not None and "1)" in asked and "2)" in asked and "Tom" not in asked
    assert again is not None and "Nummer" in again
    assert texts(db) == set(facts)
    assert await say(gate, "alle") == "Vergessen."
    assert texts(db) == {"Tom mag Tee."}


@pytest.mark.parametrize("answer", ["Nein", "nein, lass das", "abbrechen", "Wie spät ist es?"])
async def test_anything_but_a_yes_keeps_the_entry(db: Database, answer: str) -> None:
    gate, _, _, _ = await setup(db)
    await say(gate, "Vergiss, dass die Katze Minka heißt")

    await say(gate, answer)

    assert await say(gate, "Ja") is None
    assert texts(db) == set(FACTS)


async def test_the_yes_counts_only_in_its_conversation_and_for_a_minute(db: Database) -> None:
    gate, _, clock, _ = await setup(db)
    await say(gate, "Vergiss, dass die Katze Minka heißt")
    assert await say(gate, "Ja", conversation="other") is None
    clock.advance(61)
    assert await say(gate, "Ja") is None
    assert texts(db) == set(FACTS)


@pytest.mark.parametrize(
    "sentence",
    [
        "Vergiss nicht, dass ich Kaffee mag",
        "Vergiss es",
        "Vergiss das",
        "Forget about it, what time is it?",
        "Ich vergesse immer meine Schlüssel",
        "Ja",
    ],
)
async def test_other_sentences_are_left_to_the_conversation(db: Database, sentence: str) -> None:
    gate, _, _, _ = await setup(db)
    assert gate.claims(sentence) is False
    assert await say(gate, sentence) is None


async def test_nothing_found_is_said_honestly(db: Database) -> None:
    gate, _, _, _ = await setup(db)
    answer = await say(gate, "Vergiss, dass ich einen Papagei habe")
    assert answer is not None and "nichts gespeichert" in answer
    assert texts(db) == set(FACTS)


async def test_on_air_nothing_is_listed_or_deleted(db: Database) -> None:
    gate, _, _, _ = await setup(db)
    answer = await gate.handle("Vergiss alles über Bello", "de", "c", on_air=True)
    assert answer is not None and "Bello" not in answer
    assert await say(gate, "Ja") is None


async def test_a_yes_twice_at_once_deletes_once(db: Database) -> None:
    gate, _, _, audit = await setup(db)
    await say(gate, "Vergiss, dass die Katze Minka heißt")
    answers = await asyncio.gather(say(gate, "Ja"), say(gate, "Ja"))
    assert sorted(a or "" for a in answers) == ["", "Vergessen."]
    assert len(audit.lines) == 1


# -- in a conversation ----------------------------------------------------------------------------


async def conversation(db: Database) -> tuple[Orchestrator, Any, Any]:
    orch, _, router, _, turns = make_orchestrator()
    gate, _, _, _ = await setup(db)
    orch.command_gates.append(gate)
    await orch.start()
    return orch, router, turns


async def test_the_sentence_reaches_no_model_and_no_history(db: Database) -> None:
    orch, router, turns = await conversation(db)

    asked = await orch.handle_text("Vergiss, dass die Katze Minka heißt")
    done = await orch.handle_text("ja")

    assert asked.fast_path == done.fast_path == "command" and done.response == "Vergessen."
    assert router.requests == [] and turns.rows == []
    assert "Die Katze heisst Minka." not in texts(db)
    await orch.stop()


@pytest.mark.parametrize(
    "how",
    [{"follow_up": True}, {"untrusted": True}, {"unsure": True}, {"channel": "voice:node:desk"}],
)
async def test_words_that_may_not_be_the_users_delete_nothing(
    db: Database, how: dict[str, Any]
) -> None:
    orch, _, _ = await conversation(db)
    await orch.handle_text("Vergiss, dass die Katze Minka heißt", **how)
    await orch.handle_text("ja", **how)
    assert texts(db) == set(FACTS)
    await orch.stop()
