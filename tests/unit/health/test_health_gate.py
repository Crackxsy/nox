"""The health gate, second round: component names, the system level, exact matching, the detail log.

`/health` needs no authentication. After the reasons became codes, three more ways remained for a
machine's own words to reach it or the log in full: a component's name (a plugin is named after its
folder, which anyone can choose), the system level's reason (the list of failing components), and
the detail log itself (a path kept whole apart from the user name). Every test here goes red when
its guard is taken away. All names, folders and texts are made up.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from nox.core import health_reasons
from nox.core.boot.greeting import greeting_text
from nox.core.bus import AsyncEventBus
from nox.core.events import E, Event, HealthChanged, HealthStatus
from nox.core.health import Check, HealthService
from nox.core.health_reasons import (
    is_public_component,
    is_reason_code,
    is_shown_component,
    mask_paths,
    note_detail,
    provider_reason_code,
)
from nox.core.logging import configure_logging, get_logger, shutdown_logging
from nox.core.statemgr import NoxStateManager
from nox.health.degraded import DegradedModeService
from tests.unit.fakes import record_health_details

#: Folder names a self-built plugin could have: a path, a line break, a sentence, far too long.
BAD_NAMES = (
    "plugin.C:\\Users\\example\\Unterlagen\\mein-plugin",
    "plugin.harmless\nlevel=critical injected",
    "plugin.Das Plugin von Beispielnutzer",
    "plugin." + "x" * 80,
    "../../etc/example",
)


def _ok(status: HealthStatus = HealthStatus.AVAILABLE, reason: str = "ok") -> Any:
    async def probe() -> tuple[HealthStatus, str]:
        return status, reason

    return probe


# ---- component names ----------------------------------------------------------------------------


async def test_a_component_name_outside_the_fixed_shape_never_reaches_health() -> None:
    bus = AsyncEventBus()
    events: list[Event] = []
    bus.subscribe(E.SYSTEM_HEALTH_CHANGED, events.append)
    bus.subscribe(E.HEALTH_REPORT, events.append)
    checks = [Check(name, _ok(HealthStatus.UNAVAILABLE, "plugin_failed")) for name in BAD_NAMES]
    service = HealthService(bus, checks=[Check("plugin.obs", _ok()), *checks])

    report = await service.run_once()

    shown = set(report.components)
    assert "plugin.obs" in shown  # a valid name stays as it is
    assert len(shown) == len(BAD_NAMES) + 1  # every placeholder is its own entry
    for name in shown:
        assert is_shown_component(name), name
        assert report.components[name].component == name
    published = " ".join(json.dumps(e.payload) for e in events) + report.model_dump_json()
    for leak in ("example", "Unterlagen", "injected", "\\n", "Beispielnutzer", "x" * 40, ".."):
        assert leak not in published, leak
    assert {"plugin.#1", "plugin.#2", "plugin.#3", "plugin.#4", "component.#1"} == shown - {
        "plugin.obs"
    }
    # The check keeps its own name inside Nox: it can still be removed by it.
    service.remove_check(BAD_NAMES[0])
    assert len(service.public()) == len(BAD_NAMES)


def test_the_name_shape() -> None:
    for good in ("system.disk", "ai.claude_code", "plugin.obs", "plugin.my-plugin", "voice"):
        assert is_public_component(good), good
    for bad in BAD_NAMES:
        assert not is_public_component(bad), bad


async def test_a_plugin_named_like_a_placeholder_cannot_take_its_place() -> None:
    # A self-built plugin picks the name a placeholder had before (`plugin.unnamed_1`) or tries the
    # placeholder's own shape: it may neither cover nor fake the withheld component's status.
    service = HealthService(
        AsyncEventBus(),
        checks=[
            Check(BAD_NAMES[0], _ok(HealthStatus.UNAVAILABLE, "plugin_failed")),
            Check("plugin.unnamed_1", _ok()),
            Check("plugin.#1", _ok()),
        ],
    )
    report = await service.run_once()
    shown = {name: entry.status for name, entry in report.components.items()}
    assert shown == {
        "plugin.#1": HealthStatus.UNAVAILABLE,  # the withheld one, still failing
        "plugin.unnamed_1": HealthStatus.AVAILABLE,  # a valid name stays as it is
        "plugin.#2": HealthStatus.AVAILABLE,  # the impostor gets a placeholder of its own
    }


async def test_two_checks_never_share_a_shown_name() -> None:
    service = HealthService(AsyncEventBus(), checks=[Check("plugin.notizen", _ok())])
    with pytest.raises(ValueError, match="duplicate"):
        service.add_check(Check("plugin.notizen", _ok(HealthStatus.UNAVAILABLE, "plugin_failed")))
    # Two folders whose names are both withheld: two placeholders, never one entry for both.
    service.add_check(Check("plugin.Ordner A", _ok(HealthStatus.UNAVAILABLE, "plugin_failed")))
    service.add_check(Check("plugin.Ordner B", _ok()))
    report = await service.run_once()
    assert set(report.components) == {"plugin.notizen", "plugin.#1", "plugin.#2"}
    assert report.components["plugin.#1"].status is HealthStatus.UNAVAILABLE


async def test_a_name_clash_shows_the_worse_status_and_is_logged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    errors: list[str] = []
    service = HealthService(
        AsyncEventBus(),
        checks=[
            Check("plugin.a", _ok()),
            Check("plugin.b", _ok(HealthStatus.UNAVAILABLE, "plugin_failed")),
        ],
    )
    # Force the clash `_public_name` prevents, to pin what `public()` does if it ever happens.
    service._public["plugin.b"] = "plugin.a"
    monkeypatch.setattr(service, "_log", _ErrorLog(errors))
    await service.run_once()
    shown = service.public()
    assert list(shown) == ["plugin.a"]
    assert shown["plugin.a"].status is HealthStatus.UNAVAILABLE
    assert "health.component_name_clash" in errors


class _ErrorLog:
    def __init__(self, into: list[str]) -> None:
        self._into = into

    def error(self, event: str, **_fields: Any) -> None:
        self._into.append(event)

    def info(self, event: str, **_fields: Any) -> None:
        pass


# ---- the system level ---------------------------------------------------------------------------


async def test_the_system_level_reports_a_code_not_the_failing_components(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    details = record_health_details(monkeypatch)
    bus = AsyncEventBus()
    state = NoxStateManager(bus)
    levels: list[dict[str, Any]] = []

    async def collect(event: Event) -> None:
        if event.payload.get("component") == "system.level":
            levels.append(dict(event.payload))

    bus.subscribe(E.SYSTEM_HEALTH_CHANGED, collect)
    service = DegradedModeService(
        bus, state, critical_components=frozenset({"system.disk", "memory.vault"})
    )
    service.start()
    for component in ("system.disk", "memory.vault"):
        payload = HealthChanged(
            component=component, status=HealthStatus.UNAVAILABLE, reason="disk_low"
        ).model_dump(mode="json")
        await bus.publish(Event(name=E.SYSTEM_HEALTH_CHANGED, payload=payload))
    await bus.publish(
        Event(
            name=E.SYSTEM_HEALTH_CHANGED,
            payload={"component": "system.disk", "status": "available", "reason": "ok"},
        )
    )
    await bus.publish(
        Event(
            name=E.SYSTEM_HEALTH_CHANGED,
            payload={"component": "memory.vault", "status": "available", "reason": "ok"},
        )
    )
    service.stop()

    assert [entry["reason"] for entry in levels] == ["critical_degraded", "ok"]
    assert all(is_reason_code(entry["reason"]) for entry in levels)
    # Which components failed is in the local log.
    assert "system.disk" in details.text()


# ---- exact matching -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("said", "code"),
    [
        ("session disconnected by the server", "provider_unavailable"),
        ("reconnecting later", "provider_unavailable"),
        ("bloginfo unavailable", "provider_unavailable"),
        ("connection refused", "unreachable"),
        ("httpx.ConnectError: [Errno 111]", "unreachable"),
        ("could not connect to the example host", "unreachable"),
        ("ReadTimeout: timed out", "unreachable"),
        ("Please run /login", "login_required"),
        ("login not verified (example)", "login_unverified"),
    ],
)
def test_a_provider_reason_matches_whole_words_only(said: str, code: str) -> None:
    assert provider_reason_code(HealthStatus.UNAVAILABLE, said) == code


_CHAIN = ["claude_code", "ollama"]


def _greeting(reason: str, language: str = "de") -> str:
    health = {
        "ai.claude_code": HealthChanged(
            component="ai.claude_code", status=HealthStatus.UNAVAILABLE, reason=reason
        ),
        "ai.ollama": HealthChanged(component="ai.ollama", status=HealthStatus.AVAILABLE),
    }
    return greeting_text(language, health, _CHAIN)


def test_an_unverified_login_is_not_called_expired() -> None:
    assert "Anmeldung ist abgelaufen" not in _greeting("login_unverified")
    assert "login has expired" not in _greeting("login_unverified", "en")
    assert "Anmeldung ist abgelaufen" in _greeting("login_required")


def test_the_greeting_advice_is_looked_up_by_the_exact_code() -> None:
    assert _greeting("unreachable").endswith("keine Verbindung zustande.")
    assert _greeting("probe_timeout").endswith("keine Verbindung zustande.")
    for unrelated in ("disk_low", "provider_unavailable", "plugin_login_helper", "detail_in_log"):
        assert _greeting(unrelated).endswith("das kann einfacher klingen."), unrelated


# ---- the detail log -----------------------------------------------------------------------------


def test_mask_paths_keeps_only_the_last_part() -> None:
    windows = "Permission denied: 'C:\\Users\\example\\Unterlagen\\Private Notizen\\vault.db'"
    assert mask_paths(windows) == "Permission denied: '[path]/vault.db'"
    posix = "No such file: /home/example/projekte/geheim/notes.txt, giving up"
    assert mask_paths(posix) == "No such file: [path]/notes.txt, giving up"
    share = "share \\\\nas\\daten\\archiv\\nox.log failed"
    assert mask_paths(share) == "share [path]/nox.log failed"
    assert mask_paths("~/Notizen/heute.md") == "[path]/heute.md"
    # Not paths: a URL, a fraction, a relative name, plain words.
    for kept in ("https://example.invalid/a/b", "3/4 done", "and/or", "vault.db", "no path"):
        assert mask_paths(kept) == kept


@pytest.fixture
def real_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The real logging setup with its filters, writing JSON to a file; a fresh detail memory."""
    monkeypatch.setattr(health_reasons, "_notes", health_reasons._DetailNotes())
    handlers = configure_logging(tmp_path, level="INFO", console=False)

    def records() -> list[dict[str, Any]]:
        for handler in handlers:
            handler.flush()
        text = (tmp_path / "nox.log").read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    yield records
    shutdown_logging()


