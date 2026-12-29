"""The PIN lockout holds for guesses that arrive together, and a change is not undone by a
verification that was still running."""

from __future__ import annotations

import threading
import time

from nox.security.pin_attempts import InMemoryPinAttemptStore
from nox.security.secrets import InMemorySecretStore, PinManager

from .conftest import MutableClock

PIN = "first-111"


class SlowStore(InMemorySecretStore):
    """Reading takes long enough for every thread to be inside a verification at once."""

    def get(self, name: str) -> str | None:
        value = super().get(name)
        time.sleep(0.05)
        return value


def test_guesses_at_the_same_time_get_no_more_than_the_allowed_attempts() -> None:
    pin = PinManager(SlowStore(), prefer_argon2=False)
    pin.set_pin(PIN)
    results = []
    threads = [
        threading.Thread(target=lambda: results.append(pin.verify_pin("wrong-000")))
        for _ in range(12)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)

    assert len(results) == 12
    assert sum(r.reason == "wrong PIN" for r in results) == 4
    assert sum(r.reason == "too many failed attempts" for r in results) == 1
    assert sum(r.reason == "locked out" for r in results) == 7


def test_an_attempt_is_counted_before_it_is_checked() -> None:
    """A process ended in the middle of a verification must not have had a free guess."""
    attempts = InMemoryPinAttemptStore()

    class Interrupted(PinManager):
        def _verify(self, stored: str, pin: str) -> bool:
            assert attempts.load().failed == 1
            raise KeyboardInterrupt

    pin = Interrupted(InMemorySecretStore(), prefer_argon2=False, attempts=attempts)
    pin.set_pin(PIN)
    try:
        pin.verify_pin("wrong-000")
    except KeyboardInterrupt:
        pass
    assert attempts.load().failed == 1


def test_after_a_lockout_has_passed_the_count_starts_again(clock: MutableClock) -> None:
    pin = PinManager(InMemorySecretStore(), prefer_argon2=False, clock=clock)
    pin.set_pin(PIN)
    for _ in range(5):
        pin.verify_pin("wrong-000")
    clock.advance(16 * 60)

    status = pin.verify_pin("wrong-000")

    assert not status.locked
    assert status.remaining_attempts == 4


def test_a_new_pin_set_during_a_verification_stays() -> None:
    """The rehash of the old PIN must not overwrite the one set meanwhile."""
    verifying = threading.Event()

    class Paused(PinManager):
        def _upgrade_hash(self, stored: str, pin: str) -> None:
            verifying.set()
            time.sleep(0.2)
            self._store.set("nox/security/pin", self._hash(pin))

    pin = Paused(InMemorySecretStore(), prefer_argon2=False)
    pin.set_pin(PIN)
    check = threading.Thread(target=pin.verify_pin, args=(PIN,))
    check.start()
    assert verifying.wait(30)
    pin.set_pin("other-222")
    check.join(30)

    assert pin.verify_pin("other-222").ok
