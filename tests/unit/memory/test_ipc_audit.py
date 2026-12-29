"""Changes to what Nox knows about the user leave an audit line, without the fact itself."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nox.data.db import Database
from nox.data.repos import MemoryItemRepository
from nox.memory.capture import UserProfile
from nox.memory.ipc import ProfileAdd, ProfileConfirm, ProfileForget, register_memory_ipc
from nox.memory.items import MemoryService


class Gate:
    def allows_memory_write(self) -> bool:
        return True


class Audit:
    def __init__(self) -> None:
        self.lines: list[dict[str, Any]] = []

    def append(self, **line: Any) -> int:
        self.lines.append(line)
        return len(self.lines)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "nox.db")
    database.migrate()
    yield database
    database.close()


async def test_add_confirm_and_forget_are_audited_without_content(db: Database) -> None:
    repo = MemoryItemRepository(db)
    audit = Audit()
    handlers: dict[str, Any] = {}

    class Registry:
        def register(self, name: str, _model: object, handler: Any, **_: object) -> None:
            handlers[name] = handler

    register_memory_ipc(
        Registry(),  # type: ignore[arg-type]
        UserProfile(repo, user_name="Alex"),
        MemoryService(repo, Gate()),
        audit=audit,
    )
    ctx: Any = SimpleNamespace(role="dashboard")

    added = await handlers["memory.profile.add"](ctx, ProfileAdd(text="Likes green tea"))
    heard = repo.add(type="user", text="Plays chess", importance=0.5, source="tool:unconfirmed")
    await handlers["memory.profile.confirm"](ctx, ProfileConfirm(id=heard.id))
    await handlers["memory.profile.forget"](ctx, ProfileForget(id=added["id"]))
    await handlers["memory.profile.forget"](ctx, ProfileForget(id=9999))

    assert [(a["actor"], a["tool"], a["action"], a["target"]) for a in audit.lines] == [
        ("dashboard", "memory", "add", str(added["id"])),
        ("dashboard", "memory", "confirm", str(heard.id)),
        ("dashboard", "memory", "forget", str(added["id"])),
    ]
    assert "tea" not in repr(audit.lines)
    assert "chess" not in repr(audit.lines)