def test_the_detail_log_holds_the_file_name_not_its_folders(real_log: Any) -> None:
    get_logger("nox.test").info("test.start")
    note_detail(
        "memory.vault",
        "vault_unreadable",
        "PermissionError: [Errno 13] 'C:\\Users\\example\\Unterlagen\\Kunden Akten\\vault.db' "
        "and /home/example/projekte/geheim/index.sqlite",
    )
    details = [r for r in real_log() if r.get("event") == "health.detail"]
    assert len(details) == 1
    text = details[0]["detail"]
    assert "vault.db" in text and "index.sqlite" in text and "PermissionError" in text
    for folder in ("Users", "example", "Unterlagen", "Kunden", "Akten", "projekte", "geheim"):
        assert folder not in text, folder


def test_a_detail_with_moving_numbers_is_logged_once_not_every_round(real_log: Any) -> None:
    for free in (812, 798, 777, 760):
        note_detail("system.disk", "disk_low", f"{free} MB free, warning below 1024 MB")
    for count in (3, 4, 5):
        note_detail("day", "reminders_failing", f"{count} reminder ticks failed in a row")
    logged = [r for r in real_log() if r.get("event") == "health.detail"]
    assert [(r["component"], r["reason"]) for r in logged] == [
        ("system.disk", "disk_low"),
        ("day", "reminders_failing"),
    ]


