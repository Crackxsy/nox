"""Finding what was remembered: questions in whole sentences, entries without a vector, and
vectors that are made up later (BEF-gedaechtnis-G026, G027, G028). All facts are made up."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path

import pytest

from nox.data.db import Database
from nox.data.repos import MemoryItemRepository
from nox.memory.capture import FactCapture, UserProfile
from nox.memory.embeddings import EmbeddingService, SearchHit
from nox.memory.install import keep_embeddings
from nox.memory.items import MemoryService
from nox.memory.retrieval import RetrievalService, format_context
from nox.memory.vault_index import VaultIndexer
from tests.unit.fakes import wait_until

#: (fact, two questions about it)
CORPUS: list[tuple[str, str, str]] = [
    (
        "Der Zahnarzttermin ist am Dienstag um neun.",
        "Wann ist mein Zahnarzttermin?",
        "Sag mir bitte, was mit dem Zahnarzt ist",
    ),
    (
        "Die Katze heisst Minka.",
        "Wie heisst denn meine Katze?",
        "Weisst du den Namen der Katzen?",
    ),
    (
        "Das Auto parkt in der Tiefgarage auf Platz zwoelf.",
        "Wo habe ich mein Auto geparkt?",
        "Auf welchem Platz steht das Auto?",
    ),
    (
        "Der Ersatzschluessel liegt bei Nachbarin Frau Sommer.",
        "Wo liegt der Ersatzschluessel?",
        "Wer hat meinen Ersatzschluessel?",
    ),
    (
        "Lieblingsessen ist Kartoffelsuppe mit Majoran.",
        "Was ist mein Lieblingsessen?",
        "Kannst du mir sagen, welche Suppe ich mag?",
    ),
    (
        "Die Muellabfuhr kommt donnerstags.",
        "Wann kommt die Muellabfuhr?",
        "An welchem Tag wird die Muellabfuhr abgeholt?",
    ),
    (
        "Der Reisepass liegt in der blauen Schublade.",
        "Wo ist mein Reisepass?",
        "Hast du eine Ahnung, wo die Reisepaesse liegen?",
    ),
    (
        "Die Schwester Lena hat im Maerz Geburtstag.",
        "Wann hat meine Schwester Geburtstag?",
        "Was weisst du ueber Lena?",
    ),
    (
        "Der Drucker braucht Patronen vom Typ 405.",
        "Welche Patronen braucht der Drucker?",
        "Was fuer eine Patrone muss ich fuer den Drucker kaufen?",
    ),
    (
        "Das Fitnessstudio oeffnet um sechs Uhr.",
        "Wann oeffnet das Fitnessstudio?",
        "Ab wann kann ich ins Fitnessstudio?",
    ),
    (
        "Die Heizungswartung macht die Firma Beispielwerk im Oktober.",
        "Wer macht die Heizungswartung?",
        "Wann ist die Wartung der Heizung?",
    ),
    (
        "Allergie gegen Haselnuesse.",
        "Habe ich eine Allergie?",
        "Darf ich eine Haselnuss essen?",
    ),
    (
        "Der Mietvertrag laeuft bis Ende Juni.",
        "Bis wann laeuft der Mietvertrag?",
        "Was steht im Mietvertrag?",
    ),
    (
        "Die Pflanzen werden freitags gegossen.",
        "Wann muss ich die Pflanzen giessen?",
        "Welche Pflanze braucht Wasser?",
    ),
    (
        "Der Zug nach Musterstadt faehrt um 7:42 Uhr ab.",
        "Wann faehrt der Zug nach Musterstadt?",
        "Wie komme ich mit dem Zug nach Musterstadt?",
    ),
    (
        "Die Fahrradkette wurde im April gewechselt.",
        "Wann wurde die Fahrradkette gewechselt?",
        "Ist am Fahrrad etwas gemacht worden?",
    ),
    (
        "Das Passwortbuch liegt im Tresor.",
        "Wo liegt das Passwortbuch?",
        "Was ist im Tresor?",
    ),
    (
        "Der Impfausweis ist im Ordner Gesundheit.",
        "Wo finde ich meinen Impfausweis?",
        "Was ist im Ordner Gesundheit?",
    ),
    (
        "Onkel Peter trinkt nur entkoffeinierten Kaffee.",
        "Welchen Kaffee trinkt Onkel Peter?",
        "Was trinkt Peter?",
    ),
    (
        "Die Winterreifen lagern im Keller.",
        "Wo sind die Winterreifen?",
        "Was lagert im Keller?",
    ),
    (
        "Der Kindergarten schliesst freitags um 14 Uhr.",
        "Wann schliesst der Kindergarten?",
        "Wie lange hat der Kindergarten freitags offen?",
    ),
    (
        "Die Steuererklaerung muss bis Ende Juli raus.",
        "Bis wann muss die Steuererklaerung raus?",
        "Wann ist die Steuererklaerung faellig?",
    ),
    (
        "Das WLAN fuer Gaeste heisst Besuchernetz.",
        "Wie heisst das WLAN fuer Gaeste?",
        "Welches Netz bekommen Besucher?",
    ),
    (
        "Der Hund bekommt morgens eine halbe Tablette.",
        "Wann bekommt der Hund seine Tablette?",
        "Braucht mein Hund Tabletten?",
    ),
    (
        "Die Bohrmaschine ist an Familie Winter verliehen.",
        "Wem habe ich die Bohrmaschine geliehen?",
        "Wo ist meine Bohrmaschine?",
    ),
]


class FakeProvider:
    """Embeds every text as the same direction; `fail` is an unreachable model server."""

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[list[str]] = []
        self.gate: asyncio.Event | None = None
        self.entered = asyncio.Event()

    async def embed(self, texts: list[str], *, model: str | None = None) -> list[list[float]]:
        self.calls.append(texts)
        self.entered.set()
        if self.gate is not None:
            await self.gate.wait()
        if self.fail:
            raise ConnectionError("model server unreachable")
        return [[1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0] for _ in texts]


class Gate:
    def allows_memory_write(self) -> bool:
        return True


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "nox.db")
    database.migrate()
    yield database
    database.close()


def add_item(db: Database, text: str, *, privacy_class: str = "normal") -> int:
    row = MemoryItemRepository(db).add(
        type="user",
        text=text,
        importance=0.5,
        source="test",
        vault_path=None,
        privacy_class=privacy_class,
    )
    return row.id


def add_chunk(db: Database, path: str, text: str) -> int:
    db.execute(
        "INSERT OR IGNORE INTO vault_index (path, mtime, hash, title, type, tags_json, indexed_at) "
        "VALUES (?, 0, 'h', 'N', '', '[]', '2026-01-01')",
        (path,),
    )
    cur = db.execute(
        "INSERT INTO vault_chunks (path, ord, text, hash) VALUES (?, 0, ?, 'h')", (path, text)
    )
    return int(cur.lastrowid or 0)


def vectors(db: Database) -> set[tuple[str, int]]:
    rows = db.fetch_all("SELECT kind, ref_id FROM vec_map")
    return {(str(r["kind"]), int(r["ref_id"])) for r in rows}


# -- G026: a question in a whole sentence ---------------------------------------------------------


async def test_recall_at_five_for_questions_in_whole_sentences(db: Database) -> None:
    service = EmbeddingService(db, None, dimensions=8)
    ids = {fact: add_item(db, fact) for fact, _first, _second in CORPUS}
    questions = [(q, ids[fact]) for fact, *asked in CORPUS for q in asked]
    assert len(questions) == 50

    found = 0
    for question, wanted in questions:
        hits = await service.search(question, k=5, kind="memory_item")
        found += any(hit.ref_id == wanted for hit in hits)

    assert found / len(questions) >= 0.7


@pytest.mark.parametrize("text", ["Hallo", "Danke dir!", "Wie ist das so?", "?!", '"'])
async def test_small_talk_alone_finds_nothing(db: Database, text: str) -> None:
    add_item(db, "Hallo sagt der Papagei, wenn das Telefon klingelt, so ist das.")
    service = EmbeddingService(db, None, dimensions=8)
    assert await service.search(text, k=5) == []


async def test_the_search_without_any_embedding_service_takes_sentences_too(db: Database) -> None:
    memory = MemoryService(MemoryItemRepository(db), Gate())
    add_item(db, "Die Katze heisst Minka.")
    rows = await memory.search("Wie heisst denn eigentlich meine Katze?")
    assert [r.text for r in rows] == ["Die Katze heisst Minka."]


# -- G027: entries without a vector ---------------------------------------------------------------


async def test_an_empty_vector_index_does_not_switch_the_keyword_search_off(db: Database) -> None:
    add_chunk(db, "n.md", "Die Winterreifen lagern im Keller.")
    service = EmbeddingService(db, FakeProvider(), dimensions=8)
    hits = await service.search("Wo sind die Winterreifen?", k=5)
    assert [(h.kind, h.via) for h in hits] == [("vault_chunk", "fts")]


async def test_a_note_without_a_vector_is_found_beside_embedded_ones(db: Database) -> None:
    service = EmbeddingService(db, FakeProvider(), dimensions=8)
    embedded = add_item(db, "Der Zug nach Musterstadt faehrt um 7:42 Uhr ab.")
    await service.embed_and_store("memory_item", embedded, "Zug")
    bare = add_chunk(db, "n.md", "Die Winterreifen lagern im Keller.")

    hits = await service.search("Winterreifen Zug", k=5)

    assert {(h.kind, h.ref_id, h.via) for h in hits} == {
        ("memory_item", embedded, "vector"),
        ("vault_chunk", bare, "fts"),
    }


async def test_retrieval_keeps_the_entry_without_a_vector_and_stays_honest(db: Database) -> None:
    service = EmbeddingService(db, FakeProvider(), dimensions=8)
    embedded = add_item(db, "Der Zug nach Musterstadt faehrt um 7:42 Uhr ab.")
    await service.embed_and_store("memory_item", embedded, "Zug")
    add_chunk(db, "n.md", "Die Winterreifen lagern im Keller.")

    result = await RetrievalService(db, service).retrieve("Winterreifen")

    assert any("Winterreifen" in item.text for item in result.items)
    assert result.limited is True
    assert "keyword search only" not in format_context(result)


# -- G028: vectors are made up later --------------------------------------------------------------


async def test_backfill_embeds_everything_that_has_no_vector(db: Database) -> None:
    item = add_item(db, "Die Katze heisst Minka.")
    chunk = add_chunk(db, "n.md", "Die Winterreifen lagern im Keller.")
    service = EmbeddingService(db, FakeProvider(), dimensions=8)

    assert await service.backfill() == 2
    assert vectors(db) == {("memory_item", item), ("vault_chunk", chunk)}
    assert await service.backfill() == 0
    assert service.has_unembedded() is False


async def test_backfill_leaves_out_zoned_notes_and_withheld_entries(db: Database) -> None:
    add_item(db, "Vertraulich und erfunden.", privacy_class="sensitive")
    add_chunk(db, "privat/n.md", "Erfundene Notiz in einer Zone.")
    provider = FakeProvider()
    service = EmbeddingService(db, provider, dimensions=8)

    assert await service.backfill(skip_path=lambda path: path.startswith("privat/")) == 0
    assert provider.calls == []


async def test_backfill_survives_an_unreachable_model_server(db: Database) -> None:
    add_item(db, "Die Katze heisst Minka.")
    service = EmbeddingService(db, FakeProvider(fail=True), dimensions=8)
    assert await service.backfill() == 0
    assert vectors(db) == set()
    assert service.has_unembedded() is True


async def test_an_entry_deleted_while_being_embedded_gets_no_vector(db: Database) -> None:
    item = add_item(db, "Die Katze heisst Minka.")
    provider = FakeProvider()
    provider.gate = asyncio.Event()
    service = EmbeddingService(db, provider, dimensions=8)

    run = asyncio.create_task(service.backfill())
    await asyncio.wait_for(provider.entered.wait(), 5)
    MemoryItemRepository(db).delete(item)
    provider.gate.set()

    assert await run == 0
    assert vectors(db) == set()


async def test_the_loop_catches_up_when_the_model_server_returns(db: Database) -> None:
    add_item(db, "Die Katze heisst Minka.")
    provider = FakeProvider(fail=True)
    service = EmbeddingService(db, provider, dimensions=8)
    task = asyncio.create_task(keep_embeddings(service, interval_s=0.01))
    try:
        await asyncio.wait_for(provider.entered.wait(), 5)
        assert vectors(db) == set()
        provider.fail = False
        await wait_until(lambda: bool(vectors(db)), what="the entry never got its vector")
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()


async def test_a_changed_note_loses_its_old_vector_while_the_server_is_away(
    db: Database, tmp_path: Path
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    note = vault / "n.md"
    note.write_text("Die Winterreifen lagern im Keller.", encoding="utf-8")
    provider = FakeProvider()
    service = EmbeddingService(db, provider, dimensions=8)
    indexer = VaultIndexer(db, vault, embeddings=service)
    await indexer.index_path(note)
    assert vectors(db)

    provider.fail = True
    note.write_text("Die Winterreifen sind jetzt in der Werkstatt.", encoding="utf-8")
    await indexer.index_path(note)

    assert vectors(db) == set()
    assert service.has_unembedded() is True


# -- a keyword hit is not a duplicate -------------------------------------------------------------


class KeywordHits:
    """A search that only has words to go by; its ranks are on an open scale."""

    async def search(self, query: str, **_: object) -> list[SearchHit]:
        return [SearchHit(kind="memory_item", ref_id=1, score=7.5, via="fts")]


async def test_a_fact_that_only_shares_words_is_not_dropped_as_known(db: Database) -> None:
    repo = MemoryItemRepository(db)
    memory = MemoryService(repo, Gate())

    async def complete(_request: object) -> object:
        raise AssertionError("no model is asked here")

    capture = FactCapture(
        memory=memory,
        profile=UserProfile(repo, user_name="Test", max_chars=500),
        complete=complete,  # type: ignore[arg-type]
        user_name="Test",
        embeddings=KeywordHits(),  # type: ignore[arg-type]
    )
    assert await capture._is_known("Die Katze heisst Minka.") is False  # noqa: SLF001
