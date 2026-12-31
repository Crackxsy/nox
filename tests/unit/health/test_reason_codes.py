"""`/health` carries fixed codes, never a path, an exception text or anything about the user.

`/health` needs no authentication. Every check below is driven into its failure states with a
failure text that names a (fictitious) folder, carries an exception and a traceback marker - the
mutation each check must not let through. What reaches the health result has to be a documented
code from `nox.core.health_reasons`; the text belongs in the local log.
"""

from __future__ import annotations

import asyncio
import re
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from nox.core.boot.health import core_health_checks
from nox.core.boot.workers import WorkerSupervisor
from nox.core.bus import AsyncEventBus
from nox.core.events import E, Event, HealthStatus
from nox.core.health import Check, HealthService
from nox.core.health_reasons import (
    CODE_PATTERN,
    REASON_CODES,
    is_reason_code,
    provider_reason_code,
)
from nox.data.db import Database
from nox.data.repos import HealthHistoryRepository
from nox.day.install import _add_health_check as add_day_check
from nox.health.checks import (
    make_audit_chain_check,
    make_audit_write_check,
    make_config_check,
    make_disk_full_check,
    make_pin_check,
    make_vault_unreachable_check,
)
from nox.lan.install import _add_health_check as add_lan_check
from nox.memory.install import MemoryRuntime
from nox.plugins.manager import PluginManager, PluginState
from nox.pm.install import _add_health_check as add_pm_check
from nox.rl.install import RlRuntime
from nox.sensors.install import SensorsRuntime
from nox.settings.twitch_auth import TwitchAuthState
from nox.stream.notices import AuthWatch
from tests.unit.fakes import record_health_details

#: Fictitious places and texts: what a failure might carry on somebody's machine.
WINDOWS_PATH = r"C:\Users\example\Notes\vault"
POSIX_PATH = "/home/example/notes/vault"
LEAK = (
    f"Traceback (most recent call last): OSError: [Errno 13] Permission denied: "
    f"'{WINDOWS_PATH}' ({POSIX_PATH}) SECRET-DETAIL"
)

_DRIVE = re.compile(r"[A-Za-z]:")
_EXCEPTION = re.compile(r"Traceback|[A-Z][a-z]+(?:Error|Exception)\b|Errno")


def assert_clean(reason: str) -> None:
    """A health reason that may be shown to anyone who asks `/health`."""
    assert is_reason_code(reason), f"not a documented code: {reason!r}"
    assert "/" not in reason and "\\" not in reason, reason
    assert not _DRIVE.search(reason), reason
    assert not _EXCEPTION.search(reason), reason
    assert "example" not in reason and "SECRET" not in reason, reason


async def reason_of(check: Check) -> str:
    """The reason as `HealthService` reports it, and the probe's own answer, both checked."""
    status, own = await check.probe()
    assert isinstance(status, HealthStatus)
    assert_clean(own)
    service = HealthService(AsyncEventBus(), checks=[check])
    report = await service.run_once()
    reason = report.components[check.name].reason
    assert_clean(reason)
    return reason


# ---- the code table itself ----------------------------------------------------------------------


def test_every_code_is_a_short_word_with_a_description() -> None:
    assert len(REASON_CODES) > 40
    for code, meaning in REASON_CODES.items():
        assert CODE_PATTERN.fullmatch(code), code
        assert meaning.strip(), code
    assert is_reason_code("")  # "nothing to add" is allowed


def test_a_sentence_is_not_a_code() -> None:
    for text in ("vault unreadable", WINDOWS_PATH, POSIX_PATH, LEAK, "OK", "ok "):
        assert not is_reason_code(text)


# ---- the gate in HealthService ------------------------------------------------------------------


@pytest.fixture
def repo(tmp_path: Path) -> Any:
    db = Database(tmp_path / "nox.db")
    db.migrate()
    yield HealthHistoryRepository(db)
    db.close()


