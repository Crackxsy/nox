"""Where the PIN is asked for, it stays asked for: a consent stored from a conversation, a changed
secret store and a clock set forward do not get past it."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nox.core.config import NoxConfig
from nox.data.db import Database
from nox.hands.consent_tools import register_consent_tools
from nox.hands.consents import ConsentRepository
from nox.security.audit import SqliteAuditLog
from nox.security.gate import PinRequiredError, SecurityChangeGate
from nox.security.pin_attempts import SqlitePinAttemptStore
from nox.security.secrets import PIN_SECRET_NAME, InMemorySecretStore, PinManager
from nox.security.service import SecurityContext
from nox.tools.registry import ToolRegistry

from ..fakes import MonotonicClock, MutableClock
from .conftest import PROFILES_DIR

PIN = "first-111"
WRONG = "wrong-000"
GRANT = {"context": "lesson:math", "who": "class 10b", "wording": "recording ok"}
LOCKOUT_S = 15 * 60


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "nox.db")
    database.migrate()
    yield database
    database.close()


def _attempts(db: Database) -> SqlitePinAttemptStore:
    return SqlitePinAttemptStore(db.connection, lock=db.lock)


def _pin(store: InMemorySecretStore, db: Database, **kwargs: Any) -> PinManager:
    """A manager as a start of Nox builds it: its own object, the database kept."""
    return PinManager(store, attempts=_attempts(db), prefer_argon2=False, **kwargs)


def _tool(consents: ConsentRepository, gate: SecurityChangeGate) -> Callable[..., Any]:
    registry = ToolRegistry()
    register_consent_tools(registry, consents, gate)
    spec = registry.get("consent.grant")
    assert spec is not None
    return spec.handler


# ---- consent from a conversation -----------------------------------------------------------------


async def test_with_a_pin_a_conversation_cannot_store_a_consent(
    db: Database, audit: SqliteAuditLog
) -> None:
    pin = _pin(InMemorySecretStore(), db)
    pin.set_pin(PIN)
    consents = ConsentRepository(db)
    grant = _tool(consents, SecurityChangeGate(pin, required=True, audit=audit))

    result = await grant(dict(GRANT))

    assert result["ok"] is False and result["error"] == "consent.pin_required"
    assert "dashboard" in result["message"]
    assert not consents.has_consent("lesson:math") and consents.list_active() == []
    assert any(e.action == "consent.grant" and e.decision == "deny" for e in audit.entries())


async def test_a_pin_in_the_arguments_does_not_open_the_tool(db: Database) -> None:
    pin = _pin(InMemorySecretStore(), db)
    pin.set_pin(PIN)
    consents = ConsentRepository(db)
    grant = _tool(consents, SecurityChangeGate(pin, required=True))

    result = await grant({**GRANT, "pin": PIN})

    assert result["ok"] is False and consents.list_active() == []


async def test_consents_asked_for_at_the_same_time_are_all_refused(db: Database) -> None:
    pin = _pin(InMemorySecretStore(), db)
    pin.set_pin(PIN)
    consents = ConsentRepository(db)
    grant = _tool(consents, SecurityChangeGate(pin, required=True))

    results = await asyncio.gather(*(grant(dict(GRANT)) for _ in range(10)))

    assert [r["ok"] for r in results] == [False] * 10 and consents.list_active() == []


@pytest.mark.parametrize(("with_pin", "required"), [(False, True), (True, False)])
async def test_where_the_dashboard_asks_for_no_pin_the_tool_stores(
    db: Database, with_pin: bool, required: bool
) -> None:
    pin = _pin(InMemorySecretStore(), db)
    if with_pin:
        pin.set_pin(PIN)
    consents = ConsentRepository(db)
    grant = _tool(consents, SecurityChangeGate(pin, required=required))

    result = await grant(dict(GRANT))

    assert result["ok"] is True and consents.has_consent("lesson:math")


def test_the_installed_tool_is_wired_to_the_pin_gate(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nox.hands import install
    from nox.sandbox import SandboxUnavailable

    def no_sandbox(**_kwargs: Any) -> Any:
        raise SandboxUnavailable("not in this test")

    monkeypatch.setattr(install, "make_sandbox", no_sandbox)
    monkeypatch.setattr(install, "resolve_all", lambda *_args: [])
    pin = _pin(InMemorySecretStore(), db)
    pin.set_pin(PIN)
    registry = ToolRegistry()
    core = SimpleNamespace(
        config=NoxConfig(),
        tool_registry=registry,
        security=SimpleNamespace(
            gate=SecurityChangeGate(pin, required=True),
            privacy=None,
            killswitch=SimpleNamespace(register_stop_hook=lambda *_args: None),
        ),
        db=db,
        registry=None,
        bus=None,
    )

    install.install(core)  # type: ignore[arg-type]
    spec = registry.get("consent.grant")
    assert spec is not None
    result = asyncio.run(spec.handler(dict(GRANT)))

    assert result["error"] == "consent.pin_required"


# ---- another secret store ------------------------------------------------------------------------


def test_another_secret_store_does_not_look_like_no_pin(db: Database) -> None:
    first, second = InMemorySecretStore(), InMemorySecretStore()
    _pin(first, db).set_pin(PIN)

    pin = _pin(second, db)
    gate = SecurityChangeGate(pin, required=True)

    assert pin.is_set() and gate.is_required()
    assert not pin.is_proven() and not gate.has_pin()
    status = pin.verify_pin(PIN)
    assert not status.ok and "secret_store" in status.reason and "pin reset" in status.reason
    with pytest.raises(PinRequiredError):
        asyncio.run(gate.require(PIN, action="privacy.set", by="dashboard"))


def test_going_back_to_the_store_opens_it_again(db: Database) -> None:
    first = InMemorySecretStore()
    _pin(first, db).set_pin(PIN)
    assert _pin(InMemorySecretStore(), db).is_set()

    assert _pin(first, db).verify_pin(PIN).ok


def test_a_pin_from_an_earlier_version_is_remembered_from_the_first_start(db: Database) -> None:
    earlier = InMemorySecretStore()
    PinManager(earlier, prefer_argon2=False).set_pin(PIN)
    stored = earlier.get(PIN_SECRET_NAME)
    assert stored is not None
    first = InMemorySecretStore()
    first.set(PIN_SECRET_NAME, stored)  # a hash in the store, nothing about it in the database

    _pin(first, db)

    assert _pin(InMemorySecretStore(), db).is_set()


def test_a_removed_pin_is_gone_in_every_store(db: Database) -> None:
    first = InMemorySecretStore()
    pin = _pin(first, db)
    pin.set_pin(PIN)
    pin.clear_pin()

    assert not _pin(first, db).is_set()
    assert not _pin(InMemorySecretStore(), db).is_set()


def test_a_fresh_install_has_no_pin(db: Database) -> None:
    pin = _pin(InMemorySecretStore(), db)

    assert not pin.is_set() and pin.verify_pin(PIN).reason == "no PIN set"


def test_a_removal_that_fails_keeps_the_pin_remembered(db: Database) -> None:
    class Stuck(InMemorySecretStore):
        def delete(self, name: str) -> None:
            raise RuntimeError("cannot delete")

    pin = _pin(Stuck(), db)
    pin.set_pin(PIN)
    with pytest.raises(RuntimeError):
        pin.clear_pin()

    assert _pin(InMemorySecretStore(), db).is_set()


def test_a_look_during_a_removal_leaves_nothing_behind(db: Database) -> None:
    class Slow(InMemorySecretStore):
        def get(self, name: str) -> str | None:
            value = super().get(name)
            time.sleep(0.05)
            return value

    store = Slow()
    pin = _pin(store, db)
    pin.set_pin(PIN)
    looking = threading.Thread(target=pin.is_set)
    looking.start()
    time.sleep(0.01)
    pin.clear_pin()
    looking.join(30)

    assert not _pin(InMemorySecretStore(), db).is_set()


def test_the_core_keeps_asking_after_the_store_changed(
    build_security: Callable[..., SecurityContext],
) -> None:
    config = NoxConfig()
    first = build_security(config, profiles_dir=PROFILES_DIR, secret_store=InMemorySecretStore())
    first.pin.set_pin(PIN)

    second = build_security(config, profiles_dir=PROFILES_DIR, secret_store=InMemorySecretStore())

    assert second.gate.is_required() and not second.gate.has_pin()


# ---- a clock set forward -------------------------------------------------------------------------


def _locked_out(
    db: Database, clock: MutableClock, running: MonotonicClock
) -> tuple[PinManager, InMemorySecretStore]:
    store = InMemorySecretStore()
    pin = _pin(store, db, clock=clock, monotonic_clock=running)
    pin.set_pin(PIN)
    for _ in range(5):
        pin.verify_pin(WRONG)
    return pin, store


def test_a_clock_set_forward_does_not_end_the_lockout(db: Database, clock: MutableClock) -> None:
    running = MonotonicClock()
    pin, _ = _locked_out(db, clock, running)

    clock.advance(24 * 3600)
    status = pin.verify_pin(PIN)

    assert not status.ok and status.locked and pin.is_locked()
    assert status.locked_until is not None and status.locked_until > clock.now


def test_the_lockout_ends_once_the_time_has_really_passed(
    db: Database, clock: MutableClock
) -> None:
    running = MonotonicClock()
    pin, _ = _locked_out(db, clock, running)
    clock.advance(LOCKOUT_S + 1)
    running.advance(LOCKOUT_S - 1)
    assert pin.is_locked()

    running.advance(2)

    assert pin.verify_pin(PIN).ok


def test_a_restart_of_nox_does_not_help_a_clock_set_forward(
    db: Database, clock: MutableClock
) -> None:
    running = MonotonicClock()
    _, store = _locked_out(db, clock, running)
    clock.advance(24 * 3600)
    running.advance(5)

    again = _pin(store, db, clock=clock, monotonic_clock=running)

    assert again.verify_pin(PIN).locked


@pytest.mark.parametrize(
    ("waited", "uptime", "locked"),
    [
        (60, 20.0, True),
        (LOCKOUT_S + 1, 20.0, True),  # the date alone proves nothing: it may have been set
        (60, float(LOCKOUT_S), True),  # nor does the running time end it before the date does
        (LOCKOUT_S + 1, float(LOCKOUT_S), False),
    ],
)
def test_after_a_restart_of_the_computer_a_lockout_needs_date_and_running_time(
    db: Database, clock: MutableClock, waited: int, uptime: float, locked: bool
) -> None:
    """The running time starts again then; a lockout never takes more than one of its lengths."""
    _, store = _locked_out(db, clock, MonotonicClock(5000.0))
    clock.advance(waited)

    again = _pin(store, db, clock=clock, monotonic_clock=MonotonicClock(uptime))

    assert again.is_locked() is locked


def test_guesses_at_the_same_time_after_a_clock_change_are_all_refused(
    db: Database, clock: MutableClock
) -> None:
    pin, _ = _locked_out(db, clock, MonotonicClock())
    clock.advance(24 * 3600)
    results: list[bool] = []
    threads = [
        threading.Thread(target=lambda: results.append(pin.verify_pin(PIN).locked))
        for _ in range(12)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)

    assert results == [True] * 12


def test_the_core_measures_the_lockout_in_running_time(
    build_security: Callable[..., SecurityContext], monkeypatch: pytest.MonkeyPatch
) -> None:
    running = MonotonicClock()
    monkeypatch.setattr("nox.security.secrets.monotonic", running)
    pin = build_security(
        NoxConfig(), profiles_dir=PROFILES_DIR, secret_store=InMemorySecretStore()
    ).pin
    pin.set_pin(PIN)
    for _ in range(5):
        pin.verify_pin(WRONG)
    assert pin._monotonic is running  # noqa: SLF001 - no injected clock: the running time counts
