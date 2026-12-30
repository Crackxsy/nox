"""Which hosts count as this machine: loopback addresses and `localhost`, never a look-alike."""

from __future__ import annotations

import pytest

from nox.core.netloc import is_loopback


@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "LocalHost",
        "127.0.0.1",
        "127.42.0.7",
        "::1",
        "[::1]",
        "0:0:0:0:0:0:0:1",
        # numeric short forms are addresses the operating system resolves to this machine
        "127.1",
        "127.000.000.001",
        "127.0.0.1.",
    ],
)
def test_this_machine_is_loopback(host: str) -> None:
    assert is_loopback(host)


@pytest.mark.parametrize(
    "host",
    [
        "127.evil.example",
        "127.0.0.1.example.com",
        "127.example",
        "127.",
        "localhost.example.com",
        "128.0.0.1",
        "192.168.1.1",
        "::2",
        "",
    ],
)
def test_a_name_that_only_looks_like_an_address_is_not_loopback(host: str) -> None:
    assert not is_loopback(host)
