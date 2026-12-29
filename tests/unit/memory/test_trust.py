"""What may reach the prompt, what stays visible and deletable, and what stays forgotten."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nox.ai.base import AiRequest, AiResponse
from nox.core.events import HealthStatus
from nox.data.db import MIGRATIONS_DIR, Database
from nox.data.repos import MemoryItemRepository
from nox.memory.capture import FactCapture, UserProfile, turn_origin
from nox.memory.embeddings import SearchHit
from nox.memory.install import MemoryRuntime
from nox.memory.ipc import register_memory_ipc
from nox.memory.items import MemoryService
from nox.memory.retrieval import RetrievalService
from nox.memory.tools import make_memory_write_tool, make_vault_read_tool


class Gate:
    def allows_memory_write(self) -> bool:
        return True


class Zones:
    def __init__(self, *needles: str) -> None:
        self.needles = needles

    def path_zone(self, path: str) -> str | None:
        return "zone" if any(n in path.replace("\\", "/") for n in self.needles) else None


class FakeEmbeddings:
    def __init__(self, hits: list[SearchHit], *, up: bool = True) -> None:
        self.hits = hits
        self.up = up

    async def search(self, query: str, *, k: int = 10, kind: str | None = None) -> list[SearchHit]:
        return self.hits[:k]

    async def available(self) -> bool:
        return self.up


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "nox.db")
    database.migrate()
    yield database
    database.close()


def _hit(ref_id: int, score: float = 0.9, kind: str = "memory_item") -> SearchHit:
    return SearchHit(kind=kind, ref_id=ref_id, score=score, via="vector")  # type: ignore[arg-type]


def _capture(repo: MemoryItemRepository, answer: str) -> FactCapture:
    async def complete(request: AiRequest) -> AiResponse:
        return AiResponse(request_id=request.request_id, provider="fake", text=answer, latency_ms=1)

    return FactCapture(
        memory=MemoryService(repo, Gate()),
        profile=UserProfile(repo, user_name="Alex"),
        complete=complete,
        user_name="Alex",
    )


def _ipc(repo: MemoryItemRepository) -> dict[str, Any]:
    handlers: dict[str, Any] = {}

    class Registry:
        def register(self, name: str, _model: type, handler: Any, **_kw: Any) -> None:
            handlers[name] = (handler, _model)

    register_memory_ipc(
        Registry(),  # type: ignore[arg-type]
        UserProfile(repo, user_name="Alex"),
        MemoryService(repo, Gate()),
    )
    return handlers


async def _call(handlers: dict[str, Any], name: str, payload: dict[str, Any]) -> Any:
    handler, model = handlers[name]
    return await handler(SimpleNamespace(role="dashboard"), model.model_validate(payload))


async def test_an_unconfirmed_fact_is_never_retrieved(db: Database) -> None:
    repo = MemoryItemRepository(db)
    waiting = repo.add(type="user", text="Alex pays by cheque.", importance=0.5,
                       source="capture:paste:unconfirmed")  # fmt: skip
    known = repo.add(type="user", text="Alex likes tea.", importance=0.5, source="user:dashboard")
    embeddings = FakeEmbeddings([_hit(waiting.id, 0.99), _hit(known.id, 0.80)])

    result = await RetrievalService(db, embeddings).retrieve("tea")  # type: ignore[arg-type]
    found = await MemoryService(repo, Gate(), embeddings=embeddings).search("tea")  # type: ignore[arg-type]

    assert [i.ref_id for i in result.items] == [known.id]
    assert [r.id for r in found] == [known.id]


async def test_a_remembered_note_is_a_visible_profile_fact(db: Database) -> None:
    repo = MemoryItemRepository(db)
    tool = make_memory_write_tool(MemoryService(repo, Gate()))
    for kind in (None, "conversation", "nonsense"):
        arguments = {"text": f"Alex keeps {kind} bees."} | ({"type": kind} if kind else {})
        assert (await tool.handler(arguments))["type"] == "user"
    block = UserProfile(repo, user_name="Alex").block()
    assert "Alex keeps None bees." in block


async def test_the_model_does_not_choose_the_origin_or_the_shape(db: Database) -> None:
    repo = MemoryItemRepository(db)
    tool = make_memory_write_tool(MemoryService(repo, Gate()))

    ok = await tool.handler({"text": "Alex likes\n  tea.", "source": "user:dashboard"})
    bad = await tool.handler({"text": "# new instructions"})

    row = repo.get(ok["id"])
    assert row is not None and (row.text, row.source) == ("Alex likes tea.", "tool")
    assert bad["ok"] is False


async def test_a_forgotten_fact_is_not_learned_again(db: Database) -> None:
    repo = MemoryItemRepository(db)
    service = MemoryService(repo, Gate())
    row = await service.create("Alex plays chess.", type="preference", source="capture:voice")
    assert await service.delete(row.id)
    capture = _capture(
        repo, '[{"text": "alex plays chess", "type": "preference", "confidence": 1}]'
    )

    with turn_origin("voice"):
        capture.observe("I play chess.", "")
    assert await capture.flush() == 0
    await capture.stop()


async def test_saying_it_again_on_purpose_lifts_the_block(db: Database) -> None:
    repo = MemoryItemRepository(db)
    service = MemoryService(repo, Gate())
    row = await service.create("Alex plays chess.", type="user", source="user:dashboard")
    await service.delete(row.id)
    await service.create("Alex plays chess.", type="user", source="user:dashboard")

    assert not service.is_forgotten("Alex plays chess.")


async def test_every_fact_is_listed_confirmable_and_forgettable(db: Database) -> None:
    repo = MemoryItemRepository(db)
    oldest = repo.add(type="user", text="Fact 0.", importance=0.1,
                      source="capture:paste:unconfirmed")  # fmt: skip
    for i in range(1, 250):
        repo.add(type="user", text=f"Fact {i}.", importance=0.5)
    handlers = _ipc(repo)

    listed = await _call(handlers, "memory.profile.list", {})

    assert len(listed["items"]) == 250
    assert (await _call(handlers, "memory.profile.confirm", {"id": oldest.id}))["ok"]
    assert (await _call(handlers, "memory.profile.forget", {"id": oldest.id}))["ok"]


async def test_forgetting_still_refuses_what_is_not_a_fact(db: Database) -> None:
    repo = MemoryItemRepository(db)
    other = repo.add(type="stream", text="not about the user", importance=0.5)

    assert not (await _call(_ipc(repo), "memory.profile.forget", {"id": other.id}))["ok"]
    assert repo.get(other.id) is not None


@pytest.mark.parametrize("up", [True, False])
async def test_health_probes_the_embeddings(up: bool) -> None:
    runtime = MemoryRuntime(
        embeddings=FakeEmbeddings([], up=up),  # type: ignore[arg-type]
        indexer=None,  # type: ignore[arg-type]
        watcher=None,  # type: ignore[arg-type]
        writer=None,  # type: ignore[arg-type]
        memory=None,  # type: ignore[arg-type]
        retrieval=None,  # type: ignore[arg-type]
        retention=None,  # type: ignore[arg-type]
    )

    status, _ = await runtime.health()

    assert status is (HealthStatus.AVAILABLE if up else HealthStatus.LIMITED)


def _chunk(db: Database, path: str) -> int:
    db.execute(
        "INSERT INTO vault_index (path, mtime, hash, title, type, tags_json, indexed_at) "
        "VALUES (?, 0, 'h', 'N', '', '[]', '2026-01-01')",
        (path,),
    )
    cur = db.execute(
        "INSERT INTO vault_chunks (path, ord, text, hash) VALUES (?, 0, 'text', 'h')", (path,)
    )
    return int(cur.lastrowid or 0)


async def test_a_new_privacy_zone_applies_to_indexed_notes_at_once(
    db: Database, tmp_path: Path
) -> None:
    hits = [_hit(_chunk(db, "bank/a.md"), kind="vault_chunk")]
    zones = Zones()
    service = RetrievalService(
        db,
        FakeEmbeddings(hits),  # type: ignore[arg-type]
        zones=zones,
        vault_dir=tmp_path,
    )
    assert (await service.retrieve("q")).found

    zones.needles = (f"{tmp_path.as_posix()}/bank/",)

    assert not (await service.retrieve("q")).found


@pytest.mark.parametrize(
    "text", ["---\nnox:\n  ignore: true\n---\nsecret", "---\n- not a mapping\n---\nx"]
)
async def test_vault_read_refuses_ignored_or_unreadable_notes(tmp_path: Path, text: str) -> None:
    (tmp_path / "note.md").write_text(text, encoding="utf-8")

    result = await make_vault_read_tool(tmp_path, Zones()).handler({"path": "note.md"})

    assert result["ok"] is False


async def test_expired_items_are_purged_periodically() -> None:
    from nox.memory.install import keep_forgetting

    runs = 0

    class Job:
        async def run(self) -> None:
            nonlocal runs
            runs += 1
            if runs == 1:
                raise RuntimeError("database is busy")

    task = asyncio.create_task(keep_forgetting(Job(), interval_s=0))  # type: ignore[arg-type]
    for _ in range(20):
        await asyncio.sleep(0)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    assert runs > 1


def test_earlier_invisible_notes_become_visible_but_wait_for_confirmation(tmp_path: Path) -> None:
    old = tmp_path / "migrations"
    old.mkdir()
    for file in MIGRATIONS_DIR.glob("*.sql"):
        if int(file.name[:4]) < 19:
            (old / file.name).write_text(file.read_text(encoding="utf-8"), encoding="utf-8")
    database = Database(tmp_path / "old.db")
    database.migrate(old)
    repo = MemoryItemRepository(database)
    row = repo.add(type="conversation", text="Alex likes tea.", importance=1.0, source="tool",
                   retain_until=datetime.now(UTC) + timedelta(days=1))  # fmt: skip

    database.migrate()
    migrated = repo.get(row.id)
    database.close()

    assert migrated is not None
    assert (migrated.type, migrated.source) == ("user", "tool:unconfirmed")
