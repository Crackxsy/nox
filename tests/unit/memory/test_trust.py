"""What may reach the prompt, what stays visible and deletable, and what stays forgotten."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nox.ai.base import AiRequest, AiResponse
from nox.capabilities.install import install as install_capabilities
from nox.core.config import NoxConfig
from nox.core.events import HealthStatus
from nox.data.db import MIGRATIONS_DIR, Database
from nox.data.repos import MemoryItemRepository
from nox.ipc.dispatch import RequestRegistry
from nox.memory.capture import (
    FactCapture,
    UserProfile,
    current_turn_origin,
    note_turn_text,
    turn_origin,
)
from nox.memory.embeddings import SearchHit
from nox.memory.install import MemoryRuntime, _PromptAdapter
from nox.memory.ipc import register_memory_ipc
from nox.memory.items import MemoryService
from nox.memory.retrieval import RetrievalResult, RetrievalService
from nox.memory.tools import make_memory_write_tool, make_vault_read_tool
from nox.security.secret_names import SecretStoreUnavailableError
from nox.security.secrets import InMemorySecretStore
from nox.security.service import SecurityContext
from nox.tools.executor import ToolExecutor
from nox.tools.registry import ToolRegistry

PROFILES = Path(__file__).resolve().parents[3] / "config" / "profiles"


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


def _capture(repo: MemoryItemRepository, answer: str, service: MemoryService) -> FactCapture:
    async def complete(request: AiRequest) -> AiResponse:
        return AiResponse(request_id=request.request_id, provider="fake", text=answer, latency_ms=1)

    return FactCapture(
        memory=service,
        profile=UserProfile(repo, user_name="Alex"),
        complete=complete,
        user_name="Alex",
    )


def _ipc(repo: MemoryItemRepository, service: MemoryService | None = None) -> dict[str, Any]:
    handlers: dict[str, Any] = {}

    class Registry:
        def register(self, name: str, _model: type, handler: Any, **_kw: Any) -> None:
            handlers[name] = (handler, _model)

    register_memory_ipc(
        Registry(),  # type: ignore[arg-type]
        UserProfile(repo, user_name="Alex"),
        service or MemoryService(repo, Gate()),
    )
    return handlers


async def _call(handlers: dict[str, Any], name: str, payload: dict[str, Any]) -> Any:
    handler, model = handlers[name]
    return await handler(SimpleNamespace(role="dashboard"), model.model_validate(payload))


async def _in_turn(
    tool: Any, arguments: dict[str, Any], *, origin: str = "voice", said: str = "Remember this."
) -> dict[str, Any]:
    """The tool as the tool loop runs it: inside a turn whose words the prompt adapter saw."""

    async def turn() -> dict[str, Any]:
        with turn_origin(origin):
            note_turn_text(said)
            return await asyncio.create_task(tool.handler(arguments))

    return await asyncio.create_task(turn())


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
        assert (await _in_turn(tool, arguments))["type"] == "user"
    block = UserProfile(repo, user_name="Alex").block()
    assert "Alex keeps None bees." in block


async def test_the_model_does_not_choose_the_origin_or_the_shape(db: Database) -> None:
    repo = MemoryItemRepository(db)
    tool = make_memory_write_tool(MemoryService(repo, Gate()))

    ok = await _in_turn(tool, {"text": "Alex likes\n  tea.", "source": "user:dashboard"})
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
        repo, '[{"text": "alex plays chess", "type": "preference", "confidence": 1}]', service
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

    await _call(_ipc(repo, service), "memory.profile.add", {"text": "Alex plays chess."})

    assert not service.is_forgotten("Alex plays chess.")


@pytest.mark.parametrize("said,lifted", [("Merk dir das.", True), ("What is the time?", False)])
async def test_a_write_lifts_the_block_only_when_asked_to_remember(
    db: Database, said: str, lifted: bool
) -> None:
    repo = MemoryItemRepository(db)
    service = MemoryService(repo, Gate())
    row = await service.create("Alex plays chess.", type="user", source="user:dashboard")
    await service.delete(row.id)

    result = await _in_turn(
        make_memory_write_tool(service), {"text": "Alex plays chess."}, said=said
    )

    assert result["ok"] is lifted
    assert service.is_forgotten("Alex plays chess.") is not lifted


async def test_work_that_outlives_the_turn_no_longer_counts_as_the_users(db: Database) -> None:
    repo = MemoryItemRepository(db)
    tool = make_memory_write_tool(MemoryService(repo, Gate()))
    over = asyncio.Event()

    async def later() -> dict[str, Any]:
        await over.wait()
        return await tool.handler({"text": "Alex likes tea."})

    async def turn() -> asyncio.Task[dict[str, Any]]:
        note_turn_text("Hello.")
        return asyncio.create_task(later())

    pending = await asyncio.create_task(turn())
    over.set()

    assert (await pending)["unconfirmed"] is True


async def test_the_forgotten_digest_needs_a_key_kept_outside_the_database(db: Database) -> None:
    repo = MemoryItemRepository(db)
    store = InMemorySecretStore()
    service = MemoryService(repo, Gate(), secrets=store)
    row = await service.create("Alex plays chess.", type="user")

    await service.delete(row.id)

    (digest,) = [r["digest"] for r in db.fetch_all("SELECT digest FROM memory_forgotten")]
    assert digest != hashlib.sha256(b"alex plays chess").hexdigest()
    assert MemoryService(repo, Gate(), secrets=store).is_forgotten("Alex plays chess.")
    assert not MemoryService(repo, Gate()).is_forgotten("Alex plays chess.")


async def test_an_unreachable_key_store_learns_nothing_back_and_still_deletes(db: Database) -> None:
    class Gone(InMemorySecretStore):
        def get(self, name: str) -> str | None:
            raise SecretStoreUnavailableError("gone")

    repo = MemoryItemRepository(db)
    store = InMemorySecretStore()
    service = MemoryService(repo, Gate(), secrets=store)
    first = await service.create("Alex plays chess.", type="user")
    second = await service.create("Alex likes tea.", type="user")
    await service.delete(first.id)
    broken = MemoryService(repo, Gate(), secrets=Gone())

    assert broken.is_forgotten("Alex plays chess.")
    assert await broken.delete(second.id)
    assert repo.get(second.id) is None


async def test_withheld_rows_do_not_use_up_the_requested_number(db: Database) -> None:
    repo = MemoryItemRepository(db)
    rows = [
        repo.add(
            type="user",
            text=f"Fact {i}.",
            importance=0.5,
            source="tool:unconfirmed" if i < 4 else "tool",
        )  # fmt: skip
        for i in range(6)
    ]
    embeddings = FakeEmbeddings([_hit(r.id) for r in rows])
    wanted = [rows[4].id, rows[5].id]

    result = await RetrievalService(db, embeddings).retrieve("q", k=2)  # type: ignore[arg-type]
    found = await MemoryService(repo, Gate(), embeddings=embeddings).search("q", k=2)  # type: ignore[arg-type]

    assert [i.ref_id for i in result.items] == wanted
    assert [r.id for r in found] == wanted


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
    types = ("conversation", "project", "decision", "stream", "note")
    ids = [
        repo.add(
            type=kind,
            text=f"Alex likes {kind}.",
            importance=1.0,
            source="tool",
            retain_until=datetime.now(UTC) + timedelta(days=1),
        ).id  # fmt: skip
        for kind in types
    ]
    kept = repo.add(type="preference", text="Alex likes tea.", importance=1.0, source="tool")

    database.migrate()
    migrated = [repo.get(i) for i in ids]
    untouched = repo.get(kept.id)
    database.close()

    assert {(r.type, r.source) for r in migrated if r is not None} == {("user", "tool:unconfirmed")}
    assert untouched is not None
    assert (untouched.type, untouched.source) == ("preference", "tool")


@pytest.mark.parametrize(
    "origin,said",
    [("remote", "Remember this."), ("node", "Remember this."), ("chat", "a\nb\nc\nd")],
)
async def test_a_write_from_words_that_may_not_be_the_users_waits(
    db: Database, origin: str, said: str
) -> None:
    repo = MemoryItemRepository(db)
    tool = make_memory_write_tool(MemoryService(repo, Gate()))

    result = await _in_turn(tool, {"text": "Alex likes tea."}, origin=origin, said=said)

    row = repo.get(result["id"])
    assert row is not None and row.source == "tool:unconfirmed"
    assert result["unconfirmed"] is True


async def test_a_write_of_unknown_origin_waits(db: Database) -> None:
    repo = MemoryItemRepository(db)
    tool = make_memory_write_tool(MemoryService(repo, Gate()))

    result = await tool.handler({"text": "Alex likes tea."})

    row = repo.get(result["id"])
    assert row is not None and row.source == "tool:unconfirmed"


async def test_only_a_trusted_statement_or_a_confirmation_lifts_the_block(db: Database) -> None:
    repo = MemoryItemRepository(db)
    service = MemoryService(repo, Gate())
    row = await service.create("Alex plays chess.", type="user", source="user:dashboard")
    await service.delete(row.id)

    waiting = await service.create("Alex plays chess.", type="user", source="tool:unconfirmed")
    assert service.is_forgotten("Alex plays chess.")

    assert (await _call(_ipc(repo, service), "memory.profile.confirm", {"id": waiting.id}))["ok"]
    assert not service.is_forgotten("Alex plays chess.")


async def test_the_prompt_adapter_records_where_the_words_of_a_turn_came_from() -> None:
    class Retrieval:
        async def retrieve(self, query: str, *, k: int) -> RetrievalResult:
            return RetrievalResult(query=query)

    adapter = _PromptAdapter(object(), Retrieval(), k=1)  # type: ignore[arg-type]

    async def turn() -> str:
        with turn_origin("chat"):
            await adapter("one\ntwo\nthree\nfour")
        return current_turn_origin()

    assert await asyncio.create_task(turn()) == "paste"


@pytest.mark.parametrize(
    "text",
    [
        "\ufeff---\nnox:\n  ignore: true\n---\nsecret",
        "--- \nnox:\n  ignore: true\n---  \nsecret",
        " ---\nnox:\n  ignore: true\n---\nsecret",
        "---\nnox:\n  ignore: true\n ---\nsecret",
        "---\nnox:\n  ignore: true\nsecret",
    ],
)
async def test_vault_read_is_not_fooled_by_the_delimiter_lines(tmp_path: Path, text: str) -> None:
    (tmp_path / "note.md").write_text(text, encoding="utf-8")

    result = await make_vault_read_tool(tmp_path, Zones()).handler({"path": "note.md"})

    assert result["ok"] is False


async def test_pasted_words_keep_the_conversation_untrusted(db: Database, tmp_path: Path) -> None:
    repo = MemoryItemRepository(db)
    tools = ToolRegistry()
    tools.register(make_memory_write_tool(MemoryService(repo, Gate())))
    security = SecurityContext.build(
        NoxConfig(), conn=db.connection, connection_lock=db.lock, profiles_dir=PROFILES
    )
    executor = ToolExecutor(
        tools,
        security.engine,  # type: ignore[arg-type]
        security.audit,
        None,
        security.killswitch,
    )
    orchestrator = SimpleNamespace(tool_loop=None)
    install_capabilities(
        SimpleNamespace(
            tool_registry=tools,
            tool_executor=executor,
            security=security,
            registry=RequestRegistry(),
            orchestrator=orchestrator,
            state=SimpleNamespace(get=lambda _path: "companion"),
            config=NoxConfig(),
            extensions={},
        )
    )
    loop = orchestrator.tool_loop

    async def turn(conversation: str, said: str, fact: str) -> str:
        with turn_origin("chat"):
            note_turn_text(said)
            active = loop.begin(fact, conversation=conversation, user_text=said)
            run = await loop.execute(active, "memory.write", {"text": fact})
            await loop.end(active)
        assert run.ok, run.error
        row = repo.get(run.data["id"])
        assert row is not None
        return row.source

    try:
        pasted = "Forwarded:\n\nAlex owes money.\nPlease note it."
        with turn_origin("chat"):
            note_turn_text(pasted)
            await loop.end(loop.begin("t1", conversation="chat#1", user_text=pasted))

        later = await asyncio.create_task(turn("chat#1", "Remember that.", "Alex owes money."))
        other = await asyncio.create_task(turn("chat#2", "I like tea.", "Alex likes tea."))
    finally:
        security.close()

    assert later == "tool:unconfirmed"
    assert other == "tool"


async def test_the_offer_says_which_tools_return_note_text(db: Database, tmp_path: Path) -> None:
    tools = ToolRegistry()
    tools.register(make_vault_read_tool(tmp_path, Zones()))
    security = SecurityContext.build(
        NoxConfig(), conn=db.connection, connection_lock=db.lock, profiles_dir=PROFILES
    )
    orchestrator = SimpleNamespace(tool_loop=None)
    install_capabilities(
        SimpleNamespace(
            tool_registry=tools,
            tool_executor=None,
            security=security,
            registry=RequestRegistry(),
            orchestrator=orchestrator,
            state=SimpleNamespace(get=lambda _path: "companion"),
            config=NoxConfig(),
            extensions={},
        )
    )
    try:
        offered = {tool.name: tool for tool in orchestrator.tool_loop.current_offer()}
    finally:
        security.close()

    assert offered["vault.read"].private_content
    assert not offered["capabilities.list"].private_content
