"""Old phone messages are not carried out late, and long answers arrive whole."""

from __future__ import annotations

import asyncio

import pytest
from nox_plugin_telegram import create
from nox_plugin_telegram.plugin import TelegramSendInput

from nox.ipc.errors import ERR_RATE_LIMITED, IpcError

from .conftest import FakeClient, make_api
from .fake_telegram import FakeTelegram


async def _poll(plugin) -> None:
    for update in await plugin.client.get_updates():
        await plugin.client._dispatch(update)


async def test_a_message_from_hours_ago_is_not_forwarded(
    fake_client: FakeClient, telegram: FakeTelegram, plugin
):
    telegram.queue_message("Licht aus", age_s=2 * 3600)
    telegram.queue_message("Licht an", age_s=5)

    await _poll(plugin)

    assert [p["text"] for p in fake_client.emitted("remote.message")] == ["Licht an"]
    status = await plugin.status_read(None)
    assert status["stale_dropped"] == 1


async def test_a_long_answer_arrives_in_full(telegram: FakeTelegram, plugin):
    text = " ".join(f"wort{i}" for i in range(1200))
    assert len(text) > 8000

    result = await plugin.send(TelegramSendInput(text=text, chat_id="42"))

    assert result == {"sent": True, "chars": len(text)}
    parts = [sent for _, sent in telegram.sent]
    assert len(parts) == 3 and all(len(part) <= 3500 for part in parts)
    assert " ".join(parts) == text


async def test_every_part_of_a_long_answer_takes_a_rate_limit_slot(
    fake_client: FakeClient, telegram: FakeTelegram
):
    plugin = create(
        make_api(fake_client, telegram, rate_limit_max_messages=3, rate_limit_min_gap_s=0.0)
    )

    await plugin.send(TelegramSendInput(text="x" * 7000, chat_id="42"))
    with pytest.raises(IpcError) as two_more:
        await plugin.send(TelegramSendInput(text="x" * 4000, chat_id="42"))

    assert two_more.value.code == ERR_RATE_LIMITED
    assert len(telegram.sent) == 2


async def test_two_long_answers_do_not_interleave(fake_client: FakeClient, telegram: FakeTelegram):
    plugin = create(make_api(fake_client, telegram, rate_limit_min_gap_s=0.0))

    results = await asyncio.gather(
        plugin.send(TelegramSendInput(text="a" * 7000, chat_id="42")),
        plugin.send(TelegramSendInput(text="b" * 7000, chat_id="42")),
    )

    assert [r["sent"] for r in results] == [True, True]
    assert [text[0] for _, text in telegram.sent] == ["a", "a", "b", "b"]
