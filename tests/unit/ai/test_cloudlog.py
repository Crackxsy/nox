"""Every cloud call leaves a lasting record: when, why, which model, how much, what kind of cost.
Never what was said."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from nox.ai.billing import CostKind
from nox.ai.cloudlog import CloudCall, audit_recorder, recorded
from nox.ai.errors import ProviderError, ProviderLimitedError, ProviderTimeoutError
from nox.ai.providers.claude_code import ClaudeCodeProvider
from nox.security.audit import SqliteAuditLog

from . import test_claude_persistent as session_tests
from .conftest import make_request
from .test_claude_billing import provider as cli_provider

SECRET_WORDS = "Geheimrezept Zimtschnecke"


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def audit(clock: Clock | None = None) -> SqliteAuditLog:
    return SqliteAuditLog(
        sqlite3.connect(":memory:", check_same_thread=False), clock=clock or Clock()
    )


def cloud_rows(log: SqliteAuditLog) -> list[tuple[str, str, dict[str, str]]]:
    return [
        (entry.target, entry.result, log.details(entry.seq))
        for entry in log.entries(limit=50)
        if entry.actor == "ai.cloud"
    ]


def with_recorder(p: ClaudeCodeProvider, calls: list[CloudCall]) -> ClaudeCodeProvider:
    p.recorder = calls.append
    return p


async def test_a_one_shot_call_is_recorded_without_its_content(tmp_path: Path) -> None:
    log = audit()
    p = cli_provider(tmp_path)
    p.recorder = audit_recorder(log)
    request = make_request(SECRET_WORDS, metadata={"cloud_reason": "chat:local_unavailable"})

    await p.complete(request)

    ((target, result, details),) = cloud_rows(log)
    assert result == "ok" and details["reason"] == "chat:local_unavailable"
    assert details["model"] == "fake-model" and details["cost"] == "subscription"
    assert details["chars_in"] == str(len(SECRET_WORDS)) and details["chars_out"] == "11"
    assert details["input_units"] == "3" and details["output_units"] == "2"
    assert "fake-model" in target and "subscription" in target and "local_unavailable" in target
    everything = json.dumps([target, details])
    assert "Zimtschnecke" not in everything and "fertig" not in everything


@pytest.mark.parametrize(
    ("mode", "error", "result", "why"),
    [
        ("hang", ProviderTimeoutError, "failed", "timeout"),
        ("crash", ProviderError, "failed", "error"),
    ],
)
async def test_a_call_that_fails_is_recorded_too(
    tmp_path: Path, mode: str, error: type[Exception], result: str, why: str
) -> None:
    log = audit()
    p = cli_provider(tmp_path, {"FAKE_MODE": mode})
    if mode == "crash":
        script = tmp_path / "cli.py"
        script.write_text(
            script.read_text("utf-8").replace(
                'mode = os.environ.get("FAKE_MODE", "ok")', "sys.exit(3)"
            ),
            encoding="utf-8",
        )
    p.recorder = audit_recorder(log)
    await p.health()

    with pytest.raises(error):
        await p.complete(make_request(timeout_s=1.5))

    ((_, got, details),) = cloud_rows(log)
    assert (got, details["outcome"]) == (result, why)


async def test_a_cancelled_call_is_recorded_as_aborted(tmp_path: Path) -> None:
    calls: list[CloudCall] = []
    p = with_recorder(cli_provider(tmp_path, {"FAKE_MODE": "hang"}), calls)
    received: list[str] = []

    async def consume() -> None:
        async for chunk in p.stream(make_request(timeout_s=60)):
            received.append(chunk.delta)

    task = asyncio.create_task(consume())
    for _ in range(200):
        await asyncio.sleep(0.05)
        if received:
            break
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert [(c.outcome, c.chars_out) for c in calls] == [("cancelled", 4)]


async def test_parallel_calls_each_get_their_own_record(tmp_path: Path) -> None:
    log = audit()
    p = cli_provider(tmp_path)
    p.recorder = audit_recorder(log)

    await asyncio.gather(*(p.complete(make_request("x" * n, request_id=str(n))) for n in (1, 2, 3)))

    assert sorted(d["chars_in"] for _, _, d in cloud_rows(log)) == ["1", "2", "3"]
    assert log.verify_chain()


async def test_each_turn_of_the_warm_session_is_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[CloudCall] = []
    session, _ = session_tests._provider(tmp_path, tmp_path / "fake.jsonl", monkeypatch)
    session.recorder = calls.append
    session.cost = lambda: CostKind.SUBSCRIPTION
    try:
        for n in (1, 2):
            await session_tests._collect(
                session.stream(session_tests._request("Hallo", request_id=f"r{n}"))
            )
    finally:
        await session.close()

    assert [(c.outcome, c.model, c.cost) for c in calls] == [
        ("ok", "sonnet", CostKind.SUBSCRIPTION)
    ] * 2
    assert all(c.chars_in >= len("Hallo") and c.chars_out > 0 for c in calls)


async def test_extra_usage_ends_the_warm_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[CloudCall] = []
    session, _ = session_tests._provider(tmp_path, tmp_path / "fake.jsonl", monkeypatch)
    session.recorder = calls.append
    try:
        with pytest.raises(ProviderLimitedError):
            await session_tests._collect(session.stream(session_tests._request("OVERAGE")))
        running = session._session
        assert running is None or not running.alive  # an interrupt is only a request
    finally:
        await session.close()

    assert [(c.cost, c.outcome) for c in calls] == [(CostKind.EXTRA_USAGE, "limited")]


def test_a_record_that_cannot_be_written_does_not_cost_the_answer() -> None:
    def broken(_call: CloudCall) -> None:
        raise sqlite3.OperationalError("disk full")

    with recorded(broken, reason="chat", model="m", cost=CostKind.SUBSCRIPTION, chars_in=1) as call:
        call.outcome = "ok"


def test_records_are_forgotten_like_network_records() -> None:
    clock = Clock()
    log = audit(clock)
    with recorded(
        audit_recorder(log), reason="chat", model="m", cost=CostKind.SUBSCRIPTION, chars_in=1
    ) as call:
        call.outcome = "ok"
    log.append(actor="system", tool="x", action="y", target="", decision="allow", result="ok")
    log.verify_since_checkpoint()

    clock.now += timedelta(days=13)
    assert log.purge_expired(security_days=730, normal_days=14) == 0
    clock.now += timedelta(days=2)
    assert log.purge_expired(security_days=730, normal_days=14) == 1
    assert cloud_rows(log) == []
