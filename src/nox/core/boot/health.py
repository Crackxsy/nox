"""The health checks the core owns.

Each one answers the same question in its own area: does this work right now, and if not, why - as
a fixed code from `nox.core.health_reasons` that the dashboard turns into words the user can act on.
`/health` needs no authentication, so a path or an exception text goes to the local log, never into
the reason. A check never guesses - a component that cannot be asked reports
`unavailable` with the reason, not `available` by omission. Extensions add their own checks from
their `install(core)`; these are the ones every Nox has.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

from nox.ai.base import AiProvider
from nox.core.boot.workers import WorkerSupervisor
from nox.core.events import HealthStatus
from nox.core.health import Check
from nox.core.health_reasons import OK, is_reason_code, note_detail, provider_reason_code
from nox.data.db import Database
from nox.ipc.tokens import TokenStore
from nox.voice.engine_status import WORKER_DOWN, engine_health
from nox.voice.latency import GAP_MIN_SAMPLES, SENTENCE_GAP_BUDGET_MS

__all__ = ["core_health_checks"]

#: A model provider is allowed longer than the others: a cold local model or a cloud round-trip
#: legitimately takes seconds, and timing it out early would report a working provider as broken.
PROVIDER_PROBE_TIMEOUT_S = 15.0


def core_health_checks(
    *,
    database: Callable[[], Database | None],
    vault_dir: Callable[[], Path],
    workers: WorkerSupervisor,
    voice_enabled: bool,
    tokens: Callable[[], TokenStore | None],
    providers: Callable[[], list[AiProvider]],
    secrets: Callable[[], Any] = lambda: None,
) -> list[Check]:
    """Build the core's checks. Everything is read through a callable, because the components are
    built in order and a check may be created before the thing it asks about exists."""

    async def db_check() -> tuple[HealthStatus, str]:
        db = database()
        if db is None:
            return HealthStatus.UNAVAILABLE, "db_not_opened"
        # Integrity is checked once, when the database is opened (`nox.core.boot.persistence`);
        # this asks only whether it answers, which is cheap enough to ask every interval.
        error = await asyncio.to_thread(db.ping)
        if error:
            return HealthStatus.UNAVAILABLE, note_detail("db", "db_unreachable", error)
        return HealthStatus.AVAILABLE, OK

    async def vault_check() -> tuple[HealthStatus, str]:
        # The reason is a word, not the path: `/health` needs no authentication, and where the
        # user keeps their notes is not something an unauthenticated caller should learn. The path
        # itself is in the authenticated `/api/state`.
        exists = await asyncio.to_thread(vault_dir().exists)
        if not exists:
            return HealthStatus.UNAVAILABLE, "vault_missing"
        return HealthStatus.AVAILABLE, OK

    async def voice_check() -> tuple[HealthStatus, str]:
        if not voice_enabled:
            return HealthStatus.UNAVAILABLE, "disabled"  # voice is switched off
        worker = workers.get("voice")
        if worker is None or (worker.process is not None and worker.process.poll() is not None):
            return HealthStatus.UNAVAILABLE, WORKER_DOWN
        # Registered but not yet ready means the engines are still loading: `limited`, not
        # `available`, because nothing can be spoken yet.
        if not worker.registered.is_set():
            return HealthStatus.LIMITED, "worker_starting"
        # A missing voice or speech model matters more than anything about the microphone.
        engines = engine_health(worker.speech, worker.hearing, worker.stt_model)
        if engines is not None:
            return engines
        # A microphone that fails or is gone leaves Nox able to speak but deaf: `limited`, and the
        # reason says what is wrong, so the tile never claims a voice that cannot hear is fine.
        # The worker reports a code; anything else (an older worker) is only "the microphone fails".
        if worker.capture is not None and worker.capture[0] is not HealthStatus.AVAILABLE:
            said = worker.capture[1]
            if said.startswith("mic_") and is_reason_code(said):
                return HealthStatus.LIMITED, said
            return HealthStatus.LIMITED, note_detail("voice", "mic_failed", said)
        # Speech with pauses in it is not broken, but it is not what was promised either: the
        # tile says so once there are enough sentence boundaries to judge by.
        if worker.speech_gap is not None:
            p95_ms, gaps = worker.speech_gap
            if gaps >= GAP_MIN_SAMPLES and p95_ms >= SENTENCE_GAP_BUDGET_MS:
                detail = f"p95 {p95_ms:g} ms (budget {SENTENCE_GAP_BUDGET_MS:g} ms)"
                return HealthStatus.LIMITED, note_detail("voice", "speech_pauses", detail)
        # Working, with something worth knowing: it rides in the reason, the status stays available.
        # The worker sends codes, most important first; only a known one is passed on.
        if worker.capture_hint:
            hint = next((h for h in worker.capture_hint.split(",") if h and is_reason_code(h)), "")
            return HealthStatus.AVAILABLE, hint or note_detail(
                "voice", OK, f"capture hint: {worker.capture_hint}"
            )
        return HealthStatus.AVAILABLE, OK

    async def tokens_check() -> tuple[HealthStatus, str]:
        # The session token file is a secret on disk. When its permissions could not be tightened,
        # health says so, rather than leaving the promise in a docstring.
        store = tokens()
        if store is None:
            return HealthStatus.UNAVAILABLE, "token_missing"
        restricted = store.session_file_restricted
        if restricted is None:
            return HealthStatus.LIMITED, "token_pending"
        if store.session_file_blocked:
            return HealthStatus.LIMITED, "token_file_blocked"
        if restricted:
            return HealthStatus.AVAILABLE, OK  # readable by this account only
        return HealthStatus.LIMITED, "token_not_restricted"

    async def secrets_check() -> tuple[HealthStatus, str]:
        # Which store holds the PIN and the tokens. The owner-only file is a deliberate trade-off
        # on a machine without a keyring, so it is `limited` rather than hidden; a keyring this
        # installation used and can no longer reach means the PIN cannot be checked at all.
        store = secrets()
        backend = getattr(store, "backend", None)
        if backend == "keyring":
            return HealthStatus.AVAILABLE, "secrets_keyring"
        if backend == "file":
            return HealthStatus.LIMITED, "secrets_file"
        if backend == "unavailable":
            return HealthStatus.UNAVAILABLE, "secrets_keyring_unreachable"
        if backend is None:
            return HealthStatus.LIMITED, "secrets_not_opened"
        return HealthStatus.AVAILABLE, note_detail("secrets", OK, f"backend {backend}")

    checks = [
        Check("db", db_check),
        Check("vault", vault_check),
        Check("voice", voice_check),
        Check("tokens", tokens_check),
        Check("secrets", secrets_check),
    ]
    for provider in providers():

        async def probe(p: AiProvider = provider) -> tuple[HealthStatus, str]:
            # The provider's own words (a version, a model name, an exception text) are for the
            # authenticated provider card; `/health` gets the code, the words go to the log.
            info = await p.health()
            code = provider_reason_code(info.status, info.reason)
            if code != info.reason and info.status is not HealthStatus.AVAILABLE:
                note_detail(f"ai.{p.info.id}", code, info.reason)
            return info.status, code

        checks.append(Check(f"ai.{provider.info.id}", probe, timeout_s=PROVIDER_PROBE_TIMEOUT_S))
    return checks
