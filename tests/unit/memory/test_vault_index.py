"""`nox.memory.vault_index`: incremental indexing, privacy-zone exclusion, `nox: ignore`,
deletions, and the pruning pass that follows a full scan."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from nox.data.db import Database
from nox.memory.vault_index import VaultIndexer


class FakeZones:
    def __init__(self, zoned_substrings: tuple[str, ...] = ("secret",)) -> None:
        self._zoned = zoned_substrings

    def path_zone(self, path: str) -> str | None:
        normalized = path.replace("\\", "/")
        for needle in self._zoned:
            if needle in normalized:
                return "test-zone"
        return None


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "nox.db")
    database.migrate()
    yield database
    database.close()


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    v = tmp_path / "vault"
    v.mkdir()
    return v


async def test_full_scan_indexes_notes_and_chunks(db: Database, vault: Path) -> None:
    (vault / "a.md").write_text(
        "---\ntitle: A\n---\n\n# A\n\nSome content about kill switch.\n", encoding="utf-8"
    )
    idx = VaultIndexer(db, vault)
    stats = await idx.full_scan()
    assert stats.indexed == 1
    row = db.fetch_one("SELECT * FROM vault_index WHERE path = 'a.md'")
    assert row is not None
    assert row["title"] == "A"
    chunks = db.fetch_all("SELECT * FROM vault_chunks WHERE path = 'a.md'")
    assert len(chunks) == 1


async def test_rescan_unchanged_note_is_noop(db: Database, vault: Path) -> None:
    (vault / "a.md").write_text("---\ntitle: A\n---\n\nbody\n", encoding="utf-8")
    idx = VaultIndexer(db, vault)
    await idx.full_scan()
    stats2 = await idx.full_scan()
    assert stats2.indexed == 0
    assert stats2.unchanged == 1


async def test_nox_ignore_frontmatter_excluded(db: Database, vault: Path) -> None:
    (vault / "private.md").write_text(
        "---\nnox: { ignore: true }\n---\n\nsecret stuff\n", encoding="utf-8"
    )
    idx = VaultIndexer(db, vault)
    stats = await idx.full_scan()
    assert stats.zoned_skipped == 1
    assert db.fetch_one("SELECT * FROM vault_index WHERE path = 'private.md'") is None


async def test_privacy_zone_path_excluded(db: Database, vault: Path) -> None:
    (vault / "secret").mkdir()
    (vault / "secret" / "bank.md").write_text(
        "---\ntitle: Bank\n---\n\nbanking info\n", encoding="utf-8"
    )
    idx = VaultIndexer(db, vault, zones=FakeZones())
    stats = await idx.full_scan()
    assert stats.zoned_skipped == 1
    assert db.fetch_all("SELECT * FROM vault_index") == []
    assert db.fetch_all("SELECT * FROM vault_chunks") == []


async def test_note_becoming_zoned_is_scrubbed(db: Database, vault: Path) -> None:
    path = vault / "was_public.md"
    path.write_text("---\ntitle: X\n---\n\ncontent\n", encoding="utf-8")
    idx = VaultIndexer(db, vault)
    await idx.full_scan()
    assert db.fetch_one("SELECT * FROM vault_index WHERE path='was_public.md'") is not None

    zoning_idx = VaultIndexer(db, vault, zones=FakeZones(("was_public",)))
    outcome = await zoning_idx.index_path(path)
    assert outcome.action == "zoned"
    assert db.fetch_one("SELECT * FROM vault_index WHERE path='was_public.md'") is None


async def test_deleted_file_removed_from_index(db: Database, vault: Path) -> None:
    path = vault / "gone.md"
    path.write_text("---\ntitle: Gone\n---\n\nbody\n", encoding="utf-8")
    idx = VaultIndexer(db, vault)
    await idx.full_scan()
    assert db.fetch_one("SELECT * FROM vault_index WHERE path='gone.md'") is not None
    path.unlink()
    stats = await idx.full_scan()
    assert stats.removed == 1
    assert db.fetch_one("SELECT * FROM vault_index WHERE path='gone.md'") is None


async def test_vault_wins_conflict_reindex_overwrites_row(db: Database, vault: Path) -> None:
    """A vault-owned note and a stale index disagreeing resolves in the vault's favour on rescan
    (Data Model conflict rule, NFR-6): the index row's hash/title always reflect the file on
    disk."""
    path = vault / "note.md"
    path.write_text("---\ntitle: Old\n---\n\nold body\n", encoding="utf-8")
    idx = VaultIndexer(db, vault)
    await idx.full_scan()
    path.write_text("---\ntitle: New\n---\n\nnew body\n", encoding="utf-8")
    await idx.full_scan()
    row = db.fetch_one("SELECT * FROM vault_index WHERE path='note.md'")
    assert row is not None
    assert row["title"] == "New"


async def test_vault_unreachable_returns_empty_stats(db: Database, tmp_path: Path) -> None:
    idx = VaultIndexer(db, tmp_path / "does-not-exist")
    stats = await idx.full_scan()
    assert stats.scanned == 0


class CountingEmbeddings:
    """Records how the indexer calls the embedding service (one request per note, not per chunk)."""

    def __init__(self) -> None:
        self.batches: list[list[tuple[int, str]]] = []
        self.removed: list[int] = []

    async def embed_and_store_many(
        self, kind: str, items: list[tuple[int, str]], **_kwargs: object
    ) -> int:
        assert kind == "vault_chunk"
        self.batches.append(list(items))
        return len(items)

    def remove(self, _kind: str, ref_id: int) -> None:
        self.removed.append(ref_id)


async def test_chunks_of_one_note_are_embedded_in_a_single_batch(db: Database, vault: Path) -> None:
    """The first scan sent one request per chunk; `/api/embed` takes the whole note at once."""
    body = "\n\n".join(f"## Section {i}\n\n" + ("lorem ipsum " * 300) for i in range(6))
    (vault / "long.md").write_text(f"---\ntitle: Long\n---\n\n{body}\n", encoding="utf-8")
    embeddings = CountingEmbeddings()
    idx = VaultIndexer(db, vault, embeddings=embeddings)  # type: ignore[arg-type]
    await idx.full_scan()

    chunks = db.fetch_all("SELECT id FROM vault_chunks WHERE path = 'long.md'")
    assert len(chunks) > 1  # the note really is chunked
    assert len(embeddings.batches) == 1
    assert [cid for cid, _text in embeddings.batches[0]] == [int(r["id"]) for r in chunks]


async def test_rescan_only_embeds_the_chunks_that_changed(db: Database, vault: Path) -> None:
    note = vault / "a.md"
    note.write_text("---\ntitle: A\n---\n\nfirst body\n", encoding="utf-8")
    embeddings = CountingEmbeddings()
    idx = VaultIndexer(db, vault, embeddings=embeddings)  # type: ignore[arg-type]
    await idx.full_scan()
    assert len(embeddings.batches) == 1

    await idx.full_scan()  # unchanged: no request at all
    assert len(embeddings.batches) == 1

    note.write_text("---\ntitle: A\n---\n\nsecond body\n", encoding="utf-8")
    await idx.full_scan()
    assert len(embeddings.batches) == 2


async def test_a_note_written_during_the_scan_survives_the_pruning_pass(
    db: Database, vault: Path
) -> None:
    """The first thing a user does while the vault is still indexing must not be deleted again.

    `full_scan` ends by removing index rows for notes it did not see. Comparing that against the
    index as it looks *after* the scan deleted exactly the note that was written in between.
    """
    (vault / "existing.md").write_text("# Existing\n\nSomething.\n", encoding="utf-8")
    indexer = VaultIndexer(db, vault)

    original_index_path = indexer.index_path
    late_note = vault / "written-during-the-scan.md"

    async def index_and_write_a_new_note(path: Path):
        outcome = await original_index_path(path)
        if not late_note.exists():
            late_note.write_text("# Late\n\nWritten mid-scan.\n", encoding="utf-8")
            await original_index_path(late_note)
        return outcome

    indexer.index_path = index_and_write_a_new_note  # type: ignore[method-assign]
    stats = await indexer.full_scan()

    indexed = {str(row["path"]) for row in db.fetch_all("SELECT path FROM vault_index")}
    assert "written-during-the-scan.md" in indexed
    assert stats.removed == 0


@pytest.mark.parametrize(
    "broken",
    [
        b"---\ntitle: [open\n---\n\nbody\n",  # not YAML
        b"---\n- a list\n---\n\nbody\n",  # not a mapping
        b"---\ndate: 2026-13-45\n---\n\nbody\n",  # an impossible date
        "Gr\u00fc\u00dfe aus M\u00fcnster\n".encode("cp1252"),  # not UTF-8
    ],
)
async def test_one_broken_note_does_not_end_the_scan(
    db: Database, vault: Path, broken: bytes
) -> None:
    (vault / "a_broken.md").write_bytes(broken)
    (vault / "b.md").write_text("still here\n", encoding="utf-8")

    stats = await VaultIndexer(db, vault).full_scan()

    assert (stats.scanned, stats.indexed, stats.errors) == (2, 1, 1)
    assert [r["path"] for r in db.fetch_all("SELECT path FROM vault_index")] == ["b.md"]


async def test_a_note_that_can_no_longer_be_parsed_leaves_the_index(
    db: Database, vault: Path
) -> None:
    """Its frontmatter may say `nox: ignore` now: unreadable means not indexed."""
    path = vault / "a.md"
    path.write_text("public text\n", encoding="utf-8")
    idx = VaultIndexer(db, vault)
    await idx.full_scan()

    path.write_text("---\nnox: {ignore: true\n---\n\nsecret\n", encoding="utf-8")
    outcome = await idx.index_path(path)

    assert outcome.action == "error"
    assert db.fetch_all("SELECT * FROM vault_index") == []
    assert db.fetch_all("SELECT * FROM vault_chunks") == []


async def test_a_failure_while_indexing_one_note_is_counted(db: Database, vault: Path) -> None:
    (vault / "a.md").write_text("first\n", encoding="utf-8")
    (vault / "b.md").write_text("second\n", encoding="utf-8")

    async def hook(path: str, _chunks: int) -> None:
        if path == "a.md":
            raise RuntimeError("listener failed")

    stats = await VaultIndexer(db, vault, on_index_updated=hook).full_scan()

    assert (stats.scanned, stats.indexed, stats.errors) == (2, 1, 1)


@pytest.mark.parametrize(
    "note",
    [
        "\ufeff---\nnox: {ignore: true}\n---\nbody\n",
        "--- \nnox: {ignore: true}\n---\t\nbody\n",
        "\n  ---\nnox: {ignore: true}\n  ---\nbody\n",
        "---\r\nnox: {ignore: true}\r\n--- \r\nbody\r\n",
    ],
    ids=["bom", "trailing-space", "indented", "crlf"],
)
async def test_nox_ignore_holds_with_bom_or_spaces(db: Database, vault: Path, note: str) -> None:
    (vault / "a.md").write_bytes(note.encode("utf-8"))

    stats = await VaultIndexer(db, vault).full_scan()

    assert stats.zoned_skipped == 1
    assert db.fetch_all("SELECT * FROM vault_index") == []


@pytest.mark.parametrize(
    "note",
    ["---\nnox: {ignore: true}\nbody\n", "--- x\nnox: {ignore: true}\n---\nbody\n"],
    ids=["never-closed", "text-on-the-opening-line"],
)
async def test_an_unreadable_block_is_not_indexed(db: Database, vault: Path, note: str) -> None:
    (vault / "a.md").write_text(note, encoding="utf-8")

    stats = await VaultIndexer(db, vault).full_scan()

    assert (stats.indexed, stats.errors) == (0, 1)
    assert db.fetch_all("SELECT * FROM vault_index") == []


@pytest.mark.parametrize(
    "note",
    ["---\n---\nbody\n", "\ufeff# Title\n\nbody\n", "----\n\nbody\n"],
    ids=["empty-block", "bom-without-block", "long-rule"],
)
async def test_ordinary_notes_are_still_indexed(db: Database, vault: Path, note: str) -> None:
    (vault / "a.md").write_bytes(note.encode("utf-8"))

    stats = await VaultIndexer(db, vault).full_scan()

    assert (stats.indexed, stats.errors) == (1, 0)


def _inbox_note(source: str) -> str:
    return f"---\nnox:\n  written: true\n  source: {source}\n---\n\nThe spare key is blue.\n"


async def test_unconfirmed_note_has_no_chunks_until_it_is_confirmed(
    db: Database, vault: Path
) -> None:
    note = vault / "heard.md"
    note.write_text(_inbox_note("tool:unconfirmed"), encoding="utf-8")
    idx = VaultIndexer(db, vault)

    await idx.full_scan()
    await idx.index_path(note)

    assert db.fetch_all("SELECT * FROM vault_chunks") == []
    assert db.fetch_all("SELECT * FROM vault_chunks_fts WHERE vault_chunks_fts MATCH 'spare'") == []
    assert note.is_file()

    note.write_text(_inbox_note("tool"), encoding="utf-8")
    await idx.index_path(note)
    assert len(db.fetch_all("SELECT * FROM vault_chunks")) == 1


async def test_chunks_of_an_unconfirmed_note_indexed_earlier_are_removed(
    db: Database, vault: Path
) -> None:
    note = vault / "heard.md"
    note.write_text(_inbox_note("tool:unconfirmed"), encoding="utf-8")
    idx = VaultIndexer(db, vault)
    await idx.full_scan()
    # As an index built before the mark was honoured holds it: same file hash, chunks present.
    db.execute(
        "INSERT INTO vault_chunks (path, ord, text, hash) VALUES ('heard.md', 0, 'spare', 'h')"
    )

    await idx.full_scan()

    assert db.fetch_all("SELECT * FROM vault_chunks") == []
