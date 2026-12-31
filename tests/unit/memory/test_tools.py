"""nox.memory.tools: input validation, path-traversal protection on `vault.read`, refusal paths
returned as structured results rather than exceptions."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from nox.data.db import Database
from nox.data.repos import MemoryItemRepository
from nox.memory.capture import note_turn_text, turn_origin
from nox.memory.frontmatter import parse_note
from nox.memory.items import MemoryService
from nox.memory.tools import (
    make_memory_write_tool,
    make_vault_append_inbox_tool,
    make_vault_read_tool,
)
from nox.memory.vault_writer import VaultWriter


class Gate:
    def __init__(self, allowed: bool) -> None:
        self.allowed = allowed

    def allows_memory_write(self) -> bool:
        return self.allowed


class NoZones:
    def path_zone(self, path: str) -> str | None:
        return None


class AlwaysZoned:
    def path_zone(self, path: str) -> str | None:
        return "zone"


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "nox.db")
    database.migrate()
    yield database
    database.close()


async def test_vault_read_returns_file_contents(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "note.md").write_text("hello", encoding="utf-8")
    tool = make_vault_read_tool(vault, NoZones())
    result = await tool.handler({"path": "note.md"})
    assert result == {"ok": True, "path": "note.md", "text": "hello"}


async def test_vault_read_blocks_path_traversal(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    (tmp_path / "outside.md").write_text("secret", encoding="utf-8")
    tool = make_vault_read_tool(vault, NoZones())
    result = await tool.handler({"path": "../outside.md"})
    assert result["ok"] is False
    assert "escapes" in result["reason"]


async def test_vault_read_refuses_zoned_path(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "bank.md").write_text("x", encoding="utf-8")
    tool = make_vault_read_tool(vault, AlwaysZoned())
    result = await tool.handler({"path": "bank.md"})
    assert result == {"ok": False, "reason": "privacy zone"}


async def test_vault_read_not_found(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    tool = make_vault_read_tool(vault, NoZones())
    result = await tool.handler({"path": "missing.md"})
    assert result == {"ok": False, "reason": "not found"}


async def test_memory_write_tool_returns_structured_refusal(db: Database) -> None:
    repo = MemoryItemRepository(db)
    memory = MemoryService(repo, Gate(allowed=False))
    tool = make_memory_write_tool(memory)
    result = await tool.handler({"text": "a fact"})
    assert result["ok"] is False


async def test_memory_write_tool_succeeds(db: Database) -> None:
    repo = MemoryItemRepository(db)
    memory = MemoryService(repo, Gate(allowed=True))
    tool = make_memory_write_tool(memory)
    result = await tool.handler({"text": "merk dir das", "source": "test"})
    assert result["ok"] is True
    assert result["importance"] == 1.0


# ---- vault.read: file type and size --------------------------------------------------------------


@pytest.mark.parametrize("name", ["photo.png", "data.json", ".env", "noextension"])
async def test_vault_read_refuses_files_that_are_not_notes(tmp_path: Path, name: str) -> None:
    (tmp_path / name).write_bytes(b"content")
    result = await make_vault_read_tool(tmp_path, NoZones()).handler({"path": name})
    assert result == {"ok": False, "reason": "only Markdown notes (.md) can be read"}


async def test_vault_read_cuts_a_long_note_and_says_where_to_continue(tmp_path: Path) -> None:
    body = "".join(f"{i:07d}\n" for i in range(700_000))  # over 5 MB
    (tmp_path / "long.MD").write_bytes(body.encode("utf-8"))
    tool = make_vault_read_tool(tmp_path, NoZones())

    first = await tool.handler({"path": "long.MD"})
    assert first["ok"] is True
    assert first["truncated"] is True
    assert len(first["text"]) == first["next_offset"] <= 20_000
    second = await tool.handler({"path": "long.MD", "offset": first["next_offset"]})
    assert first["text"] + second["text"] == body[: second["next_offset"]]

    last = await tool.handler({"path": "long.MD", "offset": len(body) - 8})
    assert last == {"ok": True, "path": "long.MD", "text": body[-8:]}


async def test_vault_read_keeps_an_ignored_note_closed_at_every_offset(tmp_path: Path) -> None:
    text = "---\nnox:\n  ignore: true\n---\n" + "x" * 100_000
    (tmp_path / "quiet.md").write_text(text, encoding="utf-8")
    tool = make_vault_read_tool(tmp_path, NoZones())
    result = await tool.handler({"path": "quiet.md", "offset": 50_000})
    assert result == {"ok": False, "reason": "note is marked as ignored"}


async def test_vault_read_refuses_a_note_whose_header_cannot_be_judged(tmp_path: Path) -> None:
    text = "\n" * 100_000 + "---\nnox:\n  ignore: true\n---\nbody"
    (tmp_path / "padded.md").write_text(text, encoding="utf-8")
    result = await make_vault_read_tool(tmp_path, NoZones()).handler({"path": "padded.md"})
    assert result == {"ok": False, "reason": "note cannot be read"}


# ---- vault.append_inbox: provenance is set by Nox ------------------------------------------------


async def test_inbox_note_provenance_cannot_be_chosen_by_the_model(
    tmp_path: Path, db: Database
) -> None:
    writer = VaultWriter(db, tmp_path / "vault", zones=NoZones())
    tool = make_vault_append_inbox_tool(writer)

    result = await tool.handler(
        {"title": "t", "body": "b", "source": "user:dashboard", "confidence": 1.0}
    )

    note = parse_note(Path(result["path"]))
    assert note.frontmatter["nox"] == {
        "written": True,
        "source": "tool:unconfirmed",
        "confidence": 0.5,
    }
    assert "source" not in tool.input_model.model_fields
    assert "confidence" not in tool.input_model.model_fields


async def test_inbox_note_from_the_users_own_turn_is_confirmed(
    tmp_path: Path, db: Database
) -> None:
    writer = VaultWriter(db, tmp_path / "vault", zones=NoZones())
    with turn_origin("chat"):
        note_turn_text("note this down")
        result = await make_vault_append_inbox_tool(writer).handler({"title": "t", "body": "b"})
    assert parse_note(Path(result["path"])).frontmatter["nox"]["source"] == "tool"
