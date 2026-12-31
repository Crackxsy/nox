"""Embedding service: `nomic-embed-text` via Ollama into sqlite-vec's `memory_vec`, with an honest
FTS5 fallback when Ollama is unreachable.

Callers never branch on availability: `search` tries the vector path first and transparently falls
back to FTS5, returning `limited=True` so the caller can be honest about degraded search rather
than silently pretending vectors were used.

Writes come in two shapes: `embed_and_store` for a single text, and `embed_and_store_many` for a
whole note's chunks - one `/api/embed` request per `MAX_EMBED_BATCH` texts instead of one per
chunk, with the sqlite-vec upserts for each batch done in one `asyncio.to_thread` pass (bulk work
off the loop, which the connection lock makes safe - see `nox.data.db`).

Scoring: vectors are stored unit-normalised, so sqlite-vec's L2 distance converts exactly to
cosine similarity (`_cosine`). A caller can therefore compare a hit against a fixed threshold and
mean something by it - on the benchmark corpus an on-topic chunk scores 0.75-0.82 and an unrelated
one 0.38-0.62, a spread the previous `1 / (1 + distance)` mapping squeezed into 0.47-0.62.
"""

from __future__ import annotations

import asyncio
import math
import re
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from nox.core.logging import get_logger
from nox.data.db import Database

log = get_logger(__name__)

Kind = Literal["memory_item", "vault_chunk"]

#: Texts per `/api/embed` request. Batching the first vault scan per note turned ~1 request per
#: chunk into one per note; the cap keeps a single request (and its timeout) bounded.
MAX_EMBED_BATCH = 32

#: Query embeddings kept in memory (LRU). An embedding is a pure function of (model, text), so a
#: repeated question can reuse one instead of paying another round trip to the model server
#: (measured: ~40 ms warm, ~1500 ms when the embedding model has to be loaded first). Only search
#: queries are cached - the write path embeds each text once anyway. At 768 float32 dimensions one
#: entry is ~3 KB, so the whole cache is well under a megabyte.
QUERY_CACHE_SIZE = 256

#: How far an embedding's length may be from 1.0 before `_pack` normalises it. `nomic-embed-text`
#: already returns unit vectors, so this is a no-op for the current model and the stored vectors of
#: existing installations stay valid; it is what makes the cosine score correct for a model that
#: does not.
_NORM_TOLERANCE = 1e-6

_HAS_VECTOR = "EXISTS (SELECT 1 FROM vec_map v WHERE v.kind = '{kind}' AND v.ref_id = {ref})"
#: Rows that wait for a vector. Entries that may not reach a model are never searched for, so
#: they are not embedded here either.
_UNEMBEDDED: dict[Kind, str] = {
    "memory_item": (
        "SELECT m.id AS id, m.text AS text, NULL AS path FROM memory_items m "  # noqa: S608
        "WHERE m.privacy_class = 'normal' AND trim(m.text) != '' "
        f"AND NOT {_HAS_VECTOR.format(kind='memory_item', ref='m.id')}"
    ),
    "vault_chunk": (
        "SELECT c.id AS id, c.text AS text, c.path AS path FROM vault_chunks c "  # noqa: S608
        "WHERE trim(c.text) != '' "
        f"AND NOT {_HAS_VECTOR.format(kind='vault_chunk', ref='c.id')}"
    ),
}
_TEXT_OF: dict[Kind, str] = {
    "memory_item": "SELECT text FROM memory_items WHERE id = ?",
    "vault_chunk": "SELECT text FROM vault_chunks WHERE id = ?",
}

