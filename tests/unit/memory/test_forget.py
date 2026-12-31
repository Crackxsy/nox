""" "Vergiss, dass ...": the list, the question back and the deletion (BEF-gedaechtnis-G004).
All facts are made up."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from nox.core.events import E
from nox.core.feedback import Unrecorded
from nox.core.orchestrator import VOICE_CHANNEL, Orchestrator
from nox.data.db import Database
from nox.data.repos import MemoryItemRepository
from nox.ipc.handlers.core import ChatSend, CoreHandlers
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


async def forgetting(db: Database) -> Orchestrator:
    orch, *_ = make_orchestrator()
    gate, *_ = await setup(db)
    orch.command_gates.append(gate)
    await orch.start()
    return orch


def at_the_computer(orch: Orchestrator) -> Orchestrator:
    """Every typed sentence of `orch` is the owner's own, on this computer."""
    orch.handle_text = partial(orch.handle_text, local_owner=True)  # type: ignore[method-assign]
    return orch


async def conversation(db: Database) -> tuple[Orchestrator, Any, Any]:
    orch, _, router, _, turns = make_orchestrator()
    gate, _, _, _ = await setup(db)
    orch.command_gates.append(gate)
    await orch.start()
    return at_the_computer(orch), router, turns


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


# -- an open question is narrow -------------------------------------------------------------------

TWO = ["Lena mag Tee.", "Lena wohnt in Musterstadt.", "Tom mag Tee."]


class Phrase:
    """A preset-like shortcut: it knows one sentence and answers it."""

    def __init__(self, sentence: str) -> None:
        self.sentence = sentence

    def claims(self, text: str) -> bool:
        return text == self.sentence

    async def handle(self, text: str, language: str, conversation: str = "") -> str | None:
        return "Erledigt." if text == self.sentence else None


async def listing(db: Database) -> tuple[Orchestrator, ForgetGate, MonotonicClock]:
    orch, *_ = make_orchestrator()
    gate, _, clock, _ = await setup(db, TWO)
    orch.command_gates.append(gate)
    await orch.start()
    at_the_computer(orch)
    asked = await orch.handle_text("Vergiss alles über Lena")
    assert "1)" in asked.response and "2)" in asked.response
    return orch, gate, clock


@pytest.mark.parametrize("answer", ["Nummer 1", "zwei", "die zwei", "alle"])
async def test_an_unsurely_heard_pick_is_asked_again_and_deletes_nothing(
    db: Database, answer: str
) -> None:
    orch, _, _ = await listing(db)

    turn = await orch.handle_text(answer, unsure=True)

    assert turn.fast_path == "unsure" and answer in turn.response
    assert texts(db) == set(TWO)
    assert (await orch.handle_text(answer)).response == "Vergessen."  # said again, clearly
    await orch.stop()


async def test_a_pick_without_the_name_is_asked_again_and_stays_open(db: Database) -> None:
    orch, _, _ = await listing(db)
    turn = await orch.handle_text("zwei", follow_up=True)
    assert turn.fast_path == "needs_name" and texts(db) == set(TWO)
    assert (await orch.handle_text("zwei")).response == "Vergessen."
    await orch.stop()


@pytest.mark.parametrize("kind", ["preset_gate", "mode_gate", "settings_gate", "music_gate"])
async def test_a_shortcut_said_in_between_ends_the_question(db: Database, kind: str) -> None:
    orch, _, _ = await listing(db)
    setattr(orch, kind, Phrase("Licht an"))

    await orch.handle_text("Licht an")
    await orch.handle_text("alle")

    assert texts(db) == set(TWO)
    await orch.stop()


@pytest.mark.parametrize(
    ("between", "how"),
    [
        ("Wie spät ist es?", {}),
        ("Erzähl mir etwas über Delfine", {}),
        ("Erzähl mir etwas über Delfine", {"follow_up": True}),
        ("Nein", {"follow_up": True}),
        ("Nein", {}),
    ],
)
async def test_anything_else_said_in_between_ends_the_question(
    db: Database, between: str, how: dict[str, Any]
) -> None:
    orch, _, _ = await listing(db)

    await orch.handle_text(between, **how)
    await orch.handle_text("alle")

    assert texts(db) == set(TWO)
    await orch.stop()


async def test_a_new_forget_sentence_without_the_name_ends_the_old_question(db: Database) -> None:
    orch, _, _ = await listing(db)
    await orch.handle_text("Vergiss alles über Tom", follow_up=True)
    await orch.handle_text("alle")
    assert texts(db) == set(TWO)
    await orch.stop()


async def test_an_old_or_foreign_question_claims_no_answer(db: Database) -> None:
    orch, gate, clock = await listing(db)

    elsewhere = await orch.handle_text("alle", follow_up=True, channel="text")
    assert elsewhere.fast_path != "needs_name"
    assert gate.claims("alle", "another conversation") is False

    clock.advance(61)
    late = await orch.handle_text("alle", unsure=True)
    assert late.fast_path != "unsure"
    assert texts(db) == set(TWO)
    await orch.stop()


# -- sentences that end before a turn -------------------------------------------------------------


ONE_MATCH = ["Lena mag Tee.", "Tom wohnt in Musterstadt."]


