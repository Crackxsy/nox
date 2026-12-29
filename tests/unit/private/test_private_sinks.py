"""Private mode, one test per place a conversation could be persisted.

Each test fails if its sink ignored the mode. All text is made up.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from nox.core.boot.persistence import DbTurnStore
from nox.core.config import NoxConfig
from nox.core.logging import configure_logging, get_logger, set_private_logging, shutdown_logging
from nox.core.orchestrator import Orchestrator, TurnContext
from nox.data.db import Database
from nox.data.repos import MemoryItemRepository, SessionRepository, TurnRepository
from nox.ipc.dispatch import RequestRegistry
from nox.memory.items import MemoryService, MemoryWriteRefusedError
from nox.private.install import install
from nox.private.session import PrivateSession
from nox.security.model import Decision, PermissionRequest, Risk
from nox.security.permissions import PRIVATE_SESSION_WRITE_TOOLS
from nox.security.service import SecurityContext
from nox.tools.executor import ToolExecutor, split_tool_action
from nox.tools.registry import ToolRegistry
from tests.unit.fakes import FakeBus, FakeRouter, FakeSpeaker, FakeState

SECRET = "Pflaumenmus-Rezept aus dem Beispielbuch"
PROFILES = Path(__file__).resolve().parents[3] / "config" / "profiles"


class World:
    def __init__(self, tmp_path: Path) -> None:
        self.db = Database(tmp_path / "nox.db")
        self.db.migrate()
        self.db.load_sqlite_vec()
        SessionRepository(self.db).create("companion", "balanced", session_id="s1")
        self.security = SecurityContext.build(
            NoxConfig(),
            conn=self.db.connection,
            connection_lock=self.db.lock,
            profiles_dir=PROFILES,
        )
        self.bus = FakeBus()
        self.state = FakeState()
        self.router = FakeRouter(self.bus, text="Notiert.")
        self.learned: list[str] = []
        privacy = self.security.privacy
        self.orchestrator = Orchestrator(
            bus=self.bus,
            state=self.state,
            router=self.router,
            speaker=FakeSpeaker(),
            turns=DbTurnStore(TurnRepository(self.db), None),
            memory_policy=privacy,
            system_prompt=lambda: "You are Nox.",
            session_id="s1",
            cloud_allowed=privacy.allows_cloud,
        )
        self.orchestrator.private_session = lambda: privacy.private_session
        self.orchestrator.on_turn_complete = lambda user, _answer: self.learned.append(user)
        self.session = PrivateSession(privacy, self.state, self.orchestrator)

    def table(self, name: str) -> str:
        with self.db.lock:
            rows = self.db.connection.execute(f"SELECT * FROM {name}").fetchall()  # noqa: S608
        return repr([tuple(row) for row in rows])

    async def on(self) -> str:
        return await self.session.set(True, by="dashboard", language="en")

    async def off(self) -> str:
        return await self.session.set(False, by="dashboard", language="en")

    def close(self) -> None:
        self.security.close()
        self.db.close()


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    built = World(tmp_path)
    yield built
    set_private_logging(False)
    built.close()


def _history(world: World) -> str:
    return " ".join(m.content for m in world.router.requests[-1].messages[:-1])


async def test_turns_are_not_stored_but_stay_in_memory_until_the_mode_ends(world: World) -> None:
    await world.on()
    await world.orchestrator.handle_text(SECRET, speak=False)
    await world.orchestrator.handle_text("Und weiter?", speak=False)

    assert SECRET not in world.table("turns")
    assert "Und weiter?" not in world.table("turns")
    assert SECRET in _history(world), "the running conversation keeps its context"

    await world.off()
    await world.orchestrator.handle_text("Was war eben?", speak=False)

    assert SECRET not in _history(world), "dropped with the mode"
    assert SECRET not in world.table("turns")
    assert "Was war eben?" in world.table("turns")


async def test_switching_off_during_a_turn_does_not_store_it(world: World) -> None:
    started = asyncio.Event()

    async def slow_context(_text: str) -> TurnContext:
        started.set()
        await asyncio.sleep(30)
        return TurnContext()

    world.orchestrator.context_provider = slow_context
    await world.on()
    running = asyncio.create_task(world.orchestrator.handle_text(SECRET, speak=False))
    await started.wait()
    await world.off()
    with pytest.raises(asyncio.CancelledError):
        await running

    assert SECRET not in world.table("turns")


async def test_nothing_is_handed_to_fact_capture(world: World) -> None:
    await world.on()
    await world.orchestrator.handle_text(SECRET, speak=False)

    assert world.learned == []


async def test_memory_writes_are_refused(world: World) -> None:
    service = MemoryService(MemoryItemRepository(world.db), world.security.privacy)
    await world.on()

    with pytest.raises(MemoryWriteRefusedError):
        await service.create(SECRET)
    assert SECRET not in world.table("memory_items")


@pytest.mark.parametrize("tool", sorted(PRIVATE_SESSION_WRITE_TOOLS))
async def test_every_tool_that_keeps_words_is_refused(world: World, tool: str) -> None:
    name, action = split_tool_action(tool)  # as the executor builds it
    request = PermissionRequest(
        agent="companion", tool=name, action=action, mode="companion", risk=Risk.LOW
    )
    await world.on()
    result = world.security.engine.preview(request)

    assert result.decision is Decision.DENY
    assert result.rule_id == "privacy.private_session.write"


async def test_a_spoken_consent_is_not_stored_in_private_mode(world: World) -> None:
    """The tool keeps who agreed and the wording, verbatim."""
    request = PermissionRequest(
        agent="companion", tool="consent", action="grant", mode="companion", risk=Risk.HIGH
    )
    await world.on()
    result = world.security.engine.preview(request)

    assert result.decision is Decision.DENY
    assert result.rule_id == "privacy.private_session.write"


async def test_the_audit_log_keeps_the_action_and_drops_the_words(world: World) -> None:
    await world.on()
    world.security.audit.append(
        actor="companion",
        tool="desktop.type_text",
        action="type",
        target=SECRET,
        decision="allow",
        result=f"error: {SECRET}",
        details={"title": SECRET, "rule_id": "default.low"},
    )
    assert world.security.audit.flush()
    world.security.audit.stop()

    table = world.table("audit_log")
    assert "desktop.type_text" in table and "default.low" in table
    assert "private_session.set" in table, "the switch itself is on record"
    assert SECRET not in table
    assert world.security.audit_store.verify_chain()


async def test_the_started_entry_of_a_tool_call_drops_its_target_too(world: World) -> None:
    """The executor writes "started" through `append_now`, before the tool runs, with the raw
    target (a search word, a URL, a path)."""
    executor = ToolExecutor(
        ToolRegistry(),
        world.security.engine,  # type: ignore[arg-type]
        world.security.audit,
        None,
        world.security.killswitch,
    )
    await world.on()
    await executor._record_start("companion", "web.search", "search", SECRET, None, "")
    world.security.audit.flush()
    world.security.audit.stop()

    table = world.table("audit_log")
    assert "web.search" in table and "started" in table
    assert SECRET not in table
    assert world.security.audit_store.verify_chain()


async def test_no_log_line_carries_conversation_text(world: World, tmp_path: Path) -> None:
    configure_logging(tmp_path / "logs", level="DEBUG", console=False)
    try:
        await world.on()
        get_logger("nox.test").warning("test.event_name", error=SECRET, count=3)
        logging.getLogger("third.party").warning("got %s", SECRET)
        try:
            raise ValueError(SECRET)
        except ValueError:
            get_logger("nox.test").exception("test.failed_call")
        await world.orchestrator.handle_text(SECRET, speak=False)
    finally:
        shutdown_logging()

    written = (tmp_path / "logs" / "nox.log").read_text(encoding="utf-8")
    assert "test.event_name" in written and '"count": 3' in written
    assert "Pflaumenmus" not in written


async def test_the_confirmation_says_local_only_and_without_a_kept_choice_the_mode_starts_off(
    world: World, tmp_path: Path
) -> None:
    assert world.session.active is False
    first = await world.on()

    assert "nothing goes to the cloud" in first
    assert world.state.state.privacy.private_session is True

    restarted = SecurityContext.build(
        NoxConfig(),
        conn=world.db.connection,
        connection_lock=world.db.lock,
        profiles_dir=PROFILES,
    )
    try:
        assert restarted.privacy.private_session is False
    finally:
        restarted.close()


async def test_only_a_local_ui_may_switch_it(world: World) -> None:
    registry = RequestRegistry()
    config = SimpleNamespace(identity=SimpleNamespace(ui_language="en"))
    runtime = install(
        SimpleNamespace(
            security=world.security,
            orchestrator=world.orchestrator,
            state=world.state,
            registry=registry,
            config=config,
        )
    )
    assert runtime.reset is not None
    await runtime.reset

    allowed = {
        role
        for role in ("shell", "dashboard", "device", "remote", "plugin", "worker", "pet",
                     "overlay", "node", "supervisor")
        if registry.is_allowed("privacy.private_session", role)
    }  # fmt: skip
    assert allowed == {"shell", "dashboard"}
