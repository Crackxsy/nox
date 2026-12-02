"""A real core booting on a damaged database: restored or restricted, and said either way."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from nox.app import PROFILES_DIR, NoxCore
from nox.core.config import NoxConfig
from nox.core.events import HealthStatus
from nox.core.state import SystemLevel
from nox.data.backup import create_backup
from nox.data.recovery import load_notice
from nox.ipc.dispatch import RequestContext
from nox.ipc.handlers.core import CoreHandlers, SecurityResume
from nox.ipc.protocol import Envelope, Kind, Source
from nox.security.secrets import InMemorySecretStore, PinManager
from tests.integration.test_walking_skeleton import _config

MEMORY = "remember the blue teapot"


@asynccontextmanager
async def running(cfg: NoxConfig) -> AsyncIterator[NoxCore]:
    core = NoxCore(cfg, voice=False, profiles_dir=PROFILES_DIR)
    await asyncio.wait_for(core.start(), timeout=60)
    assert core.security is not None
    # never touch the real Windows Credential Manager in tests
    core.security.secrets = InMemorySecretStore()
    core.security.pin = PinManager(
        core.security.secrets, audit=core.security.audit, prefer_argon2=False
    )
    try:
        yield core
    finally:
        await asyncio.wait_for(core.stop(), timeout=30)


def memories(core: NoxCore) -> list[str]:
    assert core.db is not None
    return [str(row["text"]) for row in core.db.fetch_all("SELECT text FROM memory_items")]


def recovery_actions(core: NoxCore) -> list[str]:
    assert core.security is not None
    core.security.audit.flush()
    return [
        entry.target
        for entry in core.security.audit_store.entries(limit=10_000)
        if entry.action == "database.recovery"
    ]


async def seed(cfg: NoxConfig, *, backup: bool) -> tuple[Path, Path]:
    async with running(cfg) as core:
        assert core.db is not None and core.backups is not None
        core.db.execute(
            "INSERT INTO memory_items (type, text, created_at) VALUES ('fact', ?, 'x')", (MEMORY,)
        )
        db_path, backups_dir = core.db.path, core.backups.backups_dir
        if backup:
            # While the core runs: the backup must not need it stopped.
            await asyncio.to_thread(create_backup, db_path, backups_dir, "manual")
    return db_path, backups_dir


async def test_a_damaged_database_comes_back_from_the_backup_and_says_so(tmp_path: Path) -> None:
    cfg = _config(tmp_path)  # one set of folders for every boot
    db_path, _ = await seed(cfg, backup=True)
    db_path.write_bytes(os.urandom(8192))
    for suffix in ("-wal", "-shm"):
        db_path.with_name(db_path.name + suffix).unlink(missing_ok=True)

    async with running(cfg) as core:
        assert memories(core) == [MEMORY]
        assert core.state is not None and core.security is not None
        assert not core.security.killswitch.is_engaged()
        assert recovery_actions(core) == ["restored"]
        assert core.health is not None
        await core.health.run_once()
        entry = core.health.current()["data.backup"]
        assert entry.status is HealthStatus.LIMITED
        assert "restored from a backup" in entry.reason
        proactive = core.extensions["proactive"]
        assert proactive is not None
        said = [r.text for r in proactive.service.store.list_recent(20)]
        assert any("Sicherung" in text or "backup" in text for text in said)
        notice = load_notice(db_path.parent)
        assert notice is not None and notice.announced and notice.audited

    # Once: the next start neither audits nor announces it again, and still shows it.
    async with running(cfg) as core:
        assert recovery_actions(core) == ["restored"]
        assert memories(core) == [MEMORY]


async def test_without_a_backup_the_core_starts_restricted_until_the_user_leaves_it(
    tmp_path: Path,
) -> None:
    cfg = _config(tmp_path)  # one set of folders for every boot
    db_path, _ = await seed(cfg, backup=False)
    damaged = os.urandom(8192)
    db_path.write_bytes(damaged)
    for suffix in ("-wal", "-shm"):
        db_path.with_name(db_path.name + suffix).unlink(missing_ok=True)

    for _boot in range(2):  # restarting does not make it go away
        async with running(cfg) as core:
            assert core.security is not None and core.state is not None
            assert core.security.killswitch.is_engaged()
            assert core.security.killswitch.security_path  # the PIN, when one is set
            assert core.state.get("system.level") == SystemLevel.SAFE_MODE.value
            assert memories(core) == []
    kept = [p for p in (db_path.parent / "damaged").rglob("nox.db")]
    assert [p.read_bytes() for p in kept] == [damaged]

    async with running(cfg) as core:
        envelope = Envelope(
            kind=Kind.REQUEST, name="security.resume", src=Source(role="dashboard", id="t")
        )
        context = RequestContext(client_id="c", role="dashboard", request=envelope)
        assert await CoreHandlers(core).resume(context, SecurityResume()) == {"ok": True}
        notice = load_notice(db_path.parent)
        assert notice is not None and not notice.pending

    async with running(cfg) as core:
        assert core.security is not None
        assert not core.security.killswitch.is_engaged()


async def test_the_scheduler_runs_with_the_core_and_ends_with_it(tmp_path: Path) -> None:
    async with running(_config(tmp_path)) as core:
        scheduler = core.backup_scheduler
        assert scheduler is not None and scheduler._task is not None
        task = scheduler._task
        assert not task.done()
    assert task.done()