async def one_question(db: Database) -> tuple[Orchestrator, Any]:
    orch, bus, *_ = make_orchestrator()
    gate, *_ = await setup(db, ONE_MATCH)
    orch.command_gates.append(gate)
    await orch.start()
    asked = await orch.handle_text("Vergiss, dass Lena Tee mag", channel=VOICE_CHANNEL)
    assert "Nox, ja" in asked.response
    return orch, bus


async def yes(orch: Orchestrator) -> None:
    await orch.handle_text("Nox, ja", channel=VOICE_CHANNEL)


@pytest.mark.parametrize("stop", ["Nox, abbrechen", "cancel", "Stopp", "Nox, halt", "brich ab"])
@pytest.mark.parametrize("barge_in", [True, False])
async def test_a_stop_ends_the_open_question(db: Database, stop: str, barge_in: bool) -> None:
    orch, _ = await one_question(db)
    await orch.handle_text(stop, channel=VOICE_CHANNEL, barge_in=barge_in)
    await yes(orch)
    assert texts(db) == set(ONE_MATCH)
    await orch.stop()


@pytest.mark.parametrize("event", [E.VOICE_STOP_PHRASE, E.SECURITY_KILL_SWITCH])
async def test_a_stop_heard_without_a_transcript_ends_the_question(
    db: Database, event: str
) -> None:
    orch, bus = await one_question(db)

    await bus.fire(event, {"language": "de"})
    await bus.fire(E.SYSTEM_STARTED, {})  # resumed, should it have been the kill switch
    await yes(orch)

    assert texts(db) == set(ONE_MATCH)
    await orch.stop()


@pytest.mark.parametrize("sentence", ["neues Gespräch", "lass uns streamen"])
async def test_an_unsurely_heard_command_ends_the_question(db: Database, sentence: str) -> None:
    orch, _ = await one_question(db)
    orch.mode_gate = Phrase("lass uns streamen")

    turn = await orch.handle_text(sentence, channel=VOICE_CHANNEL, unsure=True)
    assert turn.fast_path == "unsure"
    await yes(orch)

    assert texts(db) == set(ONE_MATCH)
    await orch.stop()


@pytest.mark.parametrize(
    ("sentence", "said"),
    [
        ("Vergiss alles über Lena", "am Computer"),
        ("forget everything about Lena", "at the computer"),
    ],
)
async def test_over_remote_access_nothing_is_read_out_or_forgotten(
    db: Database, sentence: str, said: str
) -> None:
    orch, _, router, *_ = make_orchestrator()
    gate, *_ = await setup(db, TWO)
    orch.command_gates.append(gate)
    await orch.start()
    language = "de" if said == "am Computer" else "en"

    turn = await orch.handle_text(sentence, language=language, channel="remote:phone")
    await orch.handle_text("alle", language=language, channel="remote:phone")

    assert said in turn.response and "Lena" not in turn.response
    assert texts(db) == set(TWO)
    assert len(router.requests) == 1  # only "alle": the forget sentence never reached the model
    await orch.stop()


# -- who is asking --------------------------------------------------------------------------------


async def chat(orch: Orchestrator, role: str, client_id: str, *sentences: str) -> list[str]:
    """`chat.send` as the hub runs it for a client of `role`."""
    policy = SimpleNamespace(chat_untrusted=lambda _client: False)
    core = SimpleNamespace(orchestrator=orch, registry=SimpleNamespace(policy=policy))
    handlers = CoreHandlers(cast(Any, core))

    async def stream(_payload: dict[str, Any], _done: bool = False) -> None:
        return None

    ctx = cast(Any, SimpleNamespace(client_id=client_id, role=role, client=None, stream=stream))
    return [(await handlers.chat_send(ctx, ChatSend(text=s)))["text"] for s in sentences]


@pytest.mark.parametrize("client_id", ["device:phone", "dashboard:1", "voice"])
async def test_a_client_with_the_device_role_deletes_nothing(db: Database, client_id: str) -> None:
    orch = await forgetting(db)

    said = await chat(orch, "device", client_id, "Vergiss, dass die Katze Minka heißt", "ja")

    assert "am Computer" in said[0] and "Minka" not in said[0]
    assert texts(db) == set(FACTS)
    await orch.stop()


@pytest.mark.parametrize("role", ["shell", "dashboard"])
async def test_the_shell_and_the_local_dashboard_delete(db: Database, role: str) -> None:
    orch = await forgetting(db)

    said = await chat(orch, role, f"{role}:1", "Vergiss, dass die Katze Minka heißt", "ja")

    assert said[1] == "Vergessen." and "Die Katze heisst Minka." not in texts(db)
    await orch.stop()


@pytest.mark.parametrize("channel", ["chat", "chat:dashboard:1", "phone:x", "remote:phone"])
async def test_a_caller_that_does_not_say_it_is_local_deletes_nothing(
    db: Database, channel: str
) -> None:
    orch = await forgetting(db)

    await orch.handle_text("Vergiss, dass die Katze Minka heißt", channel=channel)
    await orch.handle_text("ja", channel=channel)

    assert texts(db) == set(FACTS)
    await orch.stop()


async def test_the_local_voice_deletes(db: Database) -> None:
    orch = await forgetting(db)

    await orch.handle_text("Vergiss, dass die Katze Minka heißt", channel=VOICE_CHANNEL)
    await orch.handle_text("Nox, ja", channel=VOICE_CHANNEL)

    assert "Die Katze heisst Minka." not in texts(db)
    await orch.stop()
