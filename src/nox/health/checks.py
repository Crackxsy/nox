"""Health checks for the Failure and Recovery Model rows `HealthService` did not yet cover: disk
full,
vault unreachable, audit chain broken, config invalid (Health & Recovery).

Each factory returns a `nox.core.health.Check` - a named async probe - so it plugs straight into
the existing `HealthService.add_check` without changing that module. Every reason is a fixed code
from `nox.core.health_reasons`: `/health` needs no authentication, so a path, a number of megabytes
or an exception text goes to the local log (`note_detail`), never into the reason.
"""

from __future__ import annotations

import asyncio
import re
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from nox.core.events import HealthStatus
from nox.core.health import Check
from nox.core.health_reasons import OK, note_detail
from nox.core.logging import get_logger

log = get_logger(__name__)

DISK_COMPONENT = "system.disk"
VAULT_COMPONENT = "memory.vault"
AUDIT_CHAIN_COMPONENT = "security.audit_chain"
AUDIT_CHAIN_TIMEOUT_S = 30.0
#: How long one health round waits for the chain walk before it answers without it.
AUDIT_CHAIN_WAIT_S = 5.0
#: How long the previous result still counts while the next walk is running. After that the
#: check reports LIMITED: not known to be intact, but not known to be broken either.
AUDIT_CHAIN_FRESH_S = 30.0
#: A walk that has not ended after this long counts as "the chain cannot be verified".
AUDIT_CHAIN_STALL_S = 300.0
CONFIG_COMPONENT = "system.config"

DEFAULT_DISK_WARN_MB = 1024.0
DEFAULT_DISK_CRITICAL_MB = 200.0


class AuditVerifier(Protocol):
    def verify_chain(self) -> bool: ...


def make_disk_full_check(
    path: Path,
    *,
    warn_free_mb: float = DEFAULT_DISK_WARN_MB,
    critical_free_mb: float = DEFAULT_DISK_CRITICAL_MB,
    name: str = DISK_COMPONENT,
) -> Check:
    """Failure Model "Disk full": write errors stop memory writes/log rotation but keep the kill
    switch and pet - this probe is the early-warning side of that row."""

    async def probe() -> tuple[HealthStatus, str]:
        # Deliberately synchronous (ASYNC240): a stat()/small dir listing on local disk, same
        # trade-off as nox.memory.vault_index (module docstring there has the fuller rationale).
        probe_path = path if path.exists() else path.parent  # noqa: ASYNC240
        try:
            usage = shutil.disk_usage(probe_path)
        except OSError as exc:
            return HealthStatus.UNAVAILABLE, note_detail(name, "disk_probe_failed", exc)
        free_mb = usage.free / (1024 * 1024)
        if free_mb < critical_free_mb:
            detail = f"{free_mb:.0f} MB free, critical below {critical_free_mb:.0f} MB"
            return HealthStatus.UNAVAILABLE, note_detail(name, "disk_critical", detail)
        if free_mb < warn_free_mb:
            detail = f"{free_mb:.0f} MB free, warning below {warn_free_mb:.0f} MB"
            return HealthStatus.LIMITED, note_detail(name, "disk_low", detail)
        return HealthStatus.AVAILABLE, OK

    return Check(name=name, probe=probe)


def make_vault_unreachable_check(vault_dir: Path, *, name: str = VAULT_COMPONENT) -> Check:
    """Failure Model "Vault unreachable (drive missing)": read-only memory from SQLite cache, no
    writes queued > 24 h - this probe is what the degraded-mode matrix reacts to."""

    async def probe() -> tuple[HealthStatus, str]:
        # Deliberately synchronous (ASYNC240): see the disk-full check above for the rationale.
        # Where the notes live is not for an unauthenticated caller: the path goes to the log.
        if not vault_dir.exists():  # noqa: ASYNC240
            return HealthStatus.UNAVAILABLE, note_detail(name, "vault_missing", vault_dir)
        if not vault_dir.is_dir():  # noqa: ASYNC240
            return HealthStatus.UNAVAILABLE, note_detail(name, "vault_not_a_directory", vault_dir)
        try:
            next(vault_dir.iterdir(), None)  # noqa: ASYNC240
        except OSError as exc:
            return HealthStatus.UNAVAILABLE, note_detail(name, "vault_unreadable", exc)
        return HealthStatus.AVAILABLE, ""

    return Check(name=name, probe=probe)


def make_audit_write_check(audit: object, *, name: str = "security.audit_write") -> Check:
    """Whether the audit log can still be written (`QueuedAuditLog`). A failed write used to be a
    log line only: the chain still verifies when entries are simply missing."""

    async def probe() -> tuple[HealthStatus, str]:
        lost = int(getattr(audit, "failed_writes", 0))
        if getattr(audit, "failing", False):
            # Actions that change things are refused while this lasts.
            return HealthStatus.UNAVAILABLE, "audit_write_failing"
        if lost:
            return HealthStatus.LIMITED, note_detail(name, "audit_entries_lost", f"{lost} lost")
        return HealthStatus.AVAILABLE, ""

    return Check(name=name, probe=probe)


def make_pin_check(pin: object, *, name: str = "security.pin") -> Check:
    """Hint after a PIN shorter than today's minimum was used: it still works."""

    async def probe() -> tuple[HealthStatus, str]:
        if getattr(pin, "weak_pin_seen", False):
            # Shorter than 6 characters: it still works, and a longer one should be set.
            return HealthStatus.LIMITED, "pin_weak"
        return HealthStatus.AVAILABLE, ""

    return Check(name=name, probe=probe)


