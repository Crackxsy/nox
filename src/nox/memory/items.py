"""MemoryService: the write-refusal boundary for `memory_items`.

Wraps `MemoryItemRepository` with importance scoring, embedding writes, and `memory.created`/
`memory.deleted` events. A write is refused - not silently downgraded - whenever
`PrivacyGate.allows_memory_write` is False (PRIVATE mode, an active privacy zone, or safe mode).
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets as _secrets
from dataclasses import dataclass, field
from typing import Protocol

from nox.core.events import E, Event, EventBus
from nox.core.logging import get_logger
from nox.data.repos import MemoryItemRepository, MemoryItemRow
from nox.memory.embeddings import EmbeddingService, fts_query
from nox.memory.importance import MemoryType, score_importance
from nox.security.model import SecretStore
from nox.security.secrets import InMemorySecretStore

log = get_logger(__name__)

#: Suffix of `source` for a fact the user has not confirmed yet.
UNCONFIRMED = ":unconfirmed"

#: Upper bound of one over-fetching search (sqlite-vec limits a nearest-neighbour query).
_MAX_FETCH = 1000

_WHITESPACE = re.compile(r"\s+")
_PUNCTUATION = re.compile(r"[^\w\s]")


def normalise_fact(text: str) -> str:
    """Lower-case, no punctuation, single spaces: two spellings of one fact compare equal."""
    return _WHITESPACE.sub(" ", _PUNCTUATION.sub(" ", text.lower())).strip()


def is_unconfirmed(source: str) -> bool:
    """A fact that waits for the user's confirmation before it reaches a model."""
    return source.endswith(UNCONFIRMED)


#: The key of the forgotten-fact digests. Kept in the secret store, so the database alone does not
#: allow guessing what was forgotten.
FORGOTTEN_KEY_SECRET = "nox/memory/forgotten_key"  # noqa: S105 - the secret's name, not a secret


def may_reach_a_model(privacy_class: str) -> bool:
    """Only `normal` entries go into a prompt or a tool result. Which model answers, and whether
    Nox is on air, is not known here, so anything else stays out of all of them."""
    return privacy_class == "normal"


class PrivacyGate(Protocol):
    def allows_memory_write(self) -> bool: ...


class MemoryWriteRefusedError(RuntimeError):
    """`PrivacyGate.allows_memory_write` was False when `MemoryService.create` was called."""