async def test_free_text_from_a_probe_is_withheld_everywhere(
    repo: HealthHistoryRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    details = record_health_details(monkeypatch)

    async def chatty() -> tuple[HealthStatus, str]:
        return HealthStatus.UNAVAILABLE, LEAK

    async def raising() -> tuple[HealthStatus, str]:
        raise PermissionError(LEAK)

    async def hanging() -> tuple[HealthStatus, str]:
        await asyncio.sleep(5)
        return HealthStatus.AVAILABLE, POSIX_PATH

    async def not_a_string() -> tuple[HealthStatus, str]:
        return HealthStatus.LIMITED, cast("str", Path(WINDOWS_PATH))

    bus = AsyncEventBus()
    events: list[Event] = []
    bus.subscribe(E.SYSTEM_HEALTH_CHANGED, events.append)
    bus.subscribe(E.HEALTH_REPORT, events.append)
    service = HealthService(
        bus,
        repo,
        [
            Check("chatty", chatty),
            Check("raising", raising),
            Check("hanging", hanging, timeout_s=0.05),
            Check("not_a_string", not_a_string),
        ],
    )
    report = await service.run_once()

    reasons = {name: entry.reason for name, entry in report.components.items()}
    assert reasons == {
        "chatty": "detail_in_log",
        "raising": "probe_error",
        "hanging": "probe_timeout",
        "not_a_string": "detail_in_log",
    }
    # Nothing of it in the report, the events, or the history table.
    published = " ".join(str(e.payload) for e in events)
    stored = " ".join(row.reason for row in repo.latest_per_component().values())
    for text in (report.model_dump_json(), published, stored):
        assert "example" not in text and "Traceback" not in text and "SECRET" not in text
        assert "\\" not in text and "PermissionError" not in text
    # ...and all of it in the local log, which is where it belongs.
    assert "SECRET-DETAIL" in details.text() and "PermissionError" in details.text()


# ---- health/checks.py ---------------------------------------------------------------------------


async def test_the_disk_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert await reason_of(make_disk_full_check(tmp_path, warn_free_mb=1, critical_free_mb=0)) == (
        "ok"
    )
    assert await reason_of(make_disk_full_check(tmp_path, warn_free_mb=10**12)) == "disk_low"
    assert (
        await reason_of(make_disk_full_check(tmp_path, critical_free_mb=10**12)) == "disk_critical"
    )

    def refuse(_path: Any) -> Any:
        raise OSError(LEAK)

    monkeypatch.setattr(shutil, "disk_usage", refuse)
    assert await reason_of(make_disk_full_check(tmp_path)) == "disk_probe_failed"


async def test_the_vault_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    missing = tmp_path / "example-vault"
    assert await reason_of(make_vault_unreachable_check(missing)) == "vault_missing"
    a_file = tmp_path / "example-file"
    a_file.write_text("x", encoding="utf-8")
    assert await reason_of(make_vault_unreachable_check(a_file)) == "vault_not_a_directory"

    def refuse(_self: Path) -> Any:
        raise PermissionError(LEAK)

    monkeypatch.setattr(Path, "iterdir", refuse)
    assert await reason_of(make_vault_unreachable_check(tmp_path)) == "vault_unreadable"


async def test_the_audit_checks() -> None:
    failing = SimpleNamespace(failing=True, failed_writes=3)
    lost = SimpleNamespace(failing=False, failed_writes=3)
    assert await reason_of(make_audit_write_check(failing)) == "audit_write_failing"
    assert await reason_of(make_audit_write_check(lost)) == "audit_entries_lost"

    class Raises:
        def verify_chain(self) -> bool:
            raise OSError(LEAK)

    class Broken:
        def verify_chain(self) -> bool:
            return False

    assert await reason_of(make_audit_chain_check(Raises())) == "audit_chain_error"
    assert await reason_of(make_audit_chain_check(Broken())) == "audit_chain_broken"


async def test_the_pin_and_config_checks() -> None:
    assert await reason_of(make_pin_check(SimpleNamespace(weak_pin_seen=True))) == "pin_weak"
    rejected = make_config_check(lambda: [f"{POSIX_PATH}/user.yaml: {LEAK}"])
    assert await reason_of(rejected) == "config_settings_ignored"


# ---- the core's own checks ----------------------------------------------------------------------


def _supervisor() -> WorkerSupervisor:
    return WorkerSupervisor(
        job=cast("Any", None),
        command=["worker"],
        cwd=Path("."),
        hub_url=lambda: "ws://127.0.0.1:1/ws",
        data_dir=Path("."),
    )


class _Provider:
    def __init__(self, status: HealthStatus, reason: str) -> None:
        self.info = SimpleNamespace(id="example")
        self._answer = SimpleNamespace(status=status, reason=reason)

    async def health(self) -> Any:
        return self._answer


def _core_checks(**overrides: Any) -> dict[str, Check]:
    arguments: dict[str, Any] = {
        "database": lambda: None,
        "vault_dir": lambda: Path(POSIX_PATH),
        "workers": _supervisor(),
        "voice_enabled": True,
        "tokens": lambda: None,
        "providers": lambda: [],
    }
    arguments.update(overrides)
    return {check.name: check for check in core_health_checks(**arguments)}


async def test_the_database_and_vault_checks() -> None:
    db = SimpleNamespace(ping=lambda: LEAK)
    checks = _core_checks(database=lambda: db)
    assert await reason_of(checks["db"]) == "db_unreachable"
    assert await reason_of(checks["vault"]) == "vault_missing"
    assert await reason_of(_core_checks()["db"]) == "db_not_opened"


async def test_the_voice_check_in_every_state() -> None:
    workers = _supervisor()
    checks = _core_checks(workers=workers)
    assert await reason_of(checks["voice"]) == "worker_not_running"
    assert await reason_of(_core_checks(voice_enabled=False)["voice"]) == "disabled"

    worker = workers.attach("voice", "worker:voice")
    assert await reason_of(checks["voice"]) == "worker_starting"
    worker.registered.set()

    worker.speech, worker.hearing, worker.stt_model = "none", "missing", "small"
    assert await reason_of(checks["voice"]) == "cannot_speak_or_hear"
    for hearing, code in (
        ("missing", "speech_model_missing"),
        ("unverified", "speech_model_unverified"),
        ("corrupt", "speech_model_corrupt"),
        ("none", "cannot_hear"),
    ):
        worker.speech, worker.hearing = "ok", hearing
        assert await reason_of(checks["voice"]) == code
    worker.speech, worker.hearing = "ok", "ok"

    # A worker that sends the device error itself, path and all (an older one, or a bug).
    workers.note_capture(worker, "unavailable", LEAK)
    assert await reason_of(checks["voice"]) == "mic_failed"
    workers.note_capture(worker, "unavailable", "mic_no_input")
    assert await reason_of(checks["voice"]) == "mic_no_input"

    workers.note_capture(worker, "available", "ok", f"speech detection: energy ({WINDOWS_PATH})")
    assert await reason_of(checks["voice"]) == "ok"
    workers.note_capture(worker, "available", "ok", "headphones_recommended")
    assert await reason_of(checks["voice"]) == "headphones_recommended"

    workers.note_capture(worker, "available", "ok")
    workers.note_speech_gap(worker, 900.0, 50)
    assert await reason_of(checks["voice"]) == "speech_pauses"


async def test_the_token_and_secret_checks() -> None:
    assert await reason_of(_core_checks()["tokens"]) == "token_missing"
    for restricted, code in ((None, "token_pending"), (False, "token_not_restricted")):
        store = SimpleNamespace(session_file_restricted=restricted, session_file_blocked=False)
        assert await reason_of(_core_checks(tokens=lambda s=store: s)["tokens"]) == code
    held = SimpleNamespace(session_file_restricted=False, session_file_blocked=True)
    assert await reason_of(_core_checks(tokens=lambda: held)["tokens"]) == "token_file_blocked"

    odd = SimpleNamespace(backend=POSIX_PATH)
    assert await reason_of(_core_checks(secrets=lambda: odd)["secrets"]) == "ok"
    assert await reason_of(_core_checks()["secrets"]) == "secrets_not_opened"


@pytest.mark.parametrize(
    ("status", "said", "code"),
    [
        (HealthStatus.UNAVAILABLE, f"httpx.ConnectError: {LEAK}", "unreachable"),
        (
            HealthStatus.UNAVAILABLE,
            f"command not found: {WINDOWS_PATH}\\claude.exe",
            "not_installed",
        ),
        (
            HealthStatus.UNAVAILABLE,
            "2.1 (Claude Code); Failed to authenticate: OAuth",
            "login_required",
        ),
        (HealthStatus.LIMITED, "model example-model:3b not pulled", "model_not_pulled"),
        (
            HealthStatus.UNAVAILABLE,
            LEAK.replace("Permission denied", "boom"),
            "provider_unavailable",
        ),
        (HealthStatus.AVAILABLE, f"2.1 (Claude Code); round-trip 2498 ms {POSIX_PATH}", "ok"),
    ],
)
async def test_an_ai_provider_s_own_words_become_a_code(
    status: HealthStatus, said: str, code: str
) -> None:
    checks = _core_checks(providers=lambda: [_Provider(status, said)])
    assert await reason_of(checks["ai.example"]) == code
    assert provider_reason_code(status, said) == code


# ---- the extensions' checks ---------------------------------------------------------------------


class _Health:
    def __init__(self) -> None:
        self.checks: dict[str, Check] = {}

    def add_check(self, check: Check) -> None:
        self.checks[check.name] = check


async def test_the_day_check() -> None:
    feed = SimpleNamespace(error=LEAK, label=f"Calendar of example ({POSIX_PATH})", configured=True)
    runtime = SimpleNamespace(
        scheduler=SimpleNamespace(failing=False, tick_failures=0, last_tick_error=""),
        calendar=SimpleNamespace(status=lambda: [feed]),
    )
    core = SimpleNamespace(health=_Health())
    add_day_check(cast("Any", core), cast("Any", runtime))
    check = core.health.checks["day"]
    assert await reason_of(check) == "calendar_failing"
    runtime.scheduler = SimpleNamespace(failing=True, tick_failures=4, last_tick_error=LEAK)
    assert await reason_of(check) == "reminders_failing"


async def test_the_lan_check() -> None:
    runtime = SimpleNamespace(server=None, error=LEAK, warning="", paused=False)
    core = SimpleNamespace(health=_Health())
    add_lan_check(core, cast("Any", runtime))
    check = core.health.checks["lan"]
    assert await reason_of(check) == "lan_failed"
    runtime.server, runtime.error, runtime.warning = object(), "", LEAK
    assert await reason_of(check) == "lan_cert_check_failed"


async def test_the_memory_pm_rl_and_sensor_checks() -> None:
    memory = SimpleNamespace(embeddings_unavailable=LEAK, scan_error="")
    assert await reason_of(Check("memory.embeddings", lambda: MemoryRuntime.health(memory))) == (
        "embeddings_unavailable"
    )
    memory.embeddings_unavailable, memory.scan_error = "", LEAK
    assert await reason_of(Check("memory.embeddings", lambda: MemoryRuntime.health(memory))) == (
        "vault_scan_failed"
    )

    core = SimpleNamespace(health=_Health())
    add_pm_check(core, cast("Any", SimpleNamespace(indexed=asyncio.Event(), item_count=3)))
    assert await reason_of(core.health.checks["pm"]) == "pm_indexing"

    rl = SimpleNamespace(vision_unavailable=LEAK)
    assert await reason_of(Check("rl.vision", lambda: RlRuntime.vision_health(rl))) == (
        "vision_unavailable"
    )

    sensors = SimpleNamespace(sensors=lambda: [("foreground", SimpleNamespace(last_error=LEAK))])
    assert await reason_of(Check("sensors", lambda: SensorsRuntime.health(sensors))) == (
        "sensor_failing"
    )


async def test_the_plugin_check() -> None:
    failed = SimpleNamespace(
        state=PluginState.FAILED, reason=LEAK, enabled=True, process=None, tools=[]
    )
    manager = SimpleNamespace(_records={"example": failed})

    async def probe() -> tuple[HealthStatus, str]:
        return PluginManager.health_of(manager, "example")

    assert await reason_of(Check("plugin.example", probe)) == "plugin_failed"


async def test_the_stream_login_checks() -> None:
    twitch = SimpleNamespace(state=TwitchAuthState.ERROR, status=lambda: {"error": LEAK})
    watch = SimpleNamespace(_twitch=twitch, _obs_error=LEAK)
    assert await reason_of(Check("twitch.login", lambda: AuthWatch.twitch_health(watch))) == (
        "twitch_unreachable"
    )
    assert await reason_of(Check("obs.login", lambda: AuthWatch.obs_health(watch))) == (
        "obs_login_failed"
    )
