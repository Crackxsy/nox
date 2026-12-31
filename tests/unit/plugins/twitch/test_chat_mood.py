"""The chat's mood: an aggregate over a short window, off unless the streamer turned it on."""

from __future__ import annotations

import pytest
from nox_plugin_twitch import create
from nox_plugin_twitch.mood import ChatMood
from nox_plugin_twitch.protocol import ChatTags

from nox.core.config import StreamTwitchConfig

from .conftest import FakeClient, make_api

MOOD = "twitch.chat_mood_changed"


def _feed(mood: ChatMood, viewers: int, text: str = "PogChamp", at: float = 0.0) -> list[bool]:
    return [mood.observe(f"v{i}", text, at) for i in range(viewers)]


def test_several_viewers_cheering_is_hype_once() -> None:
    mood = ChatMood()
    assert _feed(mood, 6) == [False, False, False, True, False, False]


def test_one_viewer_spamming_is_not_a_mood() -> None:
    mood = ChatMood()
    assert not any(mood.observe("v1", "POG POG POG!!!", 0.0) for _ in range(50))


def test_a_few_cheers_in_a_calm_chat_are_not_hype() -> None:
    mood = ChatMood()
    for i in range(10):
        assert not mood.observe(f"calm{i}", "wann kommt der nächste stream", 0.0)
    assert not any(_feed(mood, 4))


def test_old_messages_leave_the_window() -> None:
    mood = ChatMood(window_s=30.0)
    _feed(mood, 3, at=0.0)
    assert not mood.observe("late", "gg", 31.0)


def test_the_next_hype_is_reported_after_the_cooldown_only() -> None:
    mood = ChatMood(window_s=30.0, cooldown_s=60.0)
    assert any(_feed(mood, 4, at=0.0))
    assert not any(_feed(mood, 4, at=40.0))
    assert any(_feed(mood, 4, at=90.0))


@pytest.mark.parametrize("text", ["ich habe das Passwort", "Popcorn", "der Logger", "Eggs"])
def test_ordinary_words_are_not_cheering(text: str) -> None:
    assert not any(_feed(ChatMood(), 8, text=text))


async def _chat(*, enabled: bool, text: str = "PogChamp", viewers: int = 6) -> FakeClient:
    client = FakeClient()
    plugin = create(make_api(client, port=6697))
    plugin.settings = plugin.settings.model_copy(update={"chat_mood": enabled})
    for i in range(viewers):
        tags = ChatTags(user_id=f"10{i}")
        await plugin._on_privmsg(tags, f"viewer{i}", "#testchannel", text)  # noqa: SLF001
    return client


def test_the_mood_is_off_unless_turned_on() -> None:
    assert StreamTwitchConfig().chat_mood is False


async def test_off_nothing_about_the_mood_is_sent() -> None:
    client = await _chat(enabled=False)
    assert MOOD not in [name for name, _ in client.events]


async def test_on_the_event_carries_the_mood_and_nothing_about_who() -> None:
    client = await _chat(enabled=True)
    assert [payload for name, payload in client.events if name == MOOD] == [
        {"category": "hype", "window": "short"}
    ]


async def test_commands_are_not_cheering() -> None:
    client = await _chat(enabled=True, text="!gg")
    assert MOOD not in [name for name, _ in client.events]


async def test_the_clip_detector_answers_the_mood_with_a_clip_request() -> None:
    from nox_plugin_clips import create as create_clips  # noqa: PLC0415

    from tests.unit.plugins.clips.conftest import FakeClient as ClipsClient  # noqa: PLC0415
    from tests.unit.plugins.clips.conftest import make_api as clips_api  # noqa: PLC0415

    clips_client = ClipsClient()
    await create_clips(clips_api(clips_client)).start()
    for name, payload in (await _chat(enabled=True)).events:
        await clips_client.fire(name, payload)

    assert [(n, p["trigger_kind"]) for n, p in clips_client.events] == [
        ("clip.requested", "chat_hype")
    ]