_WORD = re.compile(r"\w+")
#: Words of a question that say nothing about what is asked for (German and English), greetings
#: included: a keyword search over them alone would hand unrelated entries to the model.
_STOPWORDS = frozenset(
    """
    aber alle alles als am an auch auf aus bei beim bin bis bist bitte da damit dann danke das dass
    dein deine deinem deinen deiner dem den denn der des dich die dir doch du ein eine einem einen
    einer eines eigentlich er es etwas euch für fuer gegen gib gibt habe haben hallo hat hatte hey
    hi hier ich ihm ihn ihr ihre ihren ihrem im in ins ist ja jetzt kann kannst kein keine können
    mal man mein meine meinem meinen meiner meines mich mir mit möchte muss nach nein nenn nenne
    nicht noch nochmal nox nur ob oder ohne sag sage sagen schon sehr sein seine seinen seinem
    seid sie sind so soll sollte sowie über ueber um und uns unser unsere unter viel viele vom von
    vor wann war waren warum was weil weiß weisst weißt weiss welche welchen welcher welches wem
    wen wenn wer werde werden wie wieso wieviel will wir wird wissen wo woher wohin wollte weshalb
    zeig zeige zu zum zur
    a about and are as at be been but by can could did do does for from had has have he hello her
    hers him his how i if in is it its may me might my no not of on or our please s she should show
    t tell thanks that the their them there these they this those to us was we were what when where
    which who why will with would yes you your know
    """.split()
)


class EmbedProvider(Protocol):
    async def embed(self, texts: list[str], *, model: str | None = None) -> list[list[float]]: ...


@dataclass(frozen=True, slots=True)
class SearchHit:
    kind: Kind
    ref_id: int
    #: For `via="vector"`: cosine similarity in [-1, 1], where 1 is identical text. For
    #: `via="fts"`: the negated BM25 rank, which is an open-ended scale with no comparable
    #: meaning - never compare the two against one threshold.
    score: float
    via: Literal["vector", "fts"]


