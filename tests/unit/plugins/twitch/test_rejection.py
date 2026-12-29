"""A line Twitch turns down is not reported as sent, and ordinary sentences are no links."""

from __future__ import annotations

import pytest
from nox_plugin_twitch.outbound import BLOCKED_LINK, filter_outbound

from nox.ipc.errors import IpcError

from .conftest import FakeClient
from .fake_irc_server import FakeIrcServer
from .test_commands import _plugin


async def test_a_rejected_line_is_an_error_with_the_reason(
    irc_server: FakeIrcServer, fake_client: FakeClient
) -> None:
    api, plugin = await _plugin(irc_server, fake_client)
    irc_server.reject_with = "msg_followersonly"
    try:
        with pytest.raises(IpcError, match="msg_followersonly"):
            await api.tools.call("twitch.chat.send", {"text": "Hallo zusammen"})
    finally:
        await plugin.stop()


@pytest.mark.parametrize(
    "text",
    [
        "Los. Stream startet gleich",
        "Das war gut. Top gespielt",
        "Schau mal. Live geht es weiter",
        "Nochmal. Games gibt es genug",
        "Fertig. Chat ist offen",
    ],
)
def test_two_sentences_are_not_taken_for_a_link(text: str) -> None:
    assert filter_outbound(text).blocked != BLOCKED_LINK


@pytest.mark.parametrize(
    "text", ["example. com", "example .top", "example . stream", "example. net"]
)
def test_a_spaced_domain_is_still_a_link(text: str) -> None:
    assert filter_outbound(text).blocked == BLOCKED_LINK
