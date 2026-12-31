"""A memory entry that is not `normal` reaches no model: not the cloud, not the stream."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from nox.data.db import Database
from nox.data.repos import MemoryItemRepository
from nox.memory.capture import UserProfile
from nox.memory.embeddings import SearchHit
from nox.memory.items import MemoryService
from nox.memory.retrieval import RetrievalService


class FakeEmbeddings:
    def __init__(self, ids: list[int]) -> None:
        self.ids = ids

    async def search(self, query: str, *, k: int = 10, kind: str | None = None) -> list[SearchHit]:
        hits = [SearchHit(kind="memory_item", ref_id=i, score=0.9, via="vector") for i in self.ids]
        return hits[:k]


class Open:
    def allows_memory_write(self) -> bool:
        return True


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "nox.db")
    database.migrate()
    yield database
    database.close()


def _add(repo: MemoryItemRepository, text: str, privacy_class: str) -> int:
    return repo.add(type="user", text=text, importance=0.5, privacy_class=privacy_class).id


@pytest.mark.parametrize("privacy_class", ["sensitive", "private", "", "Normal"])
async def test_it_is_neither_retrieved_nor_found(db: Database, privacy_class: str) -> None:
    repo = MemoryItemRepository(db)
    hidden = _add(repo, "kennwort liegt im blauen ordner", privacy_class)
    shown = _add(repo, "der ordner ist blau", "normal")
    embeddings = FakeEmbeddings([hidden, shown])

    result = await RetrievalService(db, embeddings).retrieve("ordner")
    assert [item.ref_id for item in result.items] == [shown]

    service = MemoryService(repo=repo, privacy=Open(), embeddings=embeddings)  # type: ignore[arg-type]
    assert [row.id for row in await service.search("ordner", k=1)] == [shown]


async def test_the_keyword_fallback_leaves_it_out_too(db: Database) -> None:
    repo = MemoryItemRepository(db)
    _add(repo, "blauer ordner geheim", "sensitive")

    assert await MemoryService(repo=repo, privacy=Open()).search("ordner") == []


@pytest.mark.parametrize("privacy_class", ["sensitive", "private", "", "Normal"])
def test_it_is_not_part_of_the_profile_in_the_prompt(db: Database, privacy_class: str) -> None:
    repo = MemoryItemRepository(db)
    _add(repo, "Alex hat ein geheimes Kennwort.", privacy_class)
    profile = UserProfile(repo, user_name="Alex")
    assert profile.block() == ""

    _add(repo, "Alex spielt Schach.", "normal")

    assert "Schach" in profile.block()
    assert "Kennwort" not in profile.block()
    assert len(profile.items()) == 2  # still listed for the user on the dashboard
