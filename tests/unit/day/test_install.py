"""`nox.day.install`: the extension wires itself onto a core; a due reminder reaches proactive."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from nox.core.boot.workers import WorkerSpeaker
from nox.core.config import NoxConfig
from nox.core.events import HealthStatus
from nox.data.db import Database
from nox.day.install import CALENDAR_SECRETS, install
from nox.ipc.dispatch import RequestRegistry
from nox.ipc.server import IpcHub
from nox.proactive.models import AttentionDecision
from nox.tools.registry import ToolRegistry
from tests.unit.day.test_calendar import _FakeClient
from tests.unit.fakes import record_health_details


class _Secrets:
    def get(self, _name: str) -> str | None:
        return None


class _Health:
    def __init__(self) -> None:
        self.checks: dict[str, Any] = {}

    def add_check(self, check: Any) -> None:
        if check.name in self.checks:
            raise ValueError(check.name)
        self.checks[check.name] = check


class _Proactive:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

        self.channel = "speech+toast"

    async def notify(self, kind: str, priority: str, text: str, **_kw: Any) -> AttentionDecision:
        self.calls.append((kind, priority, text))
        return AttentionDecision(allowed=True, channel=self.channel)


class _Policy:
    allowed = True

    def may_speak(self, _kind: str) -> tuple[bool, str]:
        return self.allowed, "ok" if self.allowed else "muted"


class _Hub:
    def __init__(self) -> None:
        self.roles: list[str] = []

    def clients(self) -> list[Any]:
        return [SimpleNamespace(role=role) for role in self.roles]


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Any]:
    db = Database(tmp_path / "nox.db")
    db.migrate()
    proactive = _Proactive()
    yield SimpleNamespace(
        config=NoxConfig(),
        db=db,
        security=SimpleNamespace(secrets=_Secrets(), egress=SimpleNamespace(client=None)),
        tool_registry=ToolRegistry(),
        registry=RequestRegistry(),
        extensions={"proactive": SimpleNamespace(service=proactive)},
        health=_Health(),
        proactive=proactive,
        speaker=SimpleNamespace(ready=True),
        speech_policy=_Policy(),
        hub=_Hub(),
    )
    db.close()


async def test_install_registers_tools_requests_and_a_health_check(core: Any) -> None:
    runtime = install(core)
    assert runtime is not None
    try:
        assert {"calendar.today", "reminder.set"} <= set(core.tool_registry.names())
        assert {"day.today", "day.reminder.cancel"} <= set(core.registry.names())
        status, detail = await core.health.checks["day"].probe()
        assert (status, detail) == (HealthStatus.LIMITED, "no_calendar")
        assert len(CALENDAR_SECRETS) == 2
    finally:
        await runtime.stop()


async def test_a_due_reminder_is_spoken_through_proactive(core: Any) -> None:
    core.config = NoxConfig.model_validate({"day": {"reminder_poll_s": 5.0}})
    runtime = install(core)
    assert runtime is not None
    try:
        runtime.reminders.add(
            text="Zahnarzt anrufen", due_at=datetime.now(UTC) - timedelta(seconds=5)
        )
        fired = await runtime.scheduler.tick()
        assert len(fired) == 1
        assert core.proactive.calls == [("urgent", "reminder", "Erinnerung: Zahnarzt anrufen")]
    finally:
        await runtime.stop()


async def test_disconnecting_a_calendar_removes_its_appointments_at_once(core: Any) -> None:
    today = datetime.now(UTC).strftime("%Y%m%d")
    feed = (
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//test//EN\nBEGIN:VEVENT\nUID:made-up\n"
        f"DTSTART;VALUE=DATE:{today}\nSUMMARY:Erfundener Termin\nEND:VEVENT\nEND:VCALENDAR\n"
    )
    stored = {CALENDAR_SECRETS[0]: "https://calendar.example/a.ics"}
    core.security = SimpleNamespace(
        secrets=stored,
        egress=SimpleNamespace(client=lambda **_kw: _FakeClient(feed)),
    )
    runtime = install(core)
    assert runtime is not None
    try:
        await runtime.calendar.refresh()
        assert [e.title for e in runtime.calendar.upcoming(2)] == ["Erfundener Termin"]
        stored.clear()
        await runtime.calendar.ensure_fresh()
        assert runtime.calendar.upcoming(2) == [] and not runtime.calendar.configured
    finally:
        await runtime.stop()


async def test_the_extension_can_be_switched_off(core: Any) -> None:
    core.config = NoxConfig.model_validate({"day": {"enabled": False}})
    assert install(core) is None
    await asyncio.sleep(0)


async def test_an_unavailable_credential_store_is_reported_as_such_not_as_no_calendar(
    core: Any,
) -> None:
    from nox.security.secret_names import SecretStoreUnavailableError

    class _LockedSecrets:
        def get(self, _name: str) -> str | None:
            raise SecretStoreUnavailableError("OS keyring: locked")

    core.security = SimpleNamespace(secrets=_LockedSecrets(), egress=SimpleNamespace(client=None))
    runtime = install(core)
    assert runtime is not None
    try:
        await runtime.calendar.refresh()
        status, detail = await core.health.checks["day"].probe()
        assert (status, detail) == (HealthStatus.LIMITED, "calendar_failing")
    finally:
        await runtime.stop()


async def test_a_failing_reminder_loop_shows_in_the_health_check(
    core: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    details = record_health_details(monkeypatch)
    runtime = install(core)
    assert runtime is not None
    try:
        await runtime.calendar.refresh()
        runtime.scheduler.failing = True
        runtime.scheduler.tick_failures = 3
        runtime.scheduler.last_tick_error = "OperationalError"
        status, detail = await core.health.checks["day"].probe()
        assert (status, detail) == (HealthStatus.LIMITED, "reminders_failing")
        # What failed, and how often, is in the local log - not in `/health`.
        assert "OperationalError" in details.text() and "3" in details.text()
    finally:
        await runtime.stop()


async def test_a_muted_reminder_waits_until_somebody_can_see_it(core: Any) -> None:
    core.speech_policy.allowed = False
    core.hub.roles = ["shell", "pet"]  # neither of them shows notifications
    runtime = install(core)
    assert runtime is not None
    try:
        runtime.reminders.add(text="Tee", due_at=datetime.now(UTC) - timedelta(seconds=5))
        assert await runtime.scheduler.tick() == [] and core.proactive.calls == []
        assert len(runtime.reminders.list_open()) == 1
        core.hub.roles = ["dashboard"]
        core.proactive.channel = "toast"
        assert len(await runtime.scheduler.tick()) == 1
    finally:
        await runtime.stop()


async def test_a_reminder_whose_voice_failed_with_no_screen_stays_open(core: Any) -> None:
    core.proactive.channel = "toast"
    runtime = install(core)
    assert runtime is not None
    try:
        runtime.reminders.add(text="Tee", due_at=datetime.now(UTC) - timedelta(seconds=5))
        assert await runtime.scheduler.tick() == []
        assert len(core.proactive.calls) == 1 and len(runtime.reminders.list_open()) == 1
    finally:
        await runtime.stop()


async def test_the_purge_forgets_old_reminders_and_notices(core: Any) -> None:
    purged: list[bool] = []
    core.proactive.purge_expired = lambda: purged.append(True)
    runtime = install(core)
    assert runtime is not None
    try:
        row = runtime.reminders.add(text="alt", due_at=datetime.now(UTC) - timedelta(days=40))
        runtime.reminders.mark_fired(row.id)
        runtime.purge()
        assert runtime.reminders.get(row.id) is None and purged == [True]
    finally:
        await runtime.stop()


async def test_a_reminder_due_before_the_voice_worker_is_ready_stays_open(core: Any) -> None:
    client: dict[str, str | None] = {"id": None}
    core.speaker = WorkerSpeaker(cast(IpcHub, None), lambda: client["id"])
    runtime = install(core)
    assert runtime is not None
    try:
        runtime.reminders.add(text="Tee", due_at=datetime.now(UTC) - timedelta(seconds=5))
        assert await runtime.scheduler.tick() == [] and core.proactive.calls == []
        assert len(runtime.reminders.list_open()) == 1
        client["id"] = "voice-1"
        assert len(await runtime.scheduler.tick()) == 1
    finally:
        await runtime.stop()


async def test_a_voice_worker_lost_during_the_callout_does_not_count_as_spoken(core: Any) -> None:
    async def notify(*_args: Any, **_kw: Any) -> AttentionDecision:
        core.speaker.ready = False
        return AttentionDecision(allowed=True, channel="speech+toast")

    core.proactive.notify = notify
    runtime = install(core)
    assert runtime is not None
    try:
        runtime.reminders.add(text="Tee", due_at=datetime.now(UTC) - timedelta(seconds=5))
        assert await runtime.scheduler.tick() == []
        assert len(runtime.reminders.list_open()) == 1
    finally:
        await runtime.stop()


async def test_install_hands_the_snooze_sentence_to_the_orchestrator(core: Any) -> None:
    core.orchestrator = SimpleNamespace(command_gates=[])
    runtime = install(core)
    assert runtime is not None
    row = runtime.reminders.add(text="Tee abgiessen", due_at=datetime.now(UTC))
    runtime.reminders.mark_fired(row.id)

    [gate] = core.orchestrator.command_gates
    answer = await gate.handle("In 10 Minuten nochmal", "de", "c", on_air=False)

    assert answer is not None and "Tee abgiessen" in answer
    await runtime.stop()
