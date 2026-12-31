"""The secret store and the PIN.

Secret names are `nox/<component>/<key>`; the keyring service is "nox" and the entry's user name
is the full secret name. Values are never logged, never shown in a repr and never audited.

The PIN is stored as an Argon2id hash when `argon2-cffi` is installed, and as PBKDF2-HMAC-SHA256
with 600k iterations otherwise. Which one is in use is reported by `algorithm` and logged at
startup: a silent downgrade to the weaker scheme would be exactly the kind of invisible
availability lie the project forbids.

Five failed attempts lock the PIN for fifteen minutes, and the counter is **persisted**. It used
to live in process memory only, so restarting the core - which the supervisor will do on request -
reset it and made the PIN brute-forceable one restart at a time. Verification itself is
deliberately slow, so `verify_pin_async` runs it in a thread; only a synchronous caller, a CLI or
a test, should use `verify_pin` directly.

Two things are not taken at their word. That a PIN exists is also noted next to the counter, so a
secret store without the PIN in it (another `security.secret_store`, an emptied keyring) counts as
"set and unverifiable", not as "no PIN"; `nox pin reset` is the way out. And a lockout ends only
when both the date and the running time of the computer say it has passed.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import importlib
import os
import secrets as _secrets
import sqlite3
import sys
import tempfile
import threading
import unicodedata
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from time import monotonic
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from nox.security._logging import get_logger
from nox.security.audit_sink import SafeAuditLog
from nox.security.model import AuditLog, SecretStore
from nox.security.pin_attempts import InMemoryPinAttemptStore, PinAttemptState, PinAttemptStore
from nox.security.secret_names import SECRET_NAME_RE as SECRET_NAME_RE  # re-exported
from nox.security.secret_names import SecretNameError as SecretNameError  # re-exported
from nox.security.secret_names import (
    SecretStoreError,
    SecretStoreUnavailableError,
    validate_name,
)

log = get_logger(__name__)

KEYRING_SERVICE = "nox"
PIN_SECRET_NAME = "nox/security/pin"  # noqa: S105 - keyring entry name, not a value
PBKDF2_ITERATIONS = 600_000
Clock = Callable[[], datetime]
_PIN_NOT_IN_STORE = (
    "the PIN was set, but the secret store in use does not have it (check "
    "security.secret_store, or run nox pin reset)"
)

#: PINs that lead the lists of leaked ones and follow no rule `_is_trivial` can see.
_COMMON_PINS = frozenset(
    (
        "000001 010203 100000 100200 101010 102030 112211 121314 123000 123654 123789 131313 "
        "142536 142857 147147 147258 147852 159357 159753 200000 222333 258258 258369 321654 "
        "456123 456456 456789 520520 741852 753951 789123 789456 789654 789789 852456 951753 "
        "963852 963963 111222 1q2w3e 1qaz2wsx qwerty qwertz qwertzuiop asdfgh password "
        "password1 passwort passwort1 iloveyou letmein hallo123 abc123"
    ).split()
)


class TrivialPinError(ValueError):
    """The new PIN is one of those tried first."""


def _is_trivial(pin: str) -> bool:
    """One repeated character or short group (`000000`, `123123`), a straight run (`654321`), a
    doubled or mirrored run (`112233`, `123321`), or a well-known one."""
    text = unicodedata.normalize("NFKC", pin).strip().casefold()
    if text in _COMMON_PINS:
        return True
    return (
        any(text == (text[:size] * len(text))[: len(text)] for size in (1, 2, 3))
        or _is_run(text)
        or (len(text) % 2 == 0 and text[::2] == text[1::2] and _is_run(text[::2]))
        or (len(text) % 2 == 0 and text == text[::-1] and _is_run(text[: len(text) // 2]))
    )


def _is_run(text: str) -> bool:
    """Each character one after the other, up or down; digits go on from 9 to 0."""
    if len(text) < 3:
        return False
    modulus = 10 if text.isdecimal() else 0x110000
    steps = {(ord(b) - ord(a)) % modulus for a, b in pairwise(text)}
    return steps in ({1}, {modulus - 1})


class InMemorySecretStore:
    """Test/dev backend. Holds values only in process memory."""

    backend = "memory"

    def __init__(self) -> None:
        self._values: dict[str, str] = {}

    def get(self, name: str) -> str | None:
        return self._values.get(validate_name(name))

    def set(self, name: str, value: str) -> None:
        self._values[validate_name(name)] = value

    def delete(self, name: str) -> None:
        self._values.pop(validate_name(name), None)

    def names(self) -> list[str]:
        return sorted(self._values)

    def __repr__(self) -> str:
        return f"InMemorySecretStore(count={len(self._values)})"


class KeyringSecretStore:
    """Windows Credential Manager (or the platform keyring) via `keyring`."""

    backend = "keyring"

    def __init__(self, service: str = KEYRING_SERVICE, backend: Any | None = None) -> None:
        self._service = service
        self._keyring = backend if backend is not None else importlib.import_module("keyring")

    # Backend errors (a locked collection, a lost D-Bus session, an init failure) become
    # `SecretStoreUnavailableError`, so callers handle one exception type - and `PinManager` treats
    # it as "set and unverifiable" rather than letting it escape as a crash.

    def get(self, name: str) -> str | None:
        validate_name(name)
        try:
            value = self._keyring.get_password(self._service, name)
        except Exception as exc:  # noqa: BLE001 - every backend raises its own types
            raise SecretStoreUnavailableError(f"OS keyring: {type(exc).__name__}") from exc
        return None if value is None else str(value)

    def set(self, name: str, value: str) -> None:
        validate_name(name)
        try:
            self._keyring.set_password(self._service, name, value)
        except Exception as exc:  # noqa: BLE001
            raise SecretStoreUnavailableError(f"OS keyring: {type(exc).__name__}") from exc
        log.debug("secrets.set", name=name)

    def delete(self, name: str) -> None:
        validate_name(name)
        try:
            self._keyring.delete_password(self._service, name)
        except Exception as exc:  # noqa: BLE001 - keyring raises backend-specific errors for "not found"
            if type(exc).__name__ != "PasswordDeleteError":
                raise SecretStoreUnavailableError(f"OS keyring: {type(exc).__name__}") from exc
        log.debug("secrets.deleted", name=name)

    def __repr__(self) -> str:
        return f"KeyringSecretStore(service={self._service!r})"


# ---- choosing a store ----------------------------------------------------------------------------

SecretBackend = Literal["auto", "keyring", "file"]

#: Which store this installation chose the first time. Read on every later start, so a keyring
#: that is missing one day (a service started before login, a broken D-Bus) is reported instead of
#: being silently replaced by an empty file - which would make the PIN look unset.
BACKEND_MARKER = "secret_backend"


class UnavailableSecretStore:
    """Stands in for a store that this installation uses but cannot reach right now.

    Every call raises `SecretStoreUnavailableError`. `PinManager` treats that as "a PIN is set
    and cannot be verified", so nothing that needs the PIN goes through.
    """

    backend = "unavailable"

    def __init__(self, reason: str) -> None:
        self.reason = reason

    def get(self, name: str) -> str | None:
        raise SecretStoreUnavailableError(self.reason)

    def set(self, name: str, value: str) -> None:
        raise SecretStoreUnavailableError(self.reason)

    def delete(self, name: str) -> None:
        raise SecretStoreUnavailableError(self.reason)

    def __repr__(self) -> str:
        return f"UnavailableSecretStore(reason={self.reason!r})"


def keyring_usable(module: Any | None = None) -> bool:
    """Whether the platform keyring can actually hold a secret.

    `keyring` always returns *a* backend. Without a desktop session on Linux it is the `fail`
    backend (priority 0), or a chainer with nothing in it; both refuse every call.
    """
    try:
        kr = module if module is not None else importlib.import_module("keyring")
        backend = kr.get_keyring()
    except Exception:  # noqa: BLE001 - an unimportable or broken keyring is simply not usable
        return False
    if getattr(backend, "priority", 1) <= 0:
        return False
    chained = getattr(backend, "backends", None)
    return not (chained is not None and len(chained) == 0)


def _read_marker(home: Path) -> str | None:
    try:
        value = (home / BACKEND_MARKER).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value if value in ("keyring", "file") else None


def _write_marker(home: Path, backend: str) -> None:
    """Atomically, so a crash can never leave a half-written choice behind."""
    try:
        home.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, tmp = tempfile.mkstemp(dir=home, prefix=f".{BACKEND_MARKER}-", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(backend + "\n")
        os.replace(tmp, home / BACKEND_MARKER)
    except OSError as exc:  # a read-only home is reported by the store itself on first use
        log.warning("secrets.marker_write_failed", error=type(exc).__name__)


def _first_choice(base: Path) -> str:
    """The store a fresh installation starts with.

    Windows and macOS always have a keyring for an interactive user, so they never choose the
    file on their own: a keyring that is unreachable at that one moment must surface as
    "unavailable", not become a permanent downgrade. Elsewhere the file is chosen only where no
    keyring works (a headless Raspberry Pi) or where a secrets file is already in place.
    """
    if sys.platform in ("win32", "darwin"):
        return "keyring"
    from nox.security.file_secrets import SECRETS_FILENAME  # noqa: PLC0415

    if (base / SECRETS_FILENAME).exists():
        return "file"
    return "keyring" if keyring_usable() else "file"


def resolve_secret_backend(
    backend: SecretBackend = "auto", *, home: Path | None = None, record: bool = True
) -> str:
    """`keyring`, `file` or `unavailable` - the store this process must use, without opening it.

    `keyring`/`file` in the configuration force one. `auto` keeps whatever this installation
    chose before; on first use it applies `_first_choice`. `record=False` is for commands that
    only look (`nox where`): they report the choice but never make it.
    """
    from nox.paths import nox_home  # noqa: PLC0415 - nox.paths is import-light, this module is not

    base = home if home is not None else nox_home()
    marker = _read_marker(base)
    if backend != "auto":
        chosen: str = backend
        if marker is not None and marker != chosen:
            # A forced switch does not move anything: the other store keeps its secrets and the
            # PIN, which will look unset here. Say so where it is noticed - in the log and `where`.
            log.warning("secrets.backend_switched", recorded=marker, configured=chosen)
    elif marker is not None:
        chosen = marker
    else:
        chosen = _first_choice(base)
    if record and marker != chosen and (chosen == "file" or keyring_usable()):
        _write_marker(base, chosen)
    if chosen == "keyring" and not keyring_usable():
        return "unavailable"
    return chosen


def recorded_secret_backend(home: Path | None = None) -> str | None:
    """The store this installation recorded, or None before its first use."""
    from nox.paths import nox_home  # noqa: PLC0415

    return _read_marker(home if home is not None else nox_home())


def open_secret_store(backend: SecretBackend = "auto", *, home: Path | None = None) -> SecretStore:
    """The store every process uses, so the core, the CLI and the wizard agree on one place.

    Callers pass the configured `security.secret_store`; `open_configured_secret_store` does
    that for a process that has not loaded the configuration itself.
    """
    from nox.paths import nox_home  # noqa: PLC0415

    base = home if home is not None else nox_home()
    chosen = resolve_secret_backend(backend, home=base)
    if chosen == "unavailable":
        log.error("secrets.backend_unavailable", backend="keyring")
        return UnavailableSecretStore(
            "this installation keeps its secrets in the OS keyring, which is not available "
            "right now (no desktop session, or D-Bus/Secret Service missing)"
        )
    if chosen == "keyring":
        log.info("secrets.backend", backend="keyring")
        return KeyringSecretStore()
    from nox.security.file_secrets import FileSecretStore  # noqa: PLC0415

    log.info("secrets.backend", backend="file")
    return FileSecretStore(base)


def open_configured_secret_store() -> SecretStore:
    """`open_secret_store` with the backend from the user's configuration (CLI, wizard)."""
    from nox.core.config import load_config  # noqa: PLC0415 - heavy, and only this path needs it
    from nox.paths import resolve_config_paths  # noqa: PLC0415

    defaults, user = resolve_config_paths()
    return open_secret_store(load_config(defaults, user).security.secret_store)


