"""Health checks for the Failure and Recovery Model rows `HealthService` did not yet cover: disk
full,
vault unreachable, audit chain broken, config invalid (Health & Recovery).

Each factory returns a `nox.core.health.Check` - a named async probe - so it plugs straight into
the existing `HealthService.add_check` without changing that module.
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
            return HealthStatus.UNAVAILABLE, f"disk usage probe failed: {exc}"
        free_mb = usage.free / (1024 * 1024)
        if free_mb < critical_free_mb:
            return (
                HealthStatus.UNAVAILABLE,
                f"disk free {free_mb:.0f} MB < critical {critical_free_mb:.0f} MB",
            )
        if free_mb < warn_free_mb:
            return (
                HealthStatus.LIMITED,
                f"disk free {free_mb:.0f} MB < warning {warn_free_mb:.0f} MB",
            )
        return HealthStatus.AVAILABLE, f"disk free {free_mb:.0f} MB"

    return Check(name=name, probe=probe)


def make_vault_unreachable_check(vault_dir: Path, *, name: str = VAULT_COMPONENT) -> Check:
    """Failure Model "Vault unreachable (drive missing)": read-only memory from SQLite cache, no
    writes queued > 24 h - this probe is what the degraded-mode matrix reacts to."""

    async def probe() -> tuple[HealthStatus, str]:
        # Deliberately synchronous (ASYNC240): see the disk-full check above for the rationale.
        if not vault_dir.exists():  # noqa: ASYNC240
            return HealthStatus.UNAVAILABLE, f"vault_dir missing: {vault_dir}"
        if not vault_dir.is_dir():  # noqa: ASYNC240
            return HealthStatus.UNAVAILABLE, f"vault_dir is not a directory: {vault_dir}"
        try:
            next(vault_dir.iterdir(), None)  # noqa: ASYNC240
        except OSError as exc:
            return HealthStatus.UNAVAILABLE, f"vault_dir unreadable: {exc}"
        return HealthStatus.AVAILABLE, ""

    return Check(name=name, probe=probe)


def make_audit_write_check(audit: object, *, name: str = "security.audit_write") -> Check:
    """Whether the audit log can still be written (`QueuedAuditLog`). A failed write used to be a
    log line only: the chain still verifies when entries are simply missing."""

    async def probe() -> tuple[HealthStatus, str]:
        lost = int(getattr(audit, "failed_writes", 0))
        if getattr(audit, "failing", False):
            return (
                HealthStatus.UNAVAILABLE,
                "the audit log cannot be written; actions that change things are refused",
            )
        if lost:
            return HealthStatus.LIMITED, f"{lost} audit entries could not be written"
        return HealthStatus.AVAILABLE, ""

    return Check(name=name, probe=probe)


def make_pin_check(pin: object, *, name: str = "security.pin") -> Check:
    """Hint after a PIN shorter than today's minimum was used: it still works."""

    async def probe() -> tuple[HealthStatus, str]:
        if getattr(pin, "weak_pin_seen", False):
            return (
                HealthStatus.LIMITED,
                "your PIN is shorter than 6 characters; it still works, set a longer one",
            )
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
            last = (HealthStatus.UNAVAILABLE, f"audit chain verify error: {exc}")
        else:
            last = (
                (HealthStatus.AVAILABLE, "")
                if ok
                else (HealthStatus.UNAVAILABLE, "audit hash chain broken")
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
            last = (HealthStatus.UNAVAILABLE, "audit chain could not be verified in time")
        if last is None:
            return HealthStatus.LIMITED, "audit chain not verified yet"
        if last[0] is HealthStatus.AVAILABLE and not current.done() and age >= fresh_s:
            return HealthStatus.LIMITED, "audit chain check is taking long"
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
            return HealthStatus.LIMITED, config_summary(found)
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
