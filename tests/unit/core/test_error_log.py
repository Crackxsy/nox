"""What went wrong stays readable after a restart: a small error log of codes, never of content."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from nox.core.error_log import MAX_BYTES, recent_errors
from nox.core.logging import configure_logging, get_logger, shutdown_logging
from nox.ipc.roles import DEVICE_ROLE, UI_ROLES


@pytest.fixture(autouse=True)
def _restore_logging() -> Iterator[None]:
    yield
    shutdown_logging()


def test_errors_are_there_after_a_restart_and_nothing_else_is(tmp_path: Path) -> None:
    configure_logging(tmp_path, console=False, filename="core.log")
    log = get_logger("nox.example")
    log.info("example.fine")
    log.warning("example.odd")
    log.error("example.broke", error="ValueError: Alex said something private", note="Alex")
    shutdown_logging()

    found = recent_errors(tmp_path)

    assert [(e.event, e.error_type, e.level) for e in found] == [
        ("example.broke", "ValueError", "error")
    ]
    assert found[0].source == "nox.example" and found[0].ts
    assert "Alex" not in json.dumps([e.__dict__ for e in found])


def test_a_sentence_or_a_name_is_not_passed_on(tmp_path: Path) -> None:
    configure_logging(tmp_path, console=False, filename="core.log")
    get_logger("nox.example").error("Alex could not be reached", error="Alex")
    shutdown_logging()
    [entry] = recent_errors(tmp_path)
    assert entry.event == "" and entry.error_type == ""


def test_an_overlong_name_is_dropped_whole(tmp_path: Path) -> None:
    configure_logging(tmp_path, console=False, filename="core.log")
    get_logger("nox.example").error("example." + "a" * 120 + " Alex")
    shutdown_logging()
    [entry] = recent_errors(tmp_path)
    assert entry.event == ""


def test_the_newest_come_first_and_the_buffer_stays_small(tmp_path: Path) -> None:
    configure_logging(tmp_path, console=False, filename="core.log")
    log = get_logger("nox.example")
    for number in range(3000):
        log.error("example.again", pad="x" * 100, number=number)
    log.error("example.last")
    shutdown_logging()

    files = list(tmp_path.glob("*.errors.log*"))
    assert 0 < sum(f.stat().st_size for f in files) <= 2 * MAX_BYTES
    found = recent_errors(tmp_path, limit=5)
    assert len(found) == 5 and found[0].event == "example.last"


def test_damaged_lines_and_a_missing_folder_are_no_error(tmp_path: Path) -> None:
    (tmp_path / "core.errors.log").write_bytes(b"\x00\x00{half\n[1]\n\xff\xfe\n")
    assert recent_errors(tmp_path) == []
    assert recent_errors(tmp_path / "missing") == []


async def test_the_dashboard_can_ask_for_them(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from nox.ipc.dispatch import ROLE_ALLOWLIST
    from nox.proactive.dashboard import HealthErrorsRequest, make_health_errors_handler

    configure_logging(tmp_path, console=False, filename="core.log")
    get_logger("nox.example").error("example.broke")
    shutdown_logging()

    handler = make_health_errors_handler(tmp_path)
    result = await handler(SimpleNamespace(role="dashboard"), HealthErrorsRequest())  # type: ignore[arg-type]
    assert [e["event"] for e in result["entries"]] == ["example.broke"]
    assert "health.errors" in ROLE_ALLOWLIST["dashboard"]
    assert DEVICE_ROLE in UI_ROLES  # a box without a screen is read from a paired device
