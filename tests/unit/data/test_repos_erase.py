"""Deleted words leave the database file and its write-ahead log."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from nox.data.db import Database
from nox.data.repos import MemoryItemRepository, SessionRepository, TurnRepository

MARKER = "zzgeheimwortzz"


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "nox.db")
    database.migrate()
    yield database
    database.close()


def _on_disk(path: Path) -> bytes:
    files = (path, path.with_name(path.name + "-wal"))
    return b"".join(f.read_bytes() for f in files if f.exists())


def test_delete_all_turns_leaves_no_text_on_disk(db: Database) -> None:
    session = SessionRepository(db).create("companion", "normal")
    turns = TurnRepository(db)
    for _ in range(50):
        turns.add(session.id, "user", f"my {MARKER} stays " * 20)
    assert MARKER.encode() in _on_disk(db.path)

    assert turns.delete_all() == 50

    assert MARKER.encode() not in _on_disk(db.path)


def test_delete_memory_item_leaves_no_text_on_disk(db: Database) -> None:
    memory = MemoryItemRepository(db)
    memory.add(type="user", text="an unrelated fact", importance=0.5)
    row = memory.add(type="user", text=f"the word is {MARKER}", importance=0.5)

    assert memory.delete(row.id) is True

    assert MARKER.encode() not in _on_disk(db.path)
    assert [r.text for r in memory.search_fts("unrelated")] == ["an unrelated fact"]


def test_delete_memory_item_inside_a_transaction_still_works(db: Database) -> None:
    memory = MemoryItemRepository(db)
    row = memory.add(type="user", text="short lived", importance=0.5)
    with db.transaction():
        assert memory.delete(row.id) is True
    assert memory.get(row.id) is None