@dataclass
class MemoryService:
    repo: MemoryItemRepository
    privacy: PrivacyGate
    embeddings: EmbeddingService | None = None
    bus: EventBus | None = None
    secrets: SecretStore = field(default_factory=InMemorySecretStore)

    async def create(
        self,
        text: str,
        *,
        type: MemoryType | str = MemoryType.CONVERSATION,  # noqa: A002
        source: str = "",
        explicit: bool | None = None,
        privacy_class: str = "normal",
        vault_path: str | None = None,
        lifts_block: bool = False,
    ) -> MemoryItemRow:
        """`lifts_block`: the user asked for this fact on purpose, so an earlier deletion of it no
        longer counts. Without it a forgotten fact is stored only as unconfirmed."""
        if not self.privacy.allows_memory_write():
            raise MemoryWriteRefusedError(
                "memory write refused: privacy mode/zone/safe-mode forbids it"
            )
        if not is_unconfirmed(source):
            if lifts_block:
                self._lift_block(text)
            elif self.is_forgotten(text):
                raise MemoryWriteRefusedError("memory write refused: the user had this forgotten")
        type_value = type.value if isinstance(type, MemoryType) else str(type)
        importance = score_importance(text, explicit=explicit)
        row = self.repo.add(
            type=type_value,
            text=text,
            importance=importance,
            source=source,
            vault_path=vault_path,
            privacy_class=privacy_class,
        )
        if self.embeddings is not None:
            await self.embeddings.embed_and_store("memory_item", row.id, text)
        await self._publish(
            E.MEMORY_CREATED,
            {
                "id": row.id,
                "type": row.type,
                "importance": row.importance,
                "source": row.source,
                "vault_path": row.vault_path,
            },
        )
        return row

    async def delete(self, item_id: int, *, reason: str = "") -> bool:
        row = self.repo.get(item_id)
        if row is None:
            return False
        self._block(row.text)
        ok = self.repo.delete(item_id)
        if not ok:
            return False
        if self.embeddings is not None:
            self.embeddings.remove("memory_item", item_id)
        await self._publish(E.MEMORY_DELETED, {"id": item_id, "reason": reason})
        return True

    def is_forgotten(self, text: str) -> bool:
        """Whether the user deleted this fact and has not asked for it since. When the key cannot
        be read and anything was forgotten, the answer is yes."""
        try:
            digest = self._digest(text, create=False)
        except Exception as exc:  # noqa: BLE001 - whether it was forgotten cannot be told
            log.warning("memory.forgotten_key_unavailable", error=type(exc).__name__)
            return self.repo.has_forgotten()
        return digest is not None and self.repo.is_forgotten(digest)

    def confirm(self, row: MemoryItemRow) -> bool:
        """The user vouches for an unconfirmed fact."""
        self._lift_block(row.text)
        return self.repo.set_source(row.id, row.source.removesuffix(UNCONFIRMED))

    def _digest(self, text: str, *, create: bool) -> str | None:
        """None while there is no key (nothing was forgotten yet)."""
        key = self.secrets.get(FORGOTTEN_KEY_SECRET)
        if key is None:
            if not create:
                return None
            key = _secrets.token_hex(32)
            self.secrets.set(FORGOTTEN_KEY_SECRET, key)
        message = normalise_fact(text).encode("utf-8")
        return hmac.new(bytes.fromhex(key), message, hashlib.sha256).hexdigest()

    def _block(self, text: str) -> None:
        try:
            digest = self._digest(text, create=True)
        except Exception as exc:  # noqa: BLE001 - deleting matters more than remembering the block
            log.warning("memory.forget_block_failed", error=type(exc).__name__)
            return
        if digest is not None:
            self.repo.add_forgotten(digest)

    def _lift_block(self, text: str) -> None:
        try:
            digest = self._digest(text, create=False)
        except Exception as exc:  # noqa: BLE001 - the block then stays
            log.warning("memory.forgotten_key_unavailable", error=type(exc).__name__)
            return
        if digest is not None:
            self.repo.remove_forgotten(digest)

    async def search(self, query: str, *, k: int = 10) -> list[MemoryItemRow]:
        readable: list[MemoryItemRow] = []
        # Unconfirmed rows are left out before cutting to `k`, so ask for more when they crowd it.
        for limit in (k, min(k * 8, _MAX_FETCH), min(k * 64, _MAX_FETCH)):
            rows = await self._ranked(query, limit)
            readable = [
                r
                for r in rows
                if not is_unconfirmed(r.source) and may_reach_a_model(r.privacy_class)
            ]
            if len(readable) >= k:
                break
        return readable[:k]

    async def _ranked(self, query: str, limit: int) -> list[MemoryItemRow]:
        if self.embeddings is None:
            match = fts_query(query)
            return self.repo.search_fts(match, limit) if match else []
        hits = await self.embeddings.search(query, k=limit, kind="memory_item")
        rows = self.repo.list_by_ids([h.ref_id for h in hits])
        order = {h.ref_id: i for i, h in enumerate(hits)}
        rows.sort(key=lambda r: order.get(r.id, len(order)))
        return rows

    async def _publish(self, name: str, payload: dict[str, object]) -> None:
        if self.bus is None:
            return
        try:
            await self.bus.publish(Event(name=name, payload=payload, source="memory"))
        except Exception as exc:  # noqa: BLE001 - an event-bus failure must not break the write
            log.warning("memory.publish_failed", event_name=name, error=str(exc))