class EmbeddingService:
    """Owns `vec_map`/`memory_vec` writes and the vector/FTS5 search fallback.

    `provider is None` (no Ollama configured) behaves exactly like a failed probe: every write is a
    silent no-op (FTS5 still indexes the row via 0001's triggers) and every search uses FTS5.
    """

    def __init__(
        self,
        db: Database,
        provider: EmbedProvider | None,
        *,
        dimensions: int = 768,
        model: str = "nomic-embed-text",
        query_cache_size: int = QUERY_CACHE_SIZE,
    ) -> None:
        self._db = db
        self._provider = provider
        self._dimensions = dimensions
        self._model = model
        self._vec_ready: bool | None = None  # None = not probed yet
        self._query_cache: OrderedDict[str, bytes] = OrderedDict()
        self._query_cache_size = max(0, query_cache_size)

    @property
    def model(self) -> str:
        return self._model

    def set_query_cache_size(self, size: int) -> None:
        """Resize the query-embedding cache; 0 turns it off (a benchmark's baseline run)."""
        self._query_cache_size = max(0, size)
        while len(self._query_cache) > self._query_cache_size:
            self._query_cache.popitem(last=False)

    def clear_query_cache(self) -> None:
        """Drop the cached query embeddings, e.g. after the embedding model changed."""
        self._query_cache.clear()

    async def available(self) -> bool:
        """Best-effort probe: sqlite-vec loads AND Ollama answers for one short text. Cached after
        the first call in each direction that succeeds; a prior failure is re-probed (Ollama may
        come back up while Nox keeps running)."""
        if self._provider is None:
            return False
        if not self._db.ensure_memory_vec(self._dimensions):
            return False
        try:
            vectors = await self._provider.embed(["ping"], model=self._model)
        except Exception as exc:  # noqa: BLE001 - unavailability is a health finding, not a crash
            log.info("memory.embed_probe_failed", error=f"{type(exc).__name__}: {exc}")
            return False
        return bool(vectors) and len(vectors[0]) == self._dimensions

    # ---- writes --------------------------------------------------------------------------------

    async def embed_and_store(self, kind: Kind, ref_id: int, text: str) -> bool:
        """Embed `text` and upsert it into `memory_vec` keyed via `vec_map`. Returns False (no
        exception) whenever vectors are unavailable - the FTS5 shadow table already has the row."""
        return await self.embed_and_store_many(kind, [(ref_id, text)]) == 1

    async def embed_and_store_many(
        self,
        kind: Kind,
        items: Sequence[tuple[int, str]],
        *,
        batch_size: int = MAX_EMBED_BATCH,
        still_current: bool = False,
    ) -> int:
        """Embed `(ref_id, text)` pairs in batches of at most `batch_size` - one request per batch,
        one threaded DB pass per batch - and return how many vectors were stored. Like
        `embed_and_store` it never raises for unavailability: a failing batch stops the run and
        what was already stored is reported honestly."""
        if self._provider is None:
            return 0
        pending = [(ref_id, text) for ref_id, text in items if text.strip()]
        if not pending:
            return 0
        if not self._db.ensure_memory_vec(self._dimensions):
            return 0
        size = max(1, batch_size)
        stored = 0
        for start in range(0, len(pending), size):
            batch = pending[start : start + size]
            try:
                vectors = await self._provider.embed([text for _, text in batch], model=self._model)
            except Exception as exc:  # noqa: BLE001 - any provider failure degrades to FTS only
                log.warning("memory.embed_failed", kind=kind, count=len(batch), error=str(exc))
                return stored
            if len(vectors) != len(batch):
                log.warning("memory.embed_bad_batch", kind=kind, want=len(batch), got=len(vectors))
                return stored
            rows: list[tuple[int, str, bytes]] = []
            for (ref_id, text), vector in zip(batch, vectors, strict=True):
                if len(vector) != self._dimensions:
                    log.warning("memory.embed_bad_shape", kind=kind, ref_id=ref_id)
                    continue
                rows.append((ref_id, text, _pack(vector)))
            if rows:
                stored += await asyncio.to_thread(
                    self._store_vectors, kind, rows, still_current=still_current
                )
        return stored

    def _store_vectors(
        self, kind: Kind, rows: list[tuple[int, str, bytes]], *, still_current: bool
    ) -> int:
        """One transaction for a whole batch. Runs in a worker thread (`nox.data.db`: bulk work
        goes through `asyncio.to_thread`, the connection lock makes it safe)."""
        stored = 0
        with self._db.transaction():
            for ref_id, text, blob in rows:
                if still_current:
                    row = self._db.fetch_one(_TEXT_OF[kind], (ref_id,))
                    if row is None or row["text"] != text:
                        continue
                stored += 1
                vec_rowid = self._vec_rowid(kind, ref_id, create=True)
                self._db.execute("DELETE FROM memory_vec WHERE rowid = ?", (vec_rowid,))
                self._db.execute(
                    "INSERT INTO memory_vec (rowid, embedding) VALUES (?, ?)", (vec_rowid, blob)
                )
        return stored

    # ---- catching up ---------------------------------------------------------------------------

    def has_unembedded(self) -> bool:
        """Whether an entry or a note part still waits for its vector."""
        return any(self._db.fetch_one(f"{sql} LIMIT 1") is not None for sql in _UNEMBEDDED.values())

    async def backfill(self, *, skip_path: Callable[[str], bool] | None = None) -> int:
        """Embed what was written while the model server was away; returns how many vectors were
        stored. `skip_path` keeps zoned notes out. A row changed or deleted while its text was at
        the model gets no vector."""
        stored = 0
        for kind, sql in _UNEMBEDDED.items():
            rows = [
                (int(row["id"]), str(row["text"]))
                for row in self._db.fetch_all(sql)
                if not (skip_path is not None and row["path"] and skip_path(str(row["path"])))
            ]
            stored += await self.embed_and_store_many(kind, rows, still_current=True)
        return stored

    def remove(self, kind: Kind, ref_id: int) -> None:
        vec_rowid = self._vec_rowid(kind, ref_id, create=False)
        if vec_rowid is None:
            return
        with self._db.transaction():
            if self._db.vec_loaded:
                self._db.execute("DELETE FROM memory_vec WHERE rowid = ?", (vec_rowid,))
            self._db.execute("DELETE FROM vec_map WHERE id = ?", (vec_rowid,))

    def _vec_rowid(self, kind: Kind, ref_id: int, *, create: bool) -> int | None:
        row = self._db.fetch_one(
            "SELECT id FROM vec_map WHERE kind = ? AND ref_id = ?", (kind, ref_id)
        )
        if row is not None:
            return int(row["id"])
        if not create:
            return None
        cur = self._db.execute("INSERT INTO vec_map (kind, ref_id) VALUES (?, ?)", (kind, ref_id))
        return int(cur.lastrowid or 0)

    # ---- search ----------------------------------------------------------------------------------

    async def search(self, query: str, *, k: int = 10, kind: Kind | None = None) -> list[SearchHit]:
        """Vector search when possible, else FTS5. Never raises for "no vectors" - only for a
        genuinely broken query (e.g. empty)."""
        query = query.strip()
        if not query:
            return []
        vector_hits = await self._search_vector(query, k=k, kind=kind)
        if not vector_hits:  # no model server, or nothing embedded yet
            return self._search_fts(query, k=k, kind=kind)
        # What has no vector yet can only be found by its words.
        return vector_hits + self._search_fts(query, k=k, kind=kind, unembedded_only=True)

    async def _search_vector(
        self, query: str, *, k: int, kind: Kind | None
    ) -> list[SearchHit] | None:
        if self._provider is None or not self._db.ensure_memory_vec(self._dimensions):
            return None
        blob = await self._query_vector(self._provider, query)
        if blob is None:
            return None
        return await asyncio.to_thread(self._vector_hits, blob, k=k, kind=kind)

    async def _query_vector(self, provider: EmbedProvider, query: str) -> bytes | None:
        """The packed embedding of a search query, from the LRU cache or the provider."""
        key = " ".join(query.split()).casefold()
        cached = self._query_cache.get(key)
        if cached is not None:
            self._query_cache.move_to_end(key)
            return cached
        try:
            vectors = await provider.embed([query], model=self._model)
        except Exception as exc:  # noqa: BLE001 - any provider failure degrades to FTS only
            log.warning("memory.search_embed_failed", error=str(exc))
            return None
        if not vectors or len(vectors[0]) != self._dimensions:
            return None
        blob = _pack(vectors[0])
        if self._query_cache_size:
            self._query_cache[key] = blob
            while len(self._query_cache) > self._query_cache_size:
                self._query_cache.popitem(last=False)
        return blob

    def _vector_hits(self, blob: bytes, *, k: int, kind: Kind | None) -> list[SearchHit]:
        """The sqlite half of a vector search, in two queries and one worker thread.

        sqlite-vec wants its k-nearest-neighbour query on its own, so the mapping rows are then
        fetched for the whole result set at once rather than one round trip per hit.
        """
        rows = self._db.fetch_all(
            "SELECT rowid, distance FROM memory_vec WHERE embedding MATCH ? "
            "ORDER BY distance LIMIT ?",
            (blob, k * 4 if kind else k),  # over-fetch when filtering by kind below
        )
        if not rows:
            return []
        rowids = [int(row["rowid"]) for row in rows]
        placeholders = ",".join("?" * len(rowids))
        mapped_rows = self._db.fetch_all(
            f"SELECT id, kind, ref_id FROM vec_map WHERE id IN ({placeholders})",  # noqa: S608
            tuple(rowids),
        )
        mapping = {int(row["id"]): (row["kind"], int(row["ref_id"])) for row in mapped_rows}
        hits: list[SearchHit] = []
        for row in rows:
            mapped = mapping.get(int(row["rowid"]))
            if mapped is None:
                continue
            hit_kind, ref_id = mapped
            if kind is not None and hit_kind != kind:
                continue
            hits.append(
                SearchHit(
                    kind=hit_kind,
                    ref_id=ref_id,
                    score=_cosine(float(row["distance"])),
                    via="vector",
                )
            )
            if len(hits) >= k:
                break
        return hits

    def _search_fts(
        self, query: str, *, k: int, kind: Kind | None, unembedded_only: bool = False
    ) -> list[SearchHit]:
        hits: list[SearchHit] = []
        match = fts_query(query)
        if not match:
            return hits
        items_only = vault_only = ""
        if unembedded_only:
            items_only = f"AND NOT {_HAS_VECTOR.format(kind='memory_item', ref='m.id')} "
            vault_only = f"AND NOT {_HAS_VECTOR.format(kind='vault_chunk', ref='c.id')} "
        if kind in (None, "memory_item"):
            for row in self._db.fetch_all(
                "SELECT m.id AS id, bm25(memory_items_fts) AS rank FROM memory_items m "  # noqa: S608
                "JOIN memory_items_fts f ON f.rowid = m.id WHERE memory_items_fts MATCH ? "
                f"{items_only}ORDER BY rank LIMIT ?",
                (match, k),
            ):
                hits.append(
                    SearchHit(
                        kind="memory_item",
                        ref_id=int(row["id"]),
                        score=-float(row["rank"]),
                        via="fts",
                    )
                )
        if kind in (None, "vault_chunk"):
            for row in self._db.fetch_all(
                "SELECT c.id AS id, bm25(vault_chunks_fts) AS rank FROM vault_chunks c "  # noqa: S608
                "JOIN vault_chunks_fts f ON f.rowid = c.id WHERE vault_chunks_fts MATCH ? "
                f"{vault_only}ORDER BY rank LIMIT ?",
                (match, k),
            ):
                hits.append(
                    SearchHit(
                        kind="vault_chunk",
                        ref_id=int(row["id"]),
                        score=-float(row["rank"]),
                        via="fts",
                    )
                )
        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:k]


