"""The access token leaves this machine without TLS only to a host its owner named for that."""

from __future__ import annotations

import sys
from pathlib import Path

import httpx
import pytest

from nox.core.config import HomeConfig
from nox.home.probe import cleartext_warning, probe_home_assistant
from nox.settings.editor import security_paths

_HOME_SRC = Path(__file__).resolve().parents[3] / "plugins" / "home" / "src"
if str(_HOME_SRC) not in sys.path:
    sys.path.insert(0, str(_HOME_SRC))

LAN = "ha.example.invalid"
TOKEN = "-".join(("made", "up", "value"))


def _recording(seen: list[httpx.URL], *, fail: bool = False):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url)
        if fail:
            raise httpx.ConnectError("handshake failed", request=request)
        return httpx.Response(200, json={"message": "API running.", "version": "2026.9.0"})

    def build(**kwargs: object) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs)  # type: ignore[arg-type]

    return build


async def test_without_consent_only_tls_is_tried_towards_another_computer() -> None:
    seen: list[httpx.URL] = []
    result = await probe_home_assistant(HomeConfig(host=LAN), TOKEN, _recording(seen, fail=True))
    assert [url.scheme for url in seen] == ["https"]
    assert result.ok is False
    assert result.code == "cleartext_refused"


async def test_a_server_that_speaks_tls_is_found_without_the_switch() -> None:
    seen: list[httpx.URL] = []
    result = await probe_home_assistant(HomeConfig(host=LAN), TOKEN, _recording(seen))
    assert result.ok is True
    assert {url.scheme for url in seen} == {"https"}
    assert result.warning == ""


async def test_consent_for_this_host_allows_http_and_still_says_so() -> None:
    seen: list[httpx.URL] = []
    settings = HomeConfig(host=LAN, cleartext_host=LAN)
    result = await probe_home_assistant(settings, TOKEN, _recording(seen))
    assert {url.scheme for url in seen} == {"http"}
    assert LAN in result.warning


async def test_consent_does_not_move_to_another_address() -> None:
    seen: list[httpx.URL] = []
    settings = HomeConfig(host="other.example.invalid", cleartext_host=LAN)
    await probe_home_assistant(settings, TOKEN, _recording(seen))
    assert {url.scheme for url in seen} == {"https"}
    assert cleartext_warning(settings) == ""


@pytest.mark.parametrize(
    ("settings", "url"),
    [
        (HomeConfig(), "ws://127.0.0.1:8123/api/websocket"),
        (HomeConfig(host=LAN), f"wss://{LAN}:8123/api/websocket"),
        (HomeConfig(host=LAN, cleartext_host=f" {LAN} "), f"ws://{LAN}:8123/api/websocket"),
        (HomeConfig(host=LAN, tls=True, cleartext_host=LAN), f"wss://{LAN}:8123/api/websocket"),
    ],
)
def test_the_plugin_connection_follows_the_same_rule(settings: HomeConfig, url: str) -> None:
    from nox_plugin_home.settings import websocket_url

    assert websocket_url(settings) == url


@pytest.mark.parametrize(
    "typed",
    [f"http://{LAN}", f"HTTP://{LAN}:8123/", f"{LAN}:8123", f" http://{LAN}/lovelace "],
)
def test_the_address_may_be_typed_as_it_is_used(typed: str) -> None:
    assert cleartext_warning(HomeConfig(host=LAN, cleartext_host=typed)) != ""


@pytest.mark.parametrize("typed", ["[fd00::7]", "fd00::7", "http://[fd00::7]:8123"])
def test_an_ipv6_address_may_be_typed_either_way(typed: str) -> None:
    assert cleartext_warning(HomeConfig(host="[fd00::7]", cleartext_host=typed)) != ""


@pytest.mark.parametrize(
    "typed",
    ["", f"https://{LAN}", f"{LAN}.other.example.invalid", f"http://{LAN}@other.example.invalid"],
)
def test_anything_else_allows_nothing(typed: str) -> None:
    assert cleartext_warning(HomeConfig(host=LAN, cleartext_host=typed)) == ""


def test_allowing_clear_text_is_a_security_change() -> None:
    assert security_paths(["home.cleartext_host", "home.port"]) == ["home.cleartext_host"]