# ---- PIN -----------------------------------------------------------------------------------------


class PinStatus(BaseModel):
    model_config = ConfigDict(frozen=True)
    ok: bool
    locked: bool = False
    locked_until: datetime | None = None
    remaining_attempts: int = 0
    reason: str = ""
    #: A PIN was set, but the secret store in use does not have it: no entry can be right.
    not_in_store: bool = False


#: Why Argon2id is unavailable, for health and for the message the user sees. Empty means it is
#: in use.
ARGON2_MISSING_REASON = "argon2-cffi is not installed"


def _load_argon2() -> tuple[Any | None, str]:
    """`(hasher, reason)`. A missing or broken backend is reported, never silently swallowed."""
    try:
        module = importlib.import_module("argon2")
    except ImportError:
        return None, ARGON2_MISSING_REASON
    try:
        low_level = importlib.import_module("argon2.low_level")
        return module.PasswordHasher(type=low_level.Type.ID), ""
    except Exception as exc:  # noqa: BLE001 - any broken install downgrades, but visibly
        return None, f"argon2-cffi is installed but unusable: {type(exc).__name__}: {exc}"


class PinManager:
    def __init__(
        self,
        store: SecretStore,
        *,
        audit: AuditLog | None = None,
        clock: Clock | None = None,
        monotonic_clock: Callable[[], float] | None = None,
        max_attempts: int = 5,
        lockout_s: float = 15 * 60,
        min_length: int = 6,
        prefer_argon2: bool = True,
        attempts: PinAttemptStore | None = None,
    ) -> None:
        self._store = store
        self._audit = SafeAuditLog(audit)
        self._clock: Clock = clock or (lambda: datetime.now(UTC))
        #: The running time a lockout is measured in. A caller that brings its own clock and no
        #: running time gets one derived from that clock.
        self._monotonic = monotonic_clock or (
            monotonic if clock is None else lambda: self._clock().timestamp()
        )
        self._max_attempts = max_attempts
        self._lockout = timedelta(seconds=lockout_s)
        self._min_length = min_length
        #: A correct PIN shorter than the minimum was entered (set before the minimum rose).
        #: It stays valid; the health check suggests a longer one.
        self.weak_pin_seen = False
        self._argon2, self._argon2_reason = (
            _load_argon2() if prefer_argon2 else (None, "disabled by the caller")
        )
        if self._argon2 is None:
            log.warning("security.pin_hash_downgraded", reason=self._argon2_reason)
        self._attempts: PinAttemptStore = attempts or InMemoryPinAttemptStore()
        #: One PIN operation at a time: verifications run in threads, and reading the count,
        #: checking and writing it back must not interleave - nor a rehash with a new PIN.
        self._lock = threading.RLock()
        #: The PIN in the store and the note that it exists change together. Its own lock, never
        #: held while a hash is computed: `is_set` is asked from the event loop.
        self._record_lock = threading.Lock()
        try:
            self._stored()  # notes a PIN that was set before there was such a note
        except SecretStoreError as exc:
            log.error("security.pin_store_unreadable", error=str(exc))
        self._attempt_state()  # notes a restart of the computer while it can still be seen
        self._device_state()

    def _attempt_state(self) -> PinAttemptState:
        """The stored count and lockout of the local entry."""
        with self._lock:
            return self._since_start(self._attempts.load(), self._attempts.save)

    def _device_state(self) -> PinAttemptState:
        """The count and lockout paired devices share."""
        with self._lock:
            return self._since_start(self._attempts.load_devices(), self._attempts.save_devices)

    def _since_start(
        self, state: PinAttemptState, save: Callable[[PinAttemptState], None]
    ) -> PinAttemptState:
        """A running time ahead of this one is from before a restart of the computer: it is stored
        as 0, this start, so that once the lockout has ended a later running time cannot revive
        it."""
        if state.locked_mono is not None and state.locked_mono > self._monotonic():
            state = replace(state, locked_mono=0.0)
            try:
                save(state)
            except sqlite3.Error as exc:
                log.error("security.pin_attempts_not_saved", error=type(exc).__name__)
        return state

    def _holds(self, state: PinAttemptState) -> bool:
        """Whether the lockout of this state still lasts."""
        return state.locked_until is not None and (
            self._clock() < state.locked_until or self._running_time_left(state) > 0
        )

    def device_failures(self, device_id: str) -> int:
        """Wrong PINs this paired device gave since it last gave the right one."""
        with self._lock:
            return self._attempts.device_failures(device_id)

    def _stored(self) -> str | None:
        """The stored PIN hash, noting that a PIN exists."""
        with self._record_lock:
            value = self._store.get(PIN_SECRET_NAME)
            if value is not None and not self._attempts.pin_recorded():
                self._attempts.record_pin(True)
            return value

    @property
    def algorithm(self) -> str:
        return "argon2id" if self._argon2 is not None else "pbkdf2_sha256"

    @property
    def hash_backend_reason(self) -> str:
        """Empty while Argon2id is in use, otherwise why the weaker scheme is active."""
        return self._argon2_reason

    def is_set(self) -> bool:
        """Whether a PIN exists. Fail-closed: a store that cannot be read, or that lacks a PIN
        which was set, counts as "set", so a gate that asks for the PIN keeps asking - and
        `verify_pin` then says why it cannot."""
        try:
            stored = self._stored()
        except SecretStoreError as exc:
            log.error("security.pin_store_unreadable", error=str(exc))
            return True
        return stored is not None or self._attempts.pin_recorded()

    def is_proven(self) -> bool:
        """Whether the store was read and holds a PIN hash. The strict twin of `is_set`, for
        what only a PIN that is known to exist may open."""
        try:
            stored = self._stored()
        except SecretStoreError as exc:
            log.error("security.pin_store_unreadable", error=str(exc))
            return False
        return stored is not None and stored.startswith(("argon2id$", "pbkdf2_sha256$"))

    def is_locked(self) -> bool:
        with self._lock:
            state = self._attempt_state()
            if state.locked_until is None:
                return False
            if not self._holds(state):
                self._attempts.clear()
                return False
            return True

    def _running_time_left(self, state: PinAttemptState) -> float:
        """Seconds of running time the lockout still lasts. After the computer was restarted it
        counts from that start (`_attempt_state`): a date set forward ends nothing, and the wait
        is never longer than one lockout."""
        if state.locked_mono is None:
            return 0.0
        elapsed = self._monotonic() - state.locked_mono
        return max(self._lockout.total_seconds() - elapsed, 0.0)

    def check_new_pin(self, pin: str) -> None:
        """Raise what `set_pin` would refuse `pin` with, without setting it."""
        if len(pin) < self._min_length:
            raise ValueError(f"PIN must have at least {self._min_length} characters")
        if _is_trivial(pin):
            raise TrivialPinError(
                "this PIN is too easy to guess: no single repeated character or group, no run "
                "like 123456, nothing from the well-known lists"
            )

    def set_pin(self, pin: str, *, by: str = "user") -> None:
        self.check_new_pin(pin)
        with self._lock:
            hashed = self._hash(pin)
            with self._record_lock:
                self._store.set(PIN_SECRET_NAME, hashed)
                self._attempts.record_pin(True)
            self._attempts.clear()
            self._attempts.forget_devices()
            self.weak_pin_seen = False
        self._audit.append(
            actor=by, action="pin.set", target="pin", details={"algorithm": self.algorithm}
        )
        log.info("security.pin_set", algorithm=self.algorithm)

    def clear_pin(self, *, by: str = "user") -> None:
        with self._lock, self._record_lock:
            recorded = self._attempts.pin_recorded()
            # The note first: ended between the two, the next start reads the store and notes it
            # again - rather than asking for a PIN that is gone.
            self._attempts.record_pin(False)
            try:
                self._store.delete(PIN_SECRET_NAME)
            except BaseException:
                self._attempts.record_pin(recorded)
                raise
            self._attempts.forget_devices()
        self._audit.append(actor=by, action="pin.clear", target="pin")

    async def verify_pin_async(
        self, pin: str, *, by: str = "user", device: str = "", device_limit: int = 0
    ) -> PinStatus:
        """`verify_pin` in a worker thread.

        Argon2id is intentionally slow - hundreds of milliseconds - and this is called from IPC
        handlers running on the event loop.
        """
        return await asyncio.to_thread(
            self.verify_pin, pin, by=by, device=device, device_limit=device_limit
        )

    def verify_pin(
        self, pin: str, *, by: str = "user", device: str = "", device_limit: int = 0
    ) -> PinStatus:
        """Check a PIN and count a wrong one. `device` is the paired device it came from: that is
        counted apart from the local entry, so no device can lock the owner out here, and after
        `device_limit` wrong ones the device's entries are no longer looked at."""
        with self._lock:
            return self._verify_locked(pin, by=by, device=device, device_limit=device_limit)

    def _locked_out(self, state: PinAttemptState) -> PinStatus:
        left = timedelta(seconds=self._running_time_left(state))
        return PinStatus(
            ok=False,
            locked=True,
            locked_until=max(state.locked_until or self._clock(), self._clock() + left),
            remaining_attempts=0,
            reason="locked out",
        )

    def _verify_locked(self, pin: str, *, by: str, device: str, device_limit: int) -> PinStatus:
        locked = self.is_locked()
        state = self._attempts.load()  # after `is_locked`, which forgets a lockout that passed
        if locked:
            return self._locked_out(state)
        own = 0
        if device:
            # A lockout of the local entry holds for devices too; not the other way round.
            state = self._device_state()
            if state.locked_until is not None:
                if self._holds(state):
                    return self._locked_out(state)
                state = PinAttemptState()
                self._attempts.save_devices(state)
            own = self._attempts.device_failures(device)
            if device_limit and own >= device_limit:
                return PinStatus(ok=False, reason="too many wrong PINs from this device")
        save = self._attempts.save_devices if device else self._attempts.save
        try:
            stored = self._stored()
        except SecretStoreError as exc:
            return PinStatus(
                ok=False,
                remaining_attempts=self._remaining(state),
                reason=f"secret store unavailable: {exc}",
            )
        if stored is None:
            missing = self._attempts.pin_recorded()
            if missing:
                log.error("security.pin_missing_from_store")
            return PinStatus(
                ok=False,
                remaining_attempts=self._remaining(state),
                reason=_PIN_NOT_IN_STORE if missing else "no PIN set",
                not_in_store=missing,
            )
        if stored.startswith("argon2id$") and self._argon2 is None:
            # Not "wrong PIN": the stored hash is fine and the entered PIN may be too. Saying so
            # is the difference between a user retyping forever and a user reinstalling a package.
            log.error("security.pin_backend_missing", reason=self._argon2_reason)
            return PinStatus(
                ok=False,
                remaining_attempts=self._remaining(state),
                reason=f"PIN hashing backend missing ({self._argon2_reason})",
            )
        # Counted before it is checked, so a process ended meanwhile has had no free guess.
        failed = state.failed + 1
        locked_until = self._clock() + self._lockout if failed >= self._max_attempts else None
        locked_mono = None if locked_until is None else self._monotonic()
        save(PinAttemptState(failed=failed, locked_until=locked_until, locked_mono=locked_mono))
        if device:
            self._attempts.set_device_failures(device, own + 1)
        if self._verify(stored, pin):
            if device:
                self._attempts.set_device_failures(device, 0)
            else:
                self._attempts.clear()
            # The right PIN anywhere ends what wrong ones from devices had added up to.
            self._attempts.save_devices(PinAttemptState())
            self._audit.append(actor=by, action="pin.verify", target="pin")
            self._upgrade_hash(stored, pin)
            if len(pin) < self._min_length:
                self.weak_pin_seen = True
                log.warning("security.pin_short", minimum=self._min_length)
            return PinStatus(ok=True, remaining_attempts=self._max_attempts)
        details = {"failed_attempts": str(failed)}
        if device:
            details["counted_for"] = "paired devices"
        if locked_until is not None:
            details["locked_until"] = locked_until.isoformat()
            self._audit.append(
                actor=by,
                action="pin.lockout",
                target="pin",
                decision="deny",
                result="denied",
                details=details,
            )
            log.warning("security.pin_lockout", failed_attempts=failed)
            return PinStatus(
                ok=False,
                locked=True,
                locked_until=locked_until,
                remaining_attempts=0,
                reason="too many failed attempts",
            )
        self._audit.append(
            actor=by,
            action="pin.verify",
            target="pin",
            decision="deny",
            result="denied",
            details=details,
        )
        log.warning("security.pin_verify_failed", failed_attempts=failed)
        return PinStatus(
            ok=False, remaining_attempts=max(self._max_attempts - failed, 0), reason="wrong PIN"
        )

    # ---- hashing ---------------------------------------------------------------------------------

    def _remaining(self, state: PinAttemptState) -> int:
        return max(self._max_attempts - state.failed, 0)

    def _hash(self, pin: str) -> str:
        if self._argon2 is not None:
            return "argon2id$" + str(self._argon2.hash(pin))
        salt = _secrets.token_bytes(16)
        digest = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt, PBKDF2_ITERATIONS)
        return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"

    def _upgrade_hash(self, stored: str, pin: str) -> None:
        """Re-hash a correctly entered PIN whose stored hash is weaker than what is available now:
        PBKDF2 from a start without Argon2id, or Argon2id with older parameters. The moment the
        PIN is entered is the only one at which that is possible."""
        if self._argon2 is None:
            return
        scheme, _, rest = stored.partition("$")
        if scheme == "argon2id":
            try:
                if not self._argon2.check_needs_rehash(rest):
                    return
            except Exception:  # noqa: BLE001 - an unreadable hash just verified; keep it
                return
        self._store.set(PIN_SECRET_NAME, self._hash(pin))
        self._audit.append(
            actor="core",
            action="pin.rehash",
            target="pin",
            details={"from": scheme, "to": "argon2id"},
        )
        log.info("security.pin_rehashed", previous=scheme)

    def _verify(self, stored: str, pin: str) -> bool:
        scheme, _, rest = stored.partition("$")
        if scheme == "argon2id":
            if self._argon2 is None:  # handled by the caller, which reports the real reason
                return False
            try:
                return bool(self._argon2.verify(rest, pin))
            except Exception:  # noqa: BLE001 - VerifyMismatchError and friends
                return False
        if scheme == "pbkdf2_sha256":
            try:
                iterations_s, salt_hex, digest_hex = rest.split("$")
                digest = hashlib.pbkdf2_hmac(
                    "sha256", pin.encode("utf-8"), bytes.fromhex(salt_hex), int(iterations_s)
                )
                return hmac.compare_digest(digest.hex(), digest_hex)
            except ValueError:
                return False
        return False
