"""The client used without the egress guard talks to this machine only."""

from __future__ import annotations

import httpx
import pytest

from nox.ai.providers.ollama import default_client_factory


@pytest.mark.parametrize("url", ["http://192.0.2.10:11434/api/tags", "https://ollama.example.org/"])
async def test_another_machine_is_refused_before_anything_is_sent(url: str) -> None:
    async with default_client_factory() as client:
        request = client.build_request("GET", url)
        with pytest.raises(PermissionError):
            for hook in client.event_hooks["request"]:
                await hook(request)
        assert client.event_hooks["request"]


async def test_loopback_passes_and_no_proxy_from_the_environment_is_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.example.org:8080")
    async with default_client_factory() as client:
        assert client.trust_env is False
        assert not client.follow_redirects
        for hook in client.event_hooks["request"]:
            await hook(httpx.Request("GET", "http://127.0.0.1:11434/api/tags"))
