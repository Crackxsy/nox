"""A PIN that is guessed in the first handful of tries is refused when it is set. One that is
already set keeps working: nobody is locked out by the rule."""

from __future__ import annotations

import pytest

from nox.security.secrets import (
    PIN_SECRET_NAME,
    InMemorySecretStore,
    PinManager,
    TrivialPinError,
)


def manager() -> PinManager:
    return PinManager(InMemorySecretStore(), prefer_argon2=False)


@pytest.mark.parametrize(
    "pin",
    [
        "000000",
        "7777777",
        "123456",
        "654321",
        "345678",
        "1234567890",
        "0987654321",
        "121212",
        "123123",
        "696969",
        "112233",
        "123321",
        "159753",
        "147258",
        "789456",
        " 123456",
        "１２３４５６",
        "abcdef",
        "aaaaaa",
        "qwerty",
        "Password",
        "passwort",
    ],
)
def test_a_trivial_pin_is_refused_and_says_why(pin: str) -> None:
    pins = manager()
    with pytest.raises(TrivialPinError, match="too easy to guess"):
        pins.set_pin(pin)
    assert not pins.is_set()


@pytest.mark.parametrize("pin", ["471100", "246810", "135790", "other-222", "Kiesel-am-Fluss"])
def test_an_ordinary_pin_is_taken(pin: str) -> None:
    pins = manager()
    pins.set_pin(pin)
    assert pins.verify_pin(pin).ok


def test_a_refused_pin_leaves_the_old_one() -> None:
    pins = manager()
    pins.set_pin("471100")
    with pytest.raises(TrivialPinError):
        pins.set_pin("111111")
    assert pins.verify_pin("471100").ok


def test_a_trivial_pin_set_earlier_still_opens() -> None:
    store = InMemorySecretStore()
    before = PinManager(store, prefer_argon2=False)
    store.set(PIN_SECRET_NAME, before._hash("123456"))
    assert PinManager(store, prefer_argon2=False).verify_pin("123456").ok
