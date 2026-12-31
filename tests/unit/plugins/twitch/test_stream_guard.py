"""The Twitch plugin's own stream guard, whoever wrote the line - the model, a built-in command or
the core: secrets never leave, other private data not while OBS reports a stream. All values are
made up; the only server is the loopback fake."""

from __future__ import annotations

import pytest
from nox_plugin_twitch import create
from nox_plugin_twitch import plugin as plugin_module
from nox_plugin_twitch import settings as settings_module
from nox_plugin_twitch.plugin import ChatSendInput

from nox.core.config import NoxConfig
from nox.ipc.errors import IpcError

from .conftest import FakeClient, RecordingLogger, make_api
from .fake_irc_server import FakeIrcServer
from .test_irc_client import _wait_until

pytestmark = pytest.mark.timeout(30)

NAME = "Erika Mustermann"


@pytest.fixture(autouse=True)
def private_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plugin_module, "private_names", lambda _api: (NAME,))


async def _joined(plugin) -> None:  # type: ignore[no-untyped-def]
    await plugin.start()
    await _wait_until(lambda: plugin.client.joined)


@pytest.mark.parametrize(
    "text",
    [
        "Das Passwort ist Sonnenblume42",
        "Ruf 0171 2345678 an",
        "Er wohnt Musterstraße 12",
        f"Hier spricht {NAME}",
        "null eins sieben eins zwei drei vier fünf",
    ],
)
async def test_a_private_line_never_reaches_chat(irc_server: FakeIrcServer, text: str) -> None:
    logger, client = RecordingLogger(), FakeClient()
    plugin = create(make_api(client, port=irc_server.port, logger=logger))
    await _joined(plugin)
    await client.fire("stream.started")
    try:
        with pytest.raises(IpcError, match="stream guard"):
            await plugin.chat_send(ChatSendInput(text=text))
    finally:
        await plugin.stop()

    assert not any(line.startswith("PRIVMSG") for line in irc_server.received_lines)
    assert any(record["event"] == "twitch.outbound_private" for record in logger.records)
    assert text not in str(logger.records)


async def test_an_ordinary_line_still_goes_out(irc_server: FakeIrcServer) -> None:
    plugin = create(make_api(FakeClient(), port=irc_server.port))
    await _joined(plugin)
    try:
        result = await plugin.chat_send(ChatSendInput(text="Hallo Chat, schön dass ihr da seid"))
    finally:
        await plugin.stop()

    assert result["sent"] is True


@pytest.mark.parametrize(
    "text", ["Ruf 0171 2345678 an", f"Hier spricht {NAME}", "Er wohnt Musterstraße 12"]
)
async def test_without_a_stream_only_secrets_are_held(irc_server: FakeIrcServer, text: str) -> None:
    client = FakeClient()
    plugin = create(make_api(client, port=irc_server.port))
    await _joined(plugin)
    await client.fire("stream.started")
    await client.fire("stream.ended")
    try:
        result = await plugin.chat_send(ChatSendInput(text=text))
    finally:
        await plugin.stop()

    assert result["sent"] is True


async def test_a_secret_is_held_without_a_stream_too(irc_server: FakeIrcServer) -> None:
    plugin = create(make_api(FakeClient(), port=irc_server.port))
    await _joined(plugin)
    try:
        with pytest.raises(IpcError, match="stream guard"):
            await plugin.chat_send(ChatSendInput(text="Das Passwort ist Sonnenblume42"))
    finally:
        await plugin.stop()


def test_the_names_come_from_the_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    config = NoxConfig.model_validate(
        {
            "identity": {"user_display_name": NAME},
            "stream": {"guard": {"private_names": ["Beispielmann"]}},
        }
    )
    monkeypatch.setattr("nox.settings.layers.load_merged_config", lambda *a, **k: config)

    assert settings_module.private_names(None) == ("Beispielmann", NAME)  # type: ignore[arg-type]
