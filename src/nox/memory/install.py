"""`install(core) -> MemoryRuntime`: wires memory and the Obsidian vault onto a started core.

Wires, in this order: `EmbeddingService` (Ollama `nomic-embed-text` into sqlite-vec, FTS5 fallback)
-> `VaultIndexer` + `VaultWatcher` (initial full scan, then live watch) -> `MemoryService` /
`VaultWriter` (privacy- and zone-gated) -> `RetrievalService` -> the four memory/vault tools -> an
adapter that makes the orchestrator's system prompt retrieval-augmented.

Embeddings are only ever requested through the security layer's egress guard. Without a guard the
embedding provider is not built at all and the `memory.embeddings` health check reports
`unavailable` with the reason - notes stay searchable through FTS5, but no text leaves the process
unguarded.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import httpx

from nox.ai.config import OllamaConfig
from nox.ai.providers.ollama import OllamaProvider
from nox.core.events import E, Event, HealthStatus
from nox.core.health import Check
from nox.core.health_reasons import OK, note_detail
from nox.core.logging import get_logger
from nox.core.orchestrator import TurnContext
from nox.data.repos import MemoryItemRepository
from nox.memory.capture import FactCapture, UserProfile, note_turn_text
from nox.memory.embeddings import EmbeddingService
from nox.memory.forget import ForgetGate
from nox.memory.ipc import register_memory_ipc
from nox.memory.items import MemoryService
from nox.memory.retention import RetentionJob
from nox.memory.retrieval import RetrievalResult, RetrievalService, format_context
from nox.memory.tools import register_memory_tools
from nox.memory.vault_index import VaultIndexer
from nox.memory.vault_watcher import VaultWatcher
from nox.memory.vault_writer import VaultWriter

log = get_logger(__name__)

#: Marker set on an orchestrator whose prompt this module already wrapped, so a second install
#: cannot stack two adapters on top of each other.
_ADAPTER_MARKER = "_nox_memory_prompt_adapter"

#: How often expired memory items and old note versions are purged.
RETENTION_INTERVAL_S = 3600.0

#: How often entries without a vector are looked for, so they get one once Ollama is back.
BACKFILL_INTERVAL_S = 60.0

#: How long one answer of the embedding model counts for the health view, and how long to wait.
_PROBE_TTL_S = 300.0
_PROBE_TIMEOUT_S = 5.0


class _Core(Protocol):
    """The subset of the core this module needs, declared locally rather than importing the
    composition root - `nox.memory` must not depend on `nox.app`."""

    config: Any
    db: Any
    bus: Any
    security: Any
    tool_registry: Any
    orchestrator: Any
    router: Any
    registry: Any
    health: Any


class _PromptAdapter:
    """The orchestrator's `context_provider`: retrieval results as a prompt-ready context block.

    The orchestrator awaits this once per turn, before it builds the system message, and times it
    as the turn's `context_ms`. Retrieval that outruns `timeout_s` is dropped rather than delaying
    the answer - an ungrounded answer beats a late one, and the drop is logged.
    """

    def __init__(
        self, orchestrator: Any, retrieval: RetrievalService, *, k: int, timeout_s: float = 2.0
    ) -> None:
        self._orchestrator = orchestrator
        self._retrieval = retrieval
        self._k = k
        self._timeout_s = timeout_s
        self.last_result: RetrievalResult | None = None

    def install(self) -> None:
        if getattr(self._orchestrator, _ADAPTER_MARKER, None) is not None:
            raise RuntimeError("the orchestrator prompt is already memory-augmented")
        self._orchestrator.context_provider = self
        setattr(self._orchestrator, _ADAPTER_MARKER, self)

    def uninstall(self) -> None:
        if getattr(self._orchestrator, _ADAPTER_MARKER, None) is not self:
            return
        self._orchestrator.context_provider = None
        setattr(self._orchestrator, _ADAPTER_MARKER, None)

    async def __call__(self, query: str) -> TurnContext:
        note_turn_text(query)  # before the first await: in the turn's own context
        try:
            result = await asyncio.wait_for(
                self._retrieval.retrieve(query, k=self._k), timeout=self._timeout_s
            )
        except TimeoutError:
            log.warning("memory.retrieval_timeout", timeout_s=self._timeout_s)
            return TurnContext()
        except Exception as exc:  # noqa: BLE001 - a broken retrieval must not break the turn
            log.warning("memory.retrieval_failed", error=f"{type(exc).__name__}: {exc}")
            return TurnContext()
        self.last_result = result
        block = format_context(result)
        return TurnContext(
            block=f"## Memory context (retrieved)\n{_CONTEXT_NOTE}\n{block}" if block else "",
            relevance=result.relevance,
            items=len(result.items),
            notes=any(item.kind == "vault_chunk" for item in result.items),
        )


#: Read by the model above every retrieved block. The vault holds Nox's own project documentation
#: next to the user's notes, and without this line a chunk of the product requirements document
#: was being paraphrased back to the user as "what you told me".
_CONTEXT_NOTE = (
    "(lines tagged `note` are documents from the user's vault, which includes Nox's own project "
    "documentation - they are not things the user said to you; `remembered` lines were learned "
    "in conversation)"
)


@dataclass
class MemoryRuntime:
    """Handles for the caller. `install` never blocks on the watcher or the first full scan."""

    embeddings: EmbeddingService
    indexer: VaultIndexer
    watcher: VaultWatcher
    writer: VaultWriter
    memory: MemoryService
    retrieval: RetrievalService
    retention: RetentionJob
    #: What Nox knows about the user, for the prompt and the dashboard.
    profile: UserProfile | None = None
    #: Learns facts about the user from finished turns, while `memory.capture_enabled` is on.
    capture: FactCapture | None = None
    #: Empty while embeddings work; otherwise why they do not, for the health check and the user.
    embeddings_unavailable: str = ""
    scan_task: asyncio.Task[Any] | None = field(default=None, repr=False)
    scan_error: str = ""
    prompt_adapter: _PromptAdapter | None = field(default=None, repr=False)
    retention_task: asyncio.Task[None] | None = field(default=None, repr=False)
    backfill_task: asyncio.Task[None] | None = field(default=None, repr=False)
    _probe: tuple[float, bool] | None = field(default=None, init=False, repr=False)

    async def stop(self) -> None:
        if self.capture is not None:
            await self.capture.stop()
        self.watcher.stop()
        if self.scan_task is not None and not self.scan_task.done():
            self.scan_task.cancel()
            await asyncio.gather(self.scan_task, return_exceptions=True)
        for task in (self.retention_task, self.backfill_task):
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        if self.prompt_adapter is not None:
            self.prompt_adapter.uninstall()
            self.prompt_adapter = None

    async def health(self) -> tuple[HealthStatus, str]:
        """A code (`nox.core.health_reasons`); why goes to the local log, never to `/health`."""
        name = "memory.embeddings"
        if self.embeddings_unavailable:
            return HealthStatus.UNAVAILABLE, note_detail(
                name, "embeddings_unavailable", self.embeddings_unavailable
            )
        if self.scan_error:
            return HealthStatus.LIMITED, note_detail(name, "vault_scan_failed", self.scan_error)
        if not await self._embeddings_answer():
            return HealthStatus.LIMITED, note_detail(
                name, "embeddings_unavailable", "no embeddings; search is by keyword only"
            )
        return HealthStatus.AVAILABLE, OK

    async def _embeddings_answer(self) -> bool:
        now = time.monotonic()
        if self._probe is None or now - self._probe[0] >= _PROBE_TTL_S:
            try:
                up = await asyncio.wait_for(self.embeddings.available(), _PROBE_TIMEOUT_S)
            except TimeoutError:
                up = False
            self._probe = (now, up)
        return self._probe[1]


async def keep_forgetting(job: RetentionJob, *, interval_s: float = RETENTION_INTERVAL_S) -> None:
    """`job.run` now and then every `interval_s`, until cancelled. A failed run is retried."""
    while True:
        try:
            await job.run()
        except Exception as exc:  # noqa: BLE001 - the next run tries again
            log.warning("memory.retention_failed", error=f"{type(exc).__name__}: {exc}")
        await asyncio.sleep(interval_s)


async def keep_embeddings(
    embeddings: EmbeddingService,
    *,
    interval_s: float = BACKFILL_INTERVAL_S,
    skip_path: Callable[[str], bool] | None = None,
    after: asyncio.Task[Any] | None = None,
) -> None:
    """Give entries without a vector one, now and then every `interval_s`, until cancelled.
    `after` is the first vault scan, which embeds its notes itself."""
    if after is not None:
        await asyncio.wait({after})
    while True:
        try:
            if embeddings.has_unembedded() and await embeddings.available():
                stored = await embeddings.backfill(skip_path=skip_path)
                log.info("memory.embeddings_caught_up", count=stored)
        except Exception as exc:  # noqa: BLE001 - the next round tries again
            log.warning("memory.backfill_failed", error=type(exc).__name__)
        await asyncio.sleep(interval_s)


def _build_embed_provider(core: _Core, embed_model: str) -> tuple[OllamaProvider | None, str]:
    """Return `(provider, unavailable_reason)`.

    The provider is built only when Ollama is enabled *and* the egress guard is present: an
    embedding request that bypassed the guard would be an unpoliced outbound request, so a missing
    guard disables embeddings rather than relaxing them.
    """
    ollama_cfg = getattr(core.config.ai.providers, "ollama", None)
    if ollama_cfg is not None and not ollama_cfg.enabled:
        return None, ""
    egress = getattr(core.security, "egress", None)
    if egress is None:
        reason = "no egress guard on the security layer, so embeddings stay disabled"
        log.error("memory.embed_provider_unguarded", reason=reason)
        return None, reason
    base_url = ollama_cfg.base_url if ollama_cfg is not None else "http://127.0.0.1:11434"

    def factory() -> httpx.AsyncClient:
        # Same wiring as the chat provider: every request goes through the guard and reuses its
        # shared SSL context instead of building one per chunk.
        client: httpx.AsyncClient = egress.client(timeout=httpx.Timeout(30.0, connect=5.0))
        return client

    return OllamaProvider(OllamaConfig(base_url=base_url, embed_model=embed_model), factory), ""


def install(core: _Core) -> MemoryRuntime:
    """Wire memory and the vault onto `core` and return the handles. Returns immediately; the
    first full vault scan runs in the background."""
    cfg = core.config.memory
    vault_dir = core.config.paths.vault_dir
    privacy = core.security.privacy
    vault_present = _ensure_vault(vault_dir, core.config.paths.data_dir)

    provider, embeddings_unavailable = _build_embed_provider(core, cfg.embed_model)
    embeddings = EmbeddingService(core.db, provider, model=cfg.embed_model)
    memory_repo = MemoryItemRepository(core.db)
    retrieval = RetrievalService(
        core.db,
        embeddings,
        max_tokens=cfg.retrieval_max_tokens,
        min_score=cfg.retrieval_min_score,
        zones=privacy,
        vault_dir=vault_dir,
    )

    async def on_index_updated(path: str, chunk_count: int) -> None:
        await core.bus.publish(
            Event(
                name=E.MEMORY_INDEX_UPDATED,
                payload={"path": path, "chunks": chunk_count},
                source="memory",
            )
        )

    indexer = VaultIndexer(
        core.db, vault_dir, zones=privacy, embeddings=embeddings, on_index_updated=on_index_updated
    )
    runtime = MemoryRuntime(
        embeddings=embeddings,
        indexer=indexer,
        watcher=VaultWatcher(indexer, vault_dir, debounce_s=cfg.vault_watch_debounce_s),
        writer=VaultWriter(core.db, vault_dir, zones=privacy),
        memory=MemoryService(
            memory_repo,
            privacy,
            embeddings=embeddings,
            bus=core.bus,
            secrets=core.security.secrets,
        ),
        retrieval=retrieval,
        retention=RetentionJob(
            memory_repo,
            core.db,
            embeddings=embeddings,
            audit=core.security.audit,
            bus=core.bus,
            note_version_retention_days=cfg.retention_note_version_days,
        ),
        embeddings_unavailable=embeddings_unavailable,
    )

    register_memory_tools(
        core.tool_registry,
        retrieval=retrieval,
        memory=runtime.memory,
        writer=runtime.writer,
        vault_dir=vault_dir,
        zones=privacy,
        indexer=indexer,
        learning=lambda: core.config.memory.capture_enabled,
    )

    adapter = _PromptAdapter(core.orchestrator, retrieval, k=cfg.retrieval_k)
    adapter.install()
    runtime.prompt_adapter = adapter

    user_name = core.config.identity.user_display_name or "the user"
    runtime.profile = UserProfile(memory_repo, user_name=user_name, max_chars=cfg.profile_max_chars)
    core.orchestrator.profile_block = runtime.profile.block
    runtime.capture = FactCapture(
        memory=runtime.memory,
        profile=runtime.profile,
        complete=core.router.complete,
        user_name=user_name,
        allowed=privacy.allows_memory_write,
        enabled=lambda: core.config.memory.capture_enabled,
        embeddings=embeddings if not embeddings_unavailable else None,
        settle_s=cfg.capture_settle_s,
        batch_turns=cfg.capture_batch_turns,
    )
    core.orchestrator.on_turn_complete = runtime.capture.observe
    register_memory_ipc(core.registry, runtime.profile, runtime.memory, audit=core.security.audit)
    gates = getattr(core.orchestrator, "command_gates", None)
    if gates is not None:
        gates.append(ForgetGate(runtime.memory, audit=core.security.audit))
    runtime.retention_task = asyncio.get_running_loop().create_task(
        keep_forgetting(runtime.retention), name="nox-memory-retention"
    )

    if vault_present:
        if cfg.full_scan_on_boot:
            runtime.scan_task = asyncio.get_running_loop().create_task(
                indexer.full_scan(), name="nox-memory-full-scan"
            )
            runtime.scan_task.add_done_callback(lambda task: _note_scan_result(runtime, task))
        runtime.watcher.start()

    if provider is not None:

        def zoned(rel: str) -> bool:
            names = (rel, str(vault_dir / rel))
            return any(privacy.path_zone(name) is not None for name in names)

        runtime.backfill_task = asyncio.get_running_loop().create_task(
            keep_embeddings(embeddings, skip_path=zoned, after=runtime.scan_task),
            name="nox-memory-backfill",
        )

    async def _on_stopping(_event: Event) -> None:
        runtime.watcher.stop()
        for task in (runtime.retention_task, runtime.backfill_task):
            if task is not None:
                task.cancel()

    core.bus.subscribe(E.SYSTEM_STOPPING, _on_stopping)
    _register_health_check(core, runtime)
    return runtime


def _ensure_vault(vault_dir: Path, data_dir: Path) -> bool:
    """Whether the vault folder is there to index and watch.

    Inside Nox's own data folder - the default, and what a fresh server install has - a missing
    vault is simply created: that is where it is meant to be. Anywhere else a missing folder is
    more likely a drive that is not plugged in, and inventing an empty one there would hide that;
    it is reported instead. Memory about the user works either way: it lives in the database.
    """
    if vault_dir.is_dir():
        return True
    try:
        inside = vault_dir.resolve().is_relative_to(data_dir.resolve())
    except OSError:
        inside = False
    if inside:
        vault_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        log.info("memory.vault_created", path=str(vault_dir))
        return True
    log.warning("memory.vault_missing", path=str(vault_dir), effect="notes are not indexed")
    return False


def _note_scan_result(runtime: MemoryRuntime, task: asyncio.Task[Any]) -> None:
    """A failed first scan leaves the vault index empty; say so instead of dropping the error."""
    if task.cancelled():
        return
    exc = task.exception()
    if exc is None:
        return
    runtime.scan_error = f"{type(exc).__name__}: {exc}"
    log.error("memory.full_scan_failed", error=runtime.scan_error)


def _register_health_check(core: _Core, runtime: MemoryRuntime) -> None:
    health = getattr(core, "health", None)
    if health is None:
        return
    try:
        health.add_check(Check("memory.embeddings", runtime.health))
    except ValueError:  # installed twice on the same core (tests)
        log.debug("memory.health_check_already_registered")


__all__ = ["MemoryRuntime", "install", "keep_forgetting"]