def test_the_same_code_with_new_words_waits_its_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    details = record_health_details(monkeypatch)
    now = [0.0]
    notes = health_reasons._DetailNotes(clock=lambda: now[0], repeat_s=600.0)
    notes.note("lan", "lan_failed", "bind failed")
    notes.note("lan", "lan_failed", "certificate expired")  # new words, too soon
    now[0] = 601.0
    notes.note("lan", "lan_failed", "certificate expired")  # new words, after the pause
    notes.note("lan", "lan_cert_check_failed", "certificate expired")  # a new code: at once
    assert [entry["detail"] for entry in details.entries] == [
        "bind failed",
        "certificate expired",
        "certificate expired",
    ]


async def test_a_failure_that_comes_back_after_recovery_is_logged_again(real_log: Any) -> None:
    answers = [
        (HealthStatus.UNAVAILABLE, "boom"),
        (HealthStatus.UNAVAILABLE, "boom"),
        (HealthStatus.AVAILABLE, "ok"),
        (HealthStatus.UNAVAILABLE, "boom"),
    ]

    async def probe() -> tuple[HealthStatus, str]:
        return answers.pop(0)

    service = HealthService(AsyncEventBus(), checks=[Check("example", probe)])
    for _ in range(4):
        await service.run_once()
    logged = [r for r in real_log() if r.get("event") == "health.detail"]
    assert [r["detail"] for r in logged] == ["boom", "boom"]
