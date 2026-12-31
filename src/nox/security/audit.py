"""The audit log: append-only, SHA-256 hash-chained, stored in SQLite.

`hash = sha256(canonical_json(entry_without_hash_and_prev_hash) + prev_hash)`, and the first entry
chains to `GENESIS_HASH`. Triggers make UPDATE and DELETE fail. A row that was changed or lost
afterwards shows up in `verify_chain()`, because every later row's hash depends on the one before
it. The chain uses no secret key: it does not protect against somebody who can write the database
file and recomputes the hashes.

Details are redacted before they are stored: any key that names a secret is replaced, at every
nesting level, and a nested structure is stored as redacted JSON rather than as `str(dict)`. A
target loses its URL parameters and anything that looks like a secret before it is hashed.

`purge_expired()` forgets entries past their retention period. What was removed leaves a segment
behind (first and last seq, the hash before and after), and every removal is written into the chain
as a row of its own. The chain verifies across a gap only for a segment such a row names.
`clear_history()` is the same removal on the user's request, whatever the periods.

Verification comes in two shapes. `verify_chain_detailed()` walks every row and is what a
user-triggered check runs. Boot uses `verify_since_checkpoint()`, which walks forward from the last
verified position and records a new checkpoint: the first boot on a database verifies everything,
every later boot verifies only what was written since, so a log with two years of retention does
not turn startup into a full-table scan. The row a checkpoint was taken at has to be there,
unchanged: retention never removes it, so its loss means the end of the log was cut off.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict

from nox.core.events import AuditEntry, E, EventBus
from nox.core.redact import mask_secrets
from nox.security._events import publish_nowait
from nox.security._logging import get_logger
from nox.security.constants import (
    KILL_KEPT_ACTION,
    KILL_KEPT_PANIC_ACTION,
    KILL_KEPT_SECURE_ACTION,
    KILL_RELEASED_ACTION,
)

log = get_logger(__name__)

GENESIS_HASH = "0" * 64
REDACTED = "<redacted>"
Clock = Callable[[], datetime]

#: How deep `redact` walks a nested detail value before it stores a marker instead. Audit details
#: are short by design; anything deeper is a caller passing a whole object by mistake.
_MAX_REDACT_DEPTH = 6

#: How many rows a chain walk reads per hold of the shared lock. Hashing happens outside the lock,
#: so a walk over a long history does not stop every other database access for its whole length.
VERIFY_CHUNK_ROWS = 500

#: Most rows one retention run removes; the next run takes the rest.
PURGE_BATCH_ROWS = 5000

#: The row that names the segments a purge run left behind.
PURGE_ACTION = "audit.purge_segment"

_URL = re.compile(r"(?i)\b[a-z][a-z0-9+.\-]{0,63}://[^\s\"'<>]+")
_QUERY = re.compile(r"([?#]).+")

#: Restored by the purge in the same transaction that had to take it away.
_NO_DELETE_TRIGGER = """CREATE TRIGGER IF NOT EXISTS audit_log_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END"""

_NO_SEGMENT_DELETE_TRIGGER = """CREATE TRIGGER IF NOT EXISTS audit_log_segment_no_delete
BEFORE DELETE ON audit_log_segment
BEGIN SELECT RAISE(ABORT, 'audit_log_segment is append-only'); END"""

_SCHEMA = """
CREATE TABLE IF NOT EXISTS audit_log (
    seq          INTEGER PRIMARY KEY,
    ts           TEXT    NOT NULL,
    actor        TEXT    NOT NULL,
    tool         TEXT    NOT NULL DEFAULT '',
    action       TEXT    NOT NULL,
    target       TEXT    NOT NULL DEFAULT '',
    decision     TEXT    NOT NULL,
    result       TEXT    NOT NULL,
    task_id      TEXT,
    details_json TEXT    NOT NULL DEFAULT '{}',
    prev_hash    TEXT    NOT NULL,
    hash         TEXT    NOT NULL
);
CREATE TRIGGER IF NOT EXISTS audit_log_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TABLE IF NOT EXISTS audit_log_segment (
    first_seq INTEGER PRIMARY KEY,
    last_seq  INTEGER NOT NULL,
    prev_hash TEXT    NOT NULL,
    last_hash TEXT    NOT NULL,
    purged_at TEXT    NOT NULL
);
CREATE TRIGGER IF NOT EXISTS audit_log_segment_no_update BEFORE UPDATE ON audit_log_segment
BEGIN SELECT RAISE(ABORT, 'audit_log_segment is append-only'); END;
CREATE TABLE IF NOT EXISTS audit_verify_checkpoint (
    id          INTEGER PRIMARY KEY CHECK (id = 1),
    seq         INTEGER NOT NULL,
    hash        TEXT    NOT NULL,
    verified_at TEXT    NOT NULL
);
"""

_COLUMNS = (
    "seq",
    "ts",
    "actor",
    "tool",
    "action",
    "target",
    "decision",
    "result",
    "task_id",
    "details_json",
    "prev_hash",
    "hash",
)


#: `(first_seq, last_seq, prev_hash, last_hash)` of a removed stretch.
Segment = tuple[int, int, str, str]


class HistoryRefusedError(RuntimeError):
    """The history was not deleted: the chain does not verify, so it stays as evidence."""


class _BrokenLinkError(Exception):
    """A row about to be removed does not connect to what is around it."""


class ChainVerification(BaseModel):
    model_config = ConfigDict(frozen=True)
    ok: bool
    first_bad_seq: int | None = None
    checked: int = 0


class SqliteAuditLog:
    """Implements `nox.security.model.AuditLog` on an injected connection (works standalone)."""

    _REDACT_KEYS: ClassVar[frozenset[str]] = frozenset(
        {
            "pin",
            "secret",
            "token",
            "password",
            "passphrase",
            "passwd",
            "pwd",
            "api_key",
            "apikey",
            "authorization",
            "auth",
            "cookie",
            "credential",
            "credentials",
            "private_key",
            "access_token",
            "refresh_token",
            "session_token",
            "client_secret",
            "stream_key",
            "value",
        }
    )
    _REDACT_SUFFIXES: ClassVar[tuple[str, ...]] = ("_token", "_secret", "_key", "_password", "_pin")

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        bus: EventBus | None = None,
        clock: Clock | None = None,
        lock: threading.RLock | None = None,
    ) -> None:
        self._conn = conn
        self._bus = bus
        self._clock = clock or (lambda: datetime.now(UTC))
        # The connection is shared with `nox.data.db.Database`, so its lock must be too. With a lock
        # of its own the audit writer committed in the middle of another thread's transaction - the
        # vault index's - and that transaction's own COMMIT then failed ("cannot commit - no
        # transaction is active"), leaving the memory index half written.
        self._lock = lock or threading.RLock()
        # Held for a whole walk and a whole purge, so no row goes while a walk is reading. Always
        # taken before `_lock`.
        self._walk_lock = threading.RLock()
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._conn.execute(_NO_DELETE_TRIGGER)
            self._conn.execute(_NO_SEGMENT_DELETE_TRIGGER)
            self._conn.commit()

    @contextmanager
    def quiesced(self, timeout_s: float) -> Iterator[bool]:
        """Hold the store's lock for the block, so no write and no chain walk is inside the shared
        connection meanwhile - closing it under one of them faults the process. Yields False,
        without the lock, when the one in progress did not finish within `timeout_s`."""
        acquired = self._lock.acquire(timeout=timeout_s)
        try:
            yield acquired
        finally:
            if acquired:
                self._lock.release()

    # ---- helpers ---------------------------------------------------------------------------------

    @staticmethod
    def canonical_json(data: Mapping[str, Any]) -> str:
        return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)

    @classmethod
    def compute_hash(cls, entry: Mapping[str, Any], prev_hash: str) -> str:
        payload = {k: v for k, v in entry.items() if k not in ("hash", "prev_hash")}
        return hashlib.sha256((cls.canonical_json(payload) + prev_hash).encode("utf-8")).hexdigest()

    @classmethod
    def _is_secret_key(cls, key: str) -> bool:
        k = key.strip().lower()
        return k in cls._REDACT_KEYS or k.endswith(cls._REDACT_SUFFIXES)

    @classmethod
    def redact(cls, details: Mapping[str, Any] | None) -> dict[str, str]:
        """Replace every secret-like value, at any nesting depth, and flatten to strings.

        A nested mapping used to be stored as `str(dict)`, which wrote `{'token': 'abc'}` into the
        log verbatim, because only the top-level keys were inspected. Nested structures are walked
        and re-serialised as JSON, so the redaction covers them and the stored value stays
        readable.
        """
        if not details:
            return {}
        return {str(key): cls._redact_value(str(key), value) for key, value in details.items()}

    @classmethod
    def _redact_value(cls, key: str, value: Any) -> str:
        if cls._is_secret_key(key):
            return REDACTED
        scrubbed = cls._scrub(value, 0)
        return scrubbed if isinstance(scrubbed, str) else cls.canonical_json_value(scrubbed)

    @classmethod
    def _scrub(cls, value: Any, depth: int) -> Any:
        if depth > _MAX_REDACT_DEPTH:
            return "[...]"
        if isinstance(value, Mapping):
            return {
                str(key): (
                    REDACTED if cls._is_secret_key(str(key)) else cls._scrub(item, depth + 1)
                )
                for key, item in value.items()
            }
        if isinstance(value, list | tuple | set | frozenset):
            return [cls._scrub(item, depth + 1) for item in value]
        return value if isinstance(value, str) else str(value)

    @staticmethod
    def canonical_json_value(value: Any) -> str:
        """A deterministic JSON rendering of one already-redacted detail value."""
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)

    @staticmethod
    def safe_target(target: str) -> str:
        """A target as it is stored: no user info, URL parameters or secrets. Which host and path
        an action went to stays readable."""

        def shorten(match: re.Match[str]) -> str:
            scheme, _, rest = match.group(0).partition("://")
            cut = _QUERY.sub(r"\1...", rest)
            authority = re.match(r"[^/?#]*", cut)
            end = authority.end() if authority else 0
            return f"{scheme}://{cut[:end].rpartition('@')[2]}{cut[end:]}"

        return mask_secrets(_URL.sub(shorten, target))

    def _last(self) -> tuple[int, str]:
        row = self._conn.execute(
            "SELECT seq, hash FROM audit_log ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        if row is None:
            return 0, GENESIS_HASH
        return int(row[0]), str(row[1])

    # ---- AuditLog protocol -----------------------------------------------------------------------

    def append(
        self,
        *,
        actor: str,
        tool: str,
        action: str,
        target: str,
        decision: str,
        result: str,
        task_id: str | None = None,
        details: dict[str, str] | None = None,
    ) -> int:
        safe_details = self.redact(details)
        target = self.safe_target(target)
        with self._lock:
            payload = self._insert(
                actor=actor,
                tool=tool,
                action=action,
                target=target,
                decision=decision,
                result=result,
                task_id=task_id,
                details_json=self.canonical_json(safe_details),
            )
            self._conn.commit()
        self._announce(payload)
        return payload.seq

    def _insert(
        self,
        *,
        actor: str,
        tool: str,
        action: str,
        target: str,
        decision: str,
        result: str,
        task_id: str | None,
        details_json: str,
    ) -> AuditEntry:
        """Chain one row onto the log. The caller holds the lock and commits."""
        last_seq, prev_hash = self._last()
        seq = last_seq + 1
        entry: dict[str, Any] = {
            "seq": seq,
            "ts": self._clock().isoformat(),
            "actor": actor,
            "tool": tool,
            "action": action,
            "target": target,
            "decision": decision,
            "result": result,
            "task_id": task_id,
            "details_json": details_json,
        }
        digest = self.compute_hash(entry, prev_hash)
        self._conn.execute(
            "INSERT INTO audit_log (seq, ts, actor, tool, action, target, decision, result,"
            " task_id, details_json, prev_hash, hash) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (*entry.values(), prev_hash, digest),
        )
        return AuditEntry(
            seq=seq,
            actor=actor,
            tool=tool,
            action=action,
            target=target,
            decision=decision,
            result=result,
            task_id=task_id,
            prev_hash=prev_hash,
            hash=digest,
        )

    def _announce(self, payload: AuditEntry) -> None:
        publish_nowait(self._bus, E.SECURITY_AUDIT, payload)
        log.debug(
            "security.audit_appended",
            seq=payload.seq,
            actor=payload.actor,
            action=payload.action,
            decision=payload.decision,
        )

    def verify_chain(self) -> bool:
        return self.verify_chain_detailed().ok

    def verify_chain_detailed(self) -> ChainVerification:
        """Walk every row in seq order; report the first row whose hash or prev_hash is wrong,
        or the row of the last checkpoint when it is gone."""
        with self._walk_lock:
            verification = self._walk(GENESIS_HASH, 1)[0]
            lost = self._lost_checkpoint() if verification.ok else None
        if lost is None:
            return verification
        return ChainVerification(ok=False, first_bad_seq=lost, checked=verification.checked)

    def verify_since_checkpoint(self) -> ChainVerification:
        """Verify everything written since the last successful check, then record a checkpoint.

        The first call on a database has no checkpoint and therefore verifies the whole chain.
        Later calls start from the recorded `(seq, hash)` pair, so a two-year retention window
        does not make every start scan the entire table. Rewriting history undetected would mean
        rewriting every later row *and* the checkpoint - the same deliberate, schema-level act the
        append-only triggers already force.
        """
        with self._walk_lock:
            lost = self._lost_checkpoint()
            if lost is not None:
                return ChainVerification(ok=False, first_bad_seq=lost)
            checkpoint = self._checkpoint()
            start_hash, start_seq = checkpoint if checkpoint is not None else (GENESIS_HASH, 1)
            verification, head = self._walk(start_hash, start_seq)
            if verification.ok and head is not None:
                self._write_checkpoint(*head)
        return verification

    def _lost_checkpoint(self) -> int | None:
        """The seq of the checkpoint row when it is missing or no longer what was verified."""
        checkpoint = self._checkpoint()
        if checkpoint is None:
            return None
        recorded, seq = checkpoint[0], checkpoint[1] - 1
        # _COLUMNS is a module constant, never caller input.
        query = "SELECT " + ", ".join(_COLUMNS) + " FROM audit_log WHERE seq = ?"  # noqa: S608
        with self._lock:
            row = self._conn.execute(query, (seq,)).fetchone()
        if row is not None:
            entry = dict(zip(_COLUMNS, row, strict=True))
            if entry["hash"] == recorded == self.compute_hash(entry, str(entry["prev_hash"])):
                return None
        return seq

    def _walk(
        self, prev_hash: str, expected_seq: int
    ) -> tuple[ChainVerification, tuple[int, str] | None]:
        """Verify chunk by chunk, taking the lock only to read. Returns the verdict and the
        `(seq, hash)` of the last row verified (None when no row was). Reading in pieces is sound
        because rows are append-only and `_walk_lock` keeps a purge out: what was verified stays,
        what is appended meanwhile chains onto it and is read by a later chunk or the next walk."""
        with self._walk_lock:
            return self._walk_rows(prev_hash, expected_seq)

    def _walk_rows(
        self, prev_hash: str, expected_seq: int
    ) -> tuple[ChainVerification, tuple[int, str] | None]:
        #: Segments stepped over that no later row has named yet.
        unnamed: set[Segment] = set()
        checked = 0
        head: tuple[int, str] | None = None
        # _COLUMNS is a module constant, never caller input.
        query = (
            "SELECT " + ", ".join(_COLUMNS) + " FROM audit_log"  # noqa: S608
            " WHERE seq >= ? ORDER BY seq ASC LIMIT ?"
        )
        while True:
            with self._lock:
                rows = self._conn.execute(query, (expected_seq, VERIFY_CHUNK_ROWS)).fetchall()
            for row in rows:
                entry = dict(zip(_COLUMNS, row, strict=True))
                seq = int(entry["seq"])
                if seq > expected_seq:
                    expected_seq, prev_hash = self._skip_purged(
                        expected_seq, prev_hash, seq, unnamed
                    )
                if (
                    seq != expected_seq
                    or entry["prev_hash"] != prev_hash
                    or self.compute_hash(entry, prev_hash) != entry["hash"]
                ):
                    return ChainVerification(ok=False, first_bad_seq=seq, checked=checked), head
                unnamed.difference_update(self._named_segments(entry))
                prev_hash = str(entry["hash"])
                head = (seq, prev_hash)
                expected_seq = seq + 1
                checked += 1
            if len(rows) < VERIFY_CHUNK_ROWS:
                bad = min(unnamed)[0] if unnamed else None
                return ChainVerification(ok=not unnamed, first_bad_seq=bad, checked=checked), head

    @staticmethod
    def _named_segments(entry: Mapping[str, Any]) -> list[Segment]:
        """The segments a purge row names; empty for any other row."""
        if (entry["actor"], entry["tool"], entry["action"]) != ("system", "audit", PURGE_ACTION):
            return []
        named = json.loads(json.loads(str(entry["details_json"]))["segments"])
        return [(int(a), int(b), str(c), str(d)) for a, b, c, d in named]

    def _skip_purged(
        self, expected_seq: int, prev_hash: str, until: int, skipped: set[Segment]
    ) -> tuple[int, str]:
        """Step over the segments retention removed between `expected_seq` and row `until`, as
        far as each one continues the chain exactly."""
        while expected_seq < until:
            with self._lock:
                row = self._conn.execute(
                    "SELECT last_seq, prev_hash, last_hash FROM audit_log_segment"
                    " WHERE first_seq = ?",
                    (expected_seq,),
                ).fetchone()
            if row is None or row[1] != prev_hash or not expected_seq <= int(row[0]) < until:
                break
            skipped.add((expected_seq, int(row[0]), str(row[1]), str(row[2])))
            expected_seq, prev_hash = int(row[0]) + 1, str(row[2])
        return expected_seq, prev_hash

    # ---- retention ------------------------------------------------------------------------------

    def purge_expired(self, *, security_days: int, normal_days: int) -> int:
        """Remove entries past their period and return how many went.

        Routine entries - a request that was let through, an allowed read - are kept
        `normal_days`; everything else (refusals, failures, changes) `security_days`. Nothing is
        removed from a chain that does not verify from its first row, and the newest entry and the
        newest kill switch state always stay.
        """
        now = self._clock()
        with self._walk_lock:
            try:
                return self._purge(
                    normal_before=now - timedelta(days=normal_days),
                    security_before=now - timedelta(days=security_days),
                )
            except _BrokenLinkError as exc:
                log.error("security.audit_purge_refused", seq=exc.args[0])
                return 0

    def clear_history(self, *, before: datetime | None = None, actor: str | None = None) -> int:
        """Delete the entries from before `before` (all of them without) on the user's request
        and return how many went.

        With `actor`, the deletion is written down first, so that row is the newest and stays.
        Otherwise the newest entry stays, as does the newest kill switch state either way. Raises
        `HistoryRefusedError`, removing nothing, when the chain does not verify.
        """
        cut = before or datetime.max.replace(tzinfo=UTC)
        removed = 0
        with self._walk_lock:
            if not (self.verify_since_checkpoint().ok and self.verify_chain_detailed().ok):
                raise HistoryRefusedError("the audit chain does not verify")
            if actor is not None:
                self.append(
                    actor=actor,
                    tool="data",
                    action="history.delete",
                    target="",
                    decision="allow",
                    result="ok",
                )
            with self._lock:
                ceiling = self._last()[0]  # what is written from here on stays
            try:
                while batch := self._purge(normal_before=cut, security_before=cut, below=ceiling):
                    removed += batch
            except _BrokenLinkError as exc:
                raise HistoryRefusedError(f"the chain breaks at entry {exc.args[0]}") from exc
            # Deleted text must not stay readable in the write-ahead log.
            with self._lock:
                if not self._conn.in_transaction:
                    self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        log.info("security.audit_history_cleared", removed=removed)
        return removed

    def _purge(
        self, *, normal_before: datetime, security_before: datetime, below: int | None = None
    ) -> int:
        if not self.verify_since_checkpoint().ok:
            return 0
        now = self._clock()
        with self._lock:
            checkpoint = self._checkpoint()
            if checkpoint is None or self._conn.in_transaction:
                return 0
            verified_seq = checkpoint[1] - 1
            if below is not None:
                verified_seq = min(verified_seq, below)
            stop = self._conn.execute(
                "SELECT MAX(seq) FROM audit_log WHERE tool = 'killswitch' AND action IN (?,?,?,?)",
                (
                    KILL_KEPT_ACTION,
                    KILL_KEPT_SECURE_ACTION,
                    KILL_KEPT_PANIC_ACTION,
                    KILL_RELEASED_ACTION,
                ),
            ).fetchone()[0]
            # _COLUMNS is a module constant, never caller input.
            rows = self._conn.execute(
                "SELECT " + ", ".join(_COLUMNS) + " FROM audit_log"  # noqa: S608
                " WHERE seq < ? AND seq != ? AND ((ts < ? AND decision = 'allow'"
                " AND result = 'ok' AND (tool = 'network' OR"
                ' details_json LIKE \'%"risk":"read"%\')) OR ts < ?)'
                " ORDER BY seq ASC LIMIT ?",
                (
                    verified_seq,
                    stop or 0,
                    normal_before.isoformat(),
                    security_before.isoformat(),
                    PURGE_BATCH_ROWS,
                ),
            ).fetchall()
            doomed = [
                entry
                for entry in (dict(zip(_COLUMNS, row, strict=True)) for row in rows)
                if self.compute_hash(entry, str(entry["prev_hash"])) == entry["hash"]
                and datetime.fromisoformat(str(entry["ts"]))
                < (normal_before if self._is_routine(entry) else security_before)
            ]
        # The whole chain, not only what is new since the checkpoint.
        if not doomed or not self.verify_chain_detailed().ok:
            return 0
        with self._lock:
            if self._conn.in_transaction:
                return 0
            written = self._remove(doomed, now.isoformat())
        self._announce(written)
        return len(doomed)

    @staticmethod
    def _is_routine(entry: Mapping[str, Any]) -> bool:
        if entry["decision"] != "allow" or entry["result"] != "ok":
            return False
        if entry["tool"] == "network":
            return True
        return bool(json.loads(str(entry["details_json"])).get("risk") == "read")

    def _remove(self, doomed: list[dict[str, Any]], purged_at: str) -> AuditEntry:
        """Delete `doomed` (ascending by seq), record their segments and write the row that names
        them, all or nothing. The caller holds the lock."""
        conn = self._conn
        secure = conn.execute("PRAGMA secure_delete").fetchone()[0]
        conn.execute("PRAGMA secure_delete = ON")  # removed rows are overwritten, not just freed
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("DROP TRIGGER IF EXISTS audit_log_no_delete")
            conn.execute("DROP TRIGGER IF EXISTS audit_log_segment_no_delete")
            changed: set[int] = set()
            #: Named by a row that now goes itself: the new row has to name them again.
            inherited: set[Segment] = set()
            for entry in doomed:
                seq = int(entry["seq"])
                before = conn.execute(
                    "SELECT first_seq, prev_hash, last_hash FROM audit_log_segment"
                    " WHERE last_seq = ?",
                    (seq - 1,),
                ).fetchone()
                after = conn.execute(
                    "SELECT last_seq, last_hash, prev_hash FROM audit_log_segment"
                    " WHERE first_seq = ?",
                    (seq + 1,),
                ).fetchone()
                self._check_links(entry, before[2] if before else None, after[2] if after else None)
                inherited.update(self._named_segments(entry))
                first, prev_hash = before[:2] if before else (seq, entry["prev_hash"])
                last, last_hash = after[:2] if after else (seq, entry["hash"])
                conn.execute(
                    "DELETE FROM audit_log_segment WHERE first_seq IN (?, ?)", (first, seq + 1)
                )
                conn.execute(
                    "INSERT INTO audit_log_segment VALUES (?,?,?,?,?)",
                    (first, last, prev_hash, last_hash, purged_at),
                )
                conn.execute("DELETE FROM audit_log WHERE seq = ?", (seq,))
                changed.add(int(first))
            present = [
                (int(r[0]), int(r[1]), str(r[2]), str(r[3]))
                for r in conn.execute(
                    "SELECT first_seq, last_seq, prev_hash, last_hash FROM audit_log_segment"
                    " ORDER BY first_seq"
                )
            ]
            named = [s for s in present if s[0] in changed or s in inherited]
            written = self._insert(
                actor="system",
                tool="audit",
                action=PURGE_ACTION,
                target=f"{len(doomed)} rows",
                decision="allow",
                result="ok",
                task_id=None,
                details_json=self.canonical_json({"segments": self.canonical_json_value(named)}),
            )
            conn.execute(_NO_DELETE_TRIGGER)
            conn.execute(_NO_SEGMENT_DELETE_TRIGGER)
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.execute(f"PRAGMA secure_delete = {int(secure)}")
        return written

    def _check_links(
        self, entry: Mapping[str, Any], segment_before: str | None, segment_after: str | None
    ) -> None:
        """Raise unless `entry` is still what is stored and connects on both sides, to the
        neighbouring row or segment. `segment_before` is the last hash of the segment that ends
        just before it, `segment_after` the previous hash of the one that starts just after."""
        seq = int(entry["seq"])
        query = "SELECT " + ", ".join(_COLUMNS) + " FROM audit_log WHERE seq = ?"  # noqa: S608
        stored = self._conn.execute(query, (seq,)).fetchone()
        before = segment_before
        if before is None:
            row = self._conn.execute(
                "SELECT hash FROM audit_log WHERE seq = ?", (seq - 1,)
            ).fetchone()
            before = row[0] if row else GENESIS_HASH if seq == 1 else None
        after = segment_after
        if after is None:
            row = self._conn.execute(
                "SELECT prev_hash FROM audit_log WHERE seq = ?", (seq + 1,)
            ).fetchone()
            after = row[0] if row else None
        if (
            stored is None
            or dict(zip(_COLUMNS, stored, strict=True)) != dict(entry)
            or self.compute_hash(entry, str(entry["prev_hash"])) != entry["hash"]
            or before != entry["prev_hash"]
            or after != entry["hash"]
        ):
            raise _BrokenLinkError(seq)

    def _checkpoint(self) -> tuple[str, int] | None:
        """`(hash, next_seq)` to resume verification from, or None when nothing is recorded."""
        with self._lock:
            row = self._conn.execute(
                "SELECT seq, hash FROM audit_verify_checkpoint WHERE id = 1"
            ).fetchone()
        if row is None:
            return None
        return str(row[1]), int(row[0]) + 1

    def _write_checkpoint(self, last_seq: int, last_hash: str) -> None:
        """Record the last row a walk actually verified - not the current end of the log, which
        may already hold rows no walk has seen."""
        with self._lock:
            self._conn.execute(
                "INSERT INTO audit_verify_checkpoint (id, seq, hash, verified_at)"
                " VALUES (1, ?, ?, ?)"
                " ON CONFLICT(id) DO UPDATE SET seq = excluded.seq, hash = excluded.hash,"
                " verified_at = excluded.verified_at",
                (last_seq, last_hash, self._clock().isoformat()),
            )
            self._conn.commit()

    # ---- read access (dashboard, tests) ---------------------------------------------------------

    def count(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()
        return int(row[0]) if row else 0

    def stop_left_in_force(self) -> str | None:
        """The action of the last stop the kill switch wrote down, if it was never released."""
        with self._lock:
            row = self._conn.execute(
                "SELECT action FROM audit_log WHERE tool = 'killswitch' AND action IN (?, ?, ?, ?)"
                " ORDER BY seq DESC LIMIT 1",
                (
                    KILL_KEPT_ACTION,
                    KILL_KEPT_SECURE_ACTION,
                    KILL_KEPT_PANIC_ACTION,
                    KILL_RELEASED_ACTION,
                ),
            ).fetchone()
        return None if row is None or row[0] == KILL_RELEASED_ACTION else str(row[0])

    def tail(self, limit: int) -> list[AuditEntry]:
        """The newest `limit` entries, oldest first. By position, not by `count()`: a purged log
        has fewer rows than its highest `seq`."""
        with self._lock:
            row = self._conn.execute(
                "SELECT seq FROM audit_log ORDER BY seq DESC LIMIT 1 OFFSET ?", (limit,)
            ).fetchone()
            return self.entries(since_seq=int(row[0]) if row else 0, limit=limit)

    def entries(self, *, since_seq: int = 0, limit: int = 100) -> list[AuditEntry]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT seq, actor, tool, action, target, decision, result, task_id, prev_hash,"
                " hash FROM audit_log WHERE seq > ? ORDER BY seq ASC LIMIT ?",
                (since_seq, limit),
            ).fetchall()
        return [
            AuditEntry(
                seq=r[0],
                actor=r[1],
                tool=r[2],
                action=r[3],
                target=r[4],
                decision=r[5],
                result=r[6],
                task_id=r[7],
                prev_hash=r[8],
                hash=r[9],
            )
            for r in rows
        ]

    def details(self, seq: int) -> dict[str, str]:
        with self._lock:
            row = self._conn.execute(
                "SELECT details_json FROM audit_log WHERE seq = ?", (seq,)
            ).fetchone()
        if row is None:
            raise KeyError(seq)
        loaded: dict[str, str] = json.loads(row[0])
        return loaded
