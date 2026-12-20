"""Secrets and PIN: naming, in-memory/keyring stores, values never logged, lockout after 5
failures."""

from __future__ import annotations

import json
from typing import Any

import pytest
import structlog

import nox.security.secrets as secrets_mod
from nox.security.audit import SqliteAuditLog
from nox.security.secrets import (
    PIN_SECRET_NAME,
    InMemorySecretStore,
    KeyringSecretStore,
    PinManager,
    SecretNameError,
)

from .conftest import MutableClock

SECRET = "sk-live-VERY-SECRET-VALUE-0123456789"


class RecordingLogger:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def __getattr__(self, level: str) -> Any:
        def _log(*args: Any, **kwargs: Any) -> None:
            self.calls.append((level, args, kwargs))

        return _log

    def dump(self) -> str:
        return json.dumps(self.calls, default=str)


class FakeKeyring:
    def __init__(self) -> None:
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.store[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        if (service, username) not in self.store:
            raise _PasswordDeleteError()
        del self.store[(service, username)]


class _PasswordDeleteError(Exception):
    pass


_PasswordDeleteError.__name__ = "PasswordDeleteError"


def test_in_memory_store_roundtrip_and_name_validation() -> None:
    store = InMemorySecretStore()
    store.set("nox/twitch/oauth_token", SECRET)
    assert store.get("nox/twitch/oauth_token") == SECRET
    store.delete("nox/twitch/oauth_token")
    assert store.get("nox/twitch/oauth_token") is None
    store.delete("nox/twitch/oauth_token")  # idempotent
    for bad in ("twitch/token", "nox/twitch", "NOX/twitch/token", "nox/twitch/to ken", ""):
        with pytest.raises(SecretNameError):
            store.set(bad, "x")
    assert SECRET not in repr(store)


def test_keyring_store_uses_service_nox_and_full_name_as_username() -> None:
    kr = FakeKeyring()
    store = KeyringSecretStore(backend=kr)
    store.set("nox/telegram/bot_token", SECRET)
    assert kr.store == {("nox", "nox/telegram/bot_token"): SECRET}
    assert store.get("nox/telegram/bot_token") == SECRET
    store.delete("nox/telegram/bot_token")
    store.delete("nox/telegram/bot_token")  # missing -> PasswordDeleteError swallowed
    assert store.get("nox/telegram/bot_token") is None
    assert SECRET not in repr(store)


def test_secret_values_never_appear_in_logs(
    monkeypatch: pytest.MonkeyPatch, audit: SqliteAuditLog
) -> None:
    rec = RecordingLogger()
    monkeypatch.setattr(secrets_mod, "log", rec)
    kr = FakeKeyring()
    with structlog.testing.capture_logs() as captured:
        store = KeyringSecretStore(backend=kr)
        store.set("nox/openai/api_key", SECRET)
        store.get("nox/openai/api_key")
        store.delete("nox/openai/api_key")
        pin = PinManager(InMemorySecretStore(), audit=audit, prefer_argon2=False)
        pin.set_pin("987654")
        pin.verify_pin("987654")
        pin.verify_pin("0000")
    assert rec.calls, "logger was used"
    assert SECRET not in rec.dump() and "987654" not in rec.dump() and "0000" not in rec.dump()
    assert SECRET not in json.dumps(captured, default=str) and "987654" not in json.dumps(
        captured, default=str
    )
    # Exclude the hash-chain fields: GENESIS_HASH ("0" * 64) trivially contains "0000" and is
    # unrelated to secret leakage - the actual leak surface is the semantic fields below.
    entry_dumps = [
        {k: v for k, v in e.model_dump().items() if k not in ("hash", "prev_hash")}
        for e in audit.entries()
    ]
    audit_dump = json.dumps(entry_dumps, default=str)
    audit_dump += json.dumps([audit.details(e.seq) for e in audit.entries()])
    assert "987654" not in audit_dump and "0000" not in audit_dump


def test_pin_set_verify_and_lockout(clock: MutableClock, audit: SqliteAuditLog) -> None:
    pin = PinManager(InMemorySecretStore(), audit=audit, clock=clock, prefer_argon2=False)
    assert not pin.is_set()
    assert pin.verify_pin("123456").reason == "no PIN set"
    with pytest.raises(ValueError):
        pin.set_pin("12")
    pin.set_pin("123456")
    assert pin.is_set() and pin.algorithm == "pbkdf2_sha256"
    assert pin.verify_pin("123456").ok
    for i in range(4):
        status = pin.verify_pin("0000")
        assert not status.ok and not status.locked and status.remaining_attempts == 4 - i
    status = pin.verify_pin("0000")
    assert status.locked and status.remaining_attempts == 0 and status.locked_until is not None
    assert not pin.verify_pin("123456").ok and pin.is_locked()  # right PIN is refused while locked
    clock.advance(15 * 60 - 1)
    assert pin.is_locked()
    clock.advance(2)
    assert not pin.is_locked() and pin.verify_pin("123456").ok
    actions = [e.action for e in audit.entries() if e.actor == "user"]
    assert "pin.lockout" in actions and actions.count("pin.verify") >= 6


def test_pin_hash_format_and_argon2_fallback_report() -> None:
    store = InMemorySecretStore()
    pin = PinManager(store, prefer_argon2=False)
    pin.set_pin("471100")
    stored = store.get(PIN_SECRET_NAME)
    assert stored is not None
    # Salt and digest are random hex: a four-digit PIN shows up in them by chance about once in
    # 700 runs, so the PIN is looked for as a field of its own, not as a substring of the text.
    scheme, iterations, salt_hex, digest_hex = stored.split("$")
    assert (scheme, iterations) == ("pbkdf2_sha256", "600000")
    assert "471100" not in (scheme, iterations, salt_hex, digest_hex)
    assert (len(salt_hex), len(digest_hex)) == (32, 64)  # 16 and 32 bytes, far longer than any PIN
    auto = PinManager(store)
    assert auto.verify_pin("471100").ok  # verifies pbkdf2 regardless of argon2 presence
    assert auto.algorithm in ("argon2id", "pbkdf2_sha256")
    if auto.algorithm == "argon2id":
        auto.set_pin("471100")
        assert (store.get(PIN_SECRET_NAME) or "").startswith("argon2id$")
        assert auto.verify_pin("471100").ok and not auto.verify_pin("471200").ok
    store.set(PIN_SECRET_NAME, "argon2id$garbage")
    assert not PinManager(store, prefer_argon2=False).verify_pin("471100").ok
    store.set(PIN_SECRET_NAME, "pbkdf2_sha256$broken")
    assert not PinManager(store, prefer_argon2=False).verify_pin("471100").ok
    pin.clear_pin()
    assert not pin.is_set()


def test_a_weaker_pin_hash_is_upgraded_when_the_pin_is_entered_correctly(
    audit: SqliteAuditLog,
) -> None:
    """A PIN set on a start without Argon2id keeps working, and is moved to Argon2id the next
    time it is entered correctly - the only moment the PIN itself is at hand."""
    store = InMemorySecretStore()
    PinManager(store, prefer_argon2=False).set_pin("471100")
    pin = PinManager(store, audit=audit)
    assert pin.algorithm == "argon2id"

    assert not pin.verify_pin("0000").ok
    assert (store.get(PIN_SECRET_NAME) or "").startswith("pbkdf2_sha256$")  # wrong PIN: untouched

    assert pin.verify_pin("471100").ok
    assert (store.get(PIN_SECRET_NAME) or "").startswith("argon2id$")
    assert pin.verify_pin("471100").ok and not pin.verify_pin("471200").ok
    assert any(entry.action == "pin.rehash" for entry in audit.entries())
