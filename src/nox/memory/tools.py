"""Memory & vault tool catalogue: `memory.search` (read), `memory.write` (medium,
profile/privacy gated), `vault.read` (read, zones enforced), `vault.append_inbox` (medium)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

import yaml
from pydantic import BaseModel, Field

from nox.memory.capture import (
    PROFILE_TYPES,
    TRUSTED_ORIGINS,
    asked_to_remember,
    current_turn_origin,
    heard_only_trusted_words,
    sanitise_fact,
)
from nox.memory.frontmatter import FrontmatterError, is_ignored, parse_note
from nox.memory.importance import MemoryType
from nox.memory.items import (
    UNCONFIRMED,
    MemoryService,
    MemoryWriteRefusedError,
    is_unconfirmed,
)
from nox.memory.retrieval import RetrievalService
from nox.memory.vault_index import VaultIndexer
from nox.memory.vault_writer import VaultWriter, VaultWriteRefusedError
from nox.security.model import Risk
from nox.security.taint import current_conversation
from nox.tools.registry import ToolRegistry, ToolSpec


class ZoneMatcher(Protocol):
    def path_zone(self, path: str) -> str | None: ...


# ---- memory.search ----------------------------------------------------------------------------


class MemorySearchInput(BaseModel):
    query: str = Field(min_length=1)
    k: int = Field(default=8, ge=1, le=50)


def make_memory_search_tool(retrieval: RetrievalService) -> ToolSpec:
    async def handler(arguments: dict[str, Any]) -> dict[str, Any]:
        parsed = MemorySearchInput.model_validate(arguments)
        result = await retrieval.retrieve(parsed.query, k=parsed.k)
        return {
            "found": result.found,
            "limited": result.limited,
            "latency_ms": round(result.latency_ms, 1),
            "items": [
                {
                    "kind": item.kind,
                    "ref_id": item.ref_id,
                    "score": item.score,
                    "text": item.text,
                    "source": item.source,
                    "via": item.via,
                }
                for item in result.items
            ],
        }

    return ToolSpec(
        name="memory.search",
        description="Search Nox's memory items and indexed vault chunks for a query.",
        input_model=MemorySearchInput,
        risk=Risk.READ,
        side_effects=False,
        local=True,
        private_content=True,
        handler=handler,
        targets=lambda payload: str(payload.get("query") or ""),
    )


# ---- memory.write ------------------------------------------------------------------------------


def _tool_source() -> str:
    """Where a tool call's words come from, decided here and never by the model.

    Only words known to be the user's own count as confirmed. A call outside a turn (or from a
    provider's tool bridge) has no known origin, and earlier pasted or forwarded words are still in
    the conversation's history.
    """
    trusted = current_turn_origin() in TRUSTED_ORIGINS and heard_only_trusted_words(
        current_conversation()
    )
    return "tool" if trusted else "tool" + UNCONFIRMED


class MemoryWriteInput(BaseModel):
    text: str = Field(min_length=1)
    #: One of `PROFILE_TYPES`; anything else is stored as `user`, so it is listed and deletable.
    type: str = MemoryType.USER.value
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    explicit: bool | None = None


def make_memory_write_tool(
    memory: MemoryService, *, learning: Callable[[], bool] = lambda: True
) -> ToolSpec:
    """`learning` is the learning switch; off, only what the person asks to keep is written."""

    async def handler(arguments: dict[str, Any]) -> dict[str, Any]:
        parsed = MemoryWriteInput.model_validate(arguments)
        text = sanitise_fact(parsed.text)
        if not text:
            return {"ok": False, "reason": "not one short plain sentence"}
        if not learning() and not asked_to_remember():
            return {"ok": False, "reason": "learning is off: only when asked to remember"}
        kind = next((t for t in PROFILE_TYPES if t.value == parsed.type), MemoryType.USER)
        source = _tool_source()
        try:
            row = await memory.create(
                text,
                type=kind,
                source=source,
                explicit=parsed.explicit,
                lifts_block=asked_to_remember(),
            )
        except MemoryWriteRefusedError as exc:
            return {"ok": False, "reason": str(exc)}
        return {
            "ok": True,
            "id": row.id,
            "importance": row.importance,
            "type": row.type,
            "unconfirmed": is_unconfirmed(row.source),
        }

    return ToolSpec(
        name="memory.write",
        description="Write a new memory item (importance scored, privacy-gated).",
        input_model=MemoryWriteInput,
        risk=Risk.MEDIUM,
        side_effects=True,
        local=True,
        handler=handler,
        targets=lambda payload: str(payload.get("type") or ""),
    )


# ---- vault.read ---------------------------------------------------------------------------------


#: How much of a note one call hands out; a longer note is read in several calls.
_PAGE_CHARS = 20_000
#: How much of the start of a note is looked at for its frontmatter.
_HEAD_CHARS = 64_000


class VaultReadInput(BaseModel):
    path: str = Field(min_length=1)
    #: Where to continue a long note: `next_offset` of the earlier call.
    offset: int = Field(default=0, ge=0, le=50_000_000)


def make_vault_read_tool(vault_dir: Path, zones: ZoneMatcher) -> ToolSpec:
    vault_dir = Path(vault_dir)

    async def handler(arguments: dict[str, Any]) -> dict[str, Any]:
        parsed = VaultReadInput.model_validate(arguments)
        resolved = _resolve_within(vault_dir, parsed.path)
        if resolved is None:
            return {"ok": False, "reason": "path escapes the vault"}
        if zones.path_zone(str(resolved)) is not None or zones.path_zone(parsed.path) is not None:
            return {"ok": False, "reason": "privacy zone"}
        if resolved.suffix.lower() != ".md":
            return {"ok": False, "reason": "only Markdown notes (.md) can be read"}
        if not resolved.is_file():
            return {"ok": False, "reason": "not found"}
        try:
            head, text = _read_page(resolved, parsed.offset)
            note = parse_note(resolved, _tidy_frontmatter(head))
        except (OSError, UnicodeDecodeError, yaml.YAMLError, FrontmatterError):
            # Whether the note opts out cannot be told, so it is not handed out.
            return {"ok": False, "reason": "note cannot be read"}
        if is_ignored(note):
            return {"ok": False, "reason": "note is marked as ignored"}
        result: dict[str, Any] = {"ok": True, "path": parsed.path, "text": text[:_PAGE_CHARS]}
        if len(text) > _PAGE_CHARS:
            result |= {"truncated": True, "next_offset": parsed.offset + _PAGE_CHARS}
        return result

    return ToolSpec(
        name="vault.read",
        description=(
            "Read one Markdown vault note by path (privacy zones enforced). A long note comes in "
            "parts: pass `next_offset` as `offset` to continue."
        ),
        input_model=VaultReadInput,
        risk=Risk.READ,
        side_effects=False,
        local=True,
        private_content=True,
        handler=handler,
        targets=lambda payload: str(payload.get("path") or ""),
    )


# ---- vault.append_inbox -------------------------------------------------------------------------


class VaultAppendInboxInput(BaseModel):
    title: str = Field(min_length=1)
    body: str = Field(min_length=1)


def make_vault_append_inbox_tool(
    writer: VaultWriter, indexer: VaultIndexer | None = None
) -> ToolSpec:
    async def handler(arguments: dict[str, Any]) -> dict[str, Any]:
        parsed = VaultAppendInboxInput.model_validate(arguments)
        try:
            result = writer.write_inbox_note(parsed.title, parsed.body, source=_tool_source())
        except VaultWriteRefusedError as exc:
            return {"ok": False, "reason": str(exc)}
        if indexer is not None:
            await indexer.index_path(result.path)
        return {"ok": True, "path": str(result.path), "action": result.action}

    return ToolSpec(
        name="vault.append_inbox",
        description="Write a new note to the inbox. Nox-authored, in 00 - Inbox, with provenance.",
        input_model=VaultAppendInboxInput,
        risk=Risk.MEDIUM,
        side_effects=True,
        local=True,
        handler=handler,
        targets=lambda payload: str(payload.get("title") or ""),
    )


def _read_page(path: Path, offset: int) -> tuple[str, str]:
    """The start of the note, and the text from `offset` (one character more than a page, so the
    caller sees that there is more). The rest of a large file is never held in memory."""
    with path.open(encoding="utf-8-sig") as handle:
        head = handle.read(_HEAD_CHARS)
        if len(head) == _HEAD_CHARS and len(head.lstrip()) < len("---\n"):
            # The header starts beyond what is looked at, so what it says cannot be told.
            raise FrontmatterError("frontmatter starts too late")
        handle.seek(0)
        while offset > 0 and (skipped := handle.read(min(offset, _HEAD_CHARS))):
            offset -= len(skipped)
        return head, handle.read(_PAGE_CHARS + 1)


def _tidy_frontmatter(text: str) -> str:
    """`text` with bare frontmatter delimiter lines, so spaces around them cannot hide the block.

    A note that opens one and never closes it raises: what it says about itself cannot be read.
    """
    lines = text.split("\n")
    if lines[0].strip() != "---":
        return text
    for end in range(1, len(lines)):
        if lines[end].rstrip() == "---":
            return "\n".join(["---", *lines[1:end], "---", *lines[end + 1 :]])
    raise FrontmatterError("frontmatter is not closed")


def register_memory_tools(
    registry: ToolRegistry,
    *,
    retrieval: RetrievalService,
    memory: MemoryService,
    writer: VaultWriter,
    vault_dir: Path,
    zones: ZoneMatcher,
    indexer: VaultIndexer | None = None,
    learning: Callable[[], bool] = lambda: True,
) -> None:
    registry.register(make_memory_search_tool(retrieval))
    registry.register(make_memory_write_tool(memory, learning=learning))
    registry.register(make_vault_read_tool(vault_dir, zones))
    registry.register(make_vault_append_inbox_tool(writer, indexer))


def _resolve_within(root: Path, relative: str) -> Path | None:
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        return None
    return candidate