def make_audit_chain_check(
    audit: AuditVerifier,
    *,
    name: str = AUDIT_CHAIN_COMPONENT,
    wait_s: float = AUDIT_CHAIN_WAIT_S,
    fresh_s: float = AUDIT_CHAIN_FRESH_S,
    stall_s: float = AUDIT_CHAIN_STALL_S,
    clock: Callable[[], float] = time.monotonic,
) -> Check:
    """Failure Model "Audit chain broken": logged, kept, a new chain starts, and normal mode needs
    the PIN to resume - `DegradedModeService` is what actually engages the kill switch on this
    probe going UNAVAILABLE; this probe only reports honestly.

    The walk runs as its own task across health rounds, so a slow one does not end the probe in a
    timeout, which would count as a broken chain. What the probe answers:

    * AVAILABLE only for a walk that completed and found the chain intact - that walk, or the one
      before it while the next has been running for less than `fresh_s`;
    * LIMITED while no walk has completed yet, or the running one is older than `fresh_s`;
    * UNAVAILABLE for a broken chain, a verifier that raises, and a walk that does not end within
      `stall_s`. A running walk never hides such a result.
    """
    walk: asyncio.Task[bool] | None = None
    started = 0.0
    last: tuple[HealthStatus, str] | None = None

    def collect(finished: asyncio.Task[bool]) -> tuple[HealthStatus, str]:
        nonlocal walk, last
        walk = None
        try:
            ok = finished.result()
        except Exception as exc:  # noqa: BLE001 - a broken verifier is itself UNAVAILABLE, not a crash
            last = (HealthStatus.UNAVAILABLE, note_detail(name, "audit_chain_error", exc))
        else:
            last = (
                (HealthStatus.AVAILABLE, "")
                if ok
                else (HealthStatus.UNAVAILABLE, "audit_chain_broken")
            )
        return last

    async def probe() -> tuple[HealthStatus, str]:
        nonlocal walk, started, last
        if walk is not None and walk.done():
            # Ended between two rounds. A failure is reported before another walk can start.
            result = collect(walk)
            if result[0] is HealthStatus.UNAVAILABLE:
                return result
        if walk is None:
            # Off the loop: it re-hashes every row.
            walk = asyncio.create_task(asyncio.to_thread(audit.verify_chain))
            # A walk nobody collects (shutdown) must not be reported as an unretrieved error.
            walk.add_done_callback(lambda task: None if task.cancelled() else task.exception())
            started = clock()
        current = walk
        await asyncio.wait({current}, timeout=wait_s)
        if current.done() and walk is current:
            return collect(current)
        age = clock() - started
        if not current.done() and age >= stall_s:
            last = (HealthStatus.UNAVAILABLE, "audit_chain_stalled")
        if last is None:
            return HealthStatus.LIMITED, "audit_chain_pending"
        if last[0] is HealthStatus.AVAILABLE and not current.done() and age >= fresh_s:
            return HealthStatus.LIMITED, "audit_chain_slow"
        return last

    return Check(name=name, probe=probe, timeout_s=AUDIT_CHAIN_TIMEOUT_S)


def make_config_check(
    warnings: Callable[[], list[object]], *, name: str = CONFIG_COMPONENT
) -> Check:
    """Failure Model "Config invalid": defaults + user notice - `warnings` is
    `NoxConfig.warnings` (what `load_config` could not use)."""

    async def probe() -> tuple[HealthStatus, str]:
        found = warnings()
        if found:
            # The code goes to the health page; the setting names (never values or paths) to
            # the local log, and `nox doctor` lists them in full.
            return HealthStatus.LIMITED, note_detail(
                name, config_code(found), config_summary(found)
            )
        return HealthStatus.AVAILABLE, ""

    return Check(name=name, probe=probe)


#: How many setting names the health reason lists before it says "and more".
_MAX_LISTED_KEYS = 6
#: A setting name as Nox writes them. The health page needs no authentication, so anything else a
#: file may use as a key is not repeated there.
_SETTING_NAME = re.compile(r"[a-z0-9_]+(\.[a-z0-9_]+)*")


def _key_list(keys: list[str]) -> str:
    shown: list[str] = []
    for key in dict.fromkeys(keys):
        name = key if len(key) <= 60 and _SETTING_NAME.fullmatch(key) else "(another key)"
        if name not in shown:
            shown.append(name)
    more = ", ..." if len(shown) > _MAX_LISTED_KEYS else ""
    return ", ".join(shown[:_MAX_LISTED_KEYS]) + more


def config_code(warnings: list[object]) -> str:
    """The health code for what `load_config` could not use - the gravest kind first."""
    kinds = {str(getattr(w, "kind", "")) for w in warnings}
    if "unreadable" in kinds:
        return "config_unreadable"
    if "strict_value" in kinds:
        return "config_strict_values"
    return "config_settings_ignored"


def config_summary(warnings: list[object]) -> str:
    """One line naming the settings concerned - names only, never values or paths."""
    kinds = [(str(getattr(w, "kind", "")), str(getattr(w, "key", ""))) for w in warnings]
    parts: list[str] = []
    if any(kind == "unreadable" for kind, _ in kinds):
        parts.append("a settings file cannot be used; protective settings are at their strictest")
    unused = [key for kind, key in kinds if key and kind in ("unknown_key", "invalid_value", "")]
    if unused:
        parts.append(f"not used: {_key_list(unused)}")
    strict = [key for kind, key in kinds if kind == "strict_value"]
    if strict:
        parts.append(f"strictest value in force: {_key_list(strict)}")
    if not parts:
        parts.append(f"{len(warnings)} settings problem(s)")
    return "; ".join(parts) + " - details: nox doctor"