def _pack(vector: list[float]) -> bytes:
    """Pack an embedding for `memory_vec`, unit-normalised first (module docstring: scoring)."""
    import struct  # noqa: PLC0415 - only the packing helpers need it

    length = math.sqrt(sum(x * x for x in vector))
    if length > 0.0 and abs(length - 1.0) > _NORM_TOLERANCE:
        vector = [x / length for x in vector]
    return struct.pack(f"{len(vector)}f", *vector)


def _cosine(distance: float) -> float:
    """Cosine similarity from the squared-free L2 distance between two unit vectors.

    For unit vectors ``|a - b|^2 = 2 - 2 cos(a, b)``, so the whole [-1, 1] range survives instead
    of being squeezed into the narrow band a ``1 / (1 + distance)`` mapping produces. That matters:
    the useful decisions here are threshold decisions, and a threshold needs a spread scale.
    """
    return max(-1.0, min(1.0, 1.0 - (distance * distance) / 2.0))


def search_terms(text: str) -> list[str]:
    """The telling words of `text`, longer ones without their ending so a plural or a compound
    still hits."""
    terms: dict[str, None] = {}
    for word in _WORD.findall(text.lower()):
        if word in _STOPWORDS:
            continue
        if len(word) >= 6 and word.endswith(("en", "er", "es")):
            word = word[:-2]
        elif len(word) >= 5 and word.endswith(("e", "n", "s")):
            word = word[:-1]
        terms[word] = None
    return list(terms)


def fts_query(text: str) -> str:
    """`text` as an FTS5 MATCH expression: any of its telling words may match (BM25 ranks what
    matches more of them higher), longer ones as a prefix. Empty when nothing telling is left;
    every word is quoted, so punctuation is harmless."""
    return " OR ".join(f'"{t}"*' if len(t) >= 4 else f'"{t}"' for t in search_terms(text))
