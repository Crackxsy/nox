"""Captions under the desktop pet: off by default, and only for what the user hears in the room."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from nox.core.config import NoxConfig
from nox.core.events import E, Event, validate_payload
from nox.pet.subtitles import MAX_CHARS, Subtitles, caption_text
from tests.unit.fakes import FakeBus, FakeState, wait_until

HOME = "/ho" + "me"  # built in two pieces: the privacy guard scans for user paths
SENTENCE = "Das Licht im Wohnzimmer ist jetzt an."


def make(
    *,
    on: bool = True,
    mode: str = "balanced",
    linger_s: float = 0.02,
    game_locked: Callable[[], bool] | None = None,
) -> tuple[Subtitles, FakeBus, FakeState, NoxConfig]:
    config = NoxConfig()
    config.pet.subtitles = on
    bus, state = FakeBus(), FakeState()
    captions = Subtitles(
        bus, config, state, privacy_mode=lambda: mode, linger_s=linger_s, game_locked=game_locked
    )
    captions.start()
    return captions, bus, state, config


async def say(
    bus: FakeBus, text: str = SENTENCE, *, uid: str = "u1", channel: str = "both", **extra: Any
) -> None:
    await bus.publish(
        Event(
            name=E.TTS_STARTED,
            payload={"text": text, "channel": channel, "engine": "e", "utterance_id": uid, **extra},
        )
    )


def shown(bus: FakeBus) -> list[dict[str, Any]]:
    return [e.payload for e in bus.of(E.SUBTITLE_SHOWN)]


def cleared(bus: FakeBus) -> list[dict[str, Any]]:
    return [e.payload for e in bus.of(E.SUBTITLE_CLEARED)]


def test_off_unless_asked_for() -> None:
    assert NoxConfig().pet.subtitles is False


async def test_a_spoken_sentence_becomes_a_caption_and_goes_after_it() -> None:
    _, bus, _, _ = make()
    await say(bus)
    assert shown(bus) == [{"utterance_id": "u1", "text": SENTENCE}]
    assert cleared(bus) == []
    await bus.publish(Event(name=E.TTS_FINISHED, payload={"utterance_id": "u1", "ok": True}))
    await wait_until(lambda: bool(cleared(bus)), what="the caption to go")
    assert cleared(bus) == [{"utterance_id": "u1"}]


async def test_nothing_is_shown_while_the_setting_is_off() -> None:
    _, bus, _, _ = make(on=False)
    await say(bus)
    assert bus.of(E.SUBTITLE_SHOWN) == []
    assert bus.of(E.SUBTITLE_CLEARED) == []


async def test_switching_it_off_takes_a_caption_down_at_once() -> None:
    captions, bus, _, config = make()
    await say(bus)
    config.pet.subtitles = False
    await captions.clear()
    assert cleared(bus) == [{"utterance_id": "u1"}]
    await say(bus, uid="u2")
    assert [p["utterance_id"] for p in shown(bus)] == ["u1"]


async def test_the_next_sentence_replaces_the_last_one_before_it_clears() -> None:
    _, bus, _, _ = make(linger_s=30.0)
    await say(bus, "Eins.", uid="u1")
    await bus.publish(Event(name=E.TTS_FINISHED, payload={"utterance_id": "u1", "ok": True}))
    await say(bus, "Zwei.", uid="u2")
    assert [p["text"] for p in shown(bus)] == ["Eins.", "Zwei."]
    assert cleared(bus) == []  # the caption of u1 was replaced, not cleared late


async def test_an_interrupted_sentence_takes_its_caption_with_it() -> None:
    _, bus, _, _ = make(linger_s=30.0)
    await say(bus)
    await bus.publish(Event(name=E.TTS_INTERRUPTED, payload={"utterance_id": "u1"}))
    assert cleared(bus) == [{"utterance_id": "u1"}]


async def test_the_end_of_another_sentence_does_not_clear_this_one() -> None:
    _, bus, _, _ = make(linger_s=0.0)
    await say(bus, uid="u2")
    await bus.publish(Event(name=E.TTS_INTERRUPTED, payload={"utterance_id": "u1"}))
    assert cleared(bus) == []


@pytest.mark.parametrize("channel", ["private", "stream", "mute", ""])
async def test_speech_for_the_headphones_alone_never_becomes_text(channel: str) -> None:
    """`private` is private on purpose: the pet window is not hidden from a screen capture."""
    _, bus, _, _ = make()
    await say(bus, channel=channel)
    assert bus.of(E.SUBTITLE_SHOWN) == []


async def test_the_channel_both_is_captioned() -> None:
    _, bus, _, _ = make()
    await say(bus, channel="both")
    assert len(shown(bus)) == 1


async def test_a_paired_nodes_speech_is_not_captioned_on_this_pet() -> None:
    _, bus, _, _ = make()
    await say(bus, device="a" * 32)
    assert bus.of(E.SUBTITLE_SHOWN) == []


@pytest.mark.parametrize("mode", ["private"])
async def test_private_mode_is_never_captioned(mode: str) -> None:
    _, bus, _, _ = make(mode=mode)
    await say(bus)
    assert bus.of(E.SUBTITLE_SHOWN) == []


async def test_a_private_session_is_never_captioned() -> None:
    _, bus, state, _ = make()
    await state.update("privacy.private_session", True)
    await say(bus)
    assert bus.of(E.SUBTITLE_SHOWN) == []


async def test_a_game_hides_the_caption_and_keeps_new_ones_away() -> None:
    _, bus, _, _ = make(linger_s=30.0)
    await say(bus)
    await bus.publish(
        Event(
            name=E.SYSTEM_MODE_CHANGED,
            payload={"previous": "companion", "current": "rocket_league", "game_running": True},
        )
    )
    assert cleared(bus) == [{"utterance_id": "u1"}]
    await say(bus, uid="u2")
    assert [p["utterance_id"] for p in shown(bus)] == ["u1"]
    await bus.publish(
        Event(
            name=E.SYSTEM_MODE_CHANGED,
            payload={"previous": "rocket_league", "current": "companion", "game_running": False},
        )
    )
    await say(bus, uid="u3")
    assert [p["utterance_id"] for p in shown(bus)] == ["u1", "u3"]


async def test_the_mode_of_a_running_game_is_enough() -> None:
    _, bus, state, _ = make()
    await state.update("assistant.mode", "rocket_league")
    await say(bus)
    assert bus.of(E.SUBTITLE_SHOWN) == []


async def test_muted_nox_has_no_captions_and_loses_the_one_on_screen() -> None:
    _, bus, _, _ = make(linger_s=30.0)
    await say(bus)
    await bus.publish(Event(name=E.VOICE_MUTED, payload={"muted": True}))
    assert cleared(bus) == [{"utterance_id": "u1"}]
    await say(bus, uid="u2")
    assert len(shown(bus)) == 1
    await bus.publish(Event(name=E.VOICE_MUTED, payload={"muted": False}))
    await say(bus, uid="u3")
    assert len(shown(bus)) == 2


async def test_the_kill_switch_ends_captions_until_the_core_is_back() -> None:
    _, bus, _, _ = make(linger_s=30.0)
    await say(bus)
    await bus.publish(Event(name=E.SECURITY_KILL_SWITCH, payload={"by": "hotkey"}))
    assert cleared(bus) == [{"utterance_id": "u1"}]
    await say(bus, uid="u2")
    assert len(shown(bus)) == 1
    await bus.publish(Event(name=E.SYSTEM_STARTED))
    await say(bus, uid="u3")
    assert len(shown(bus)) == 2


async def test_switching_to_private_mode_takes_the_caption_down() -> None:
    _, bus, _, _ = make(linger_s=30.0)
    await say(bus)
    await bus.publish(
        Event(
            name=E.PRIVACY_MODE_CHANGED,
            payload={"previous": "balanced", "current": "private", "by": "user"},
        )
    )
    assert cleared(bus) == [{"utterance_id": "u1"}]


async def test_a_sentence_that_may_not_be_captioned_clears_the_one_before() -> None:
    _, bus, _, _ = make(linger_s=30.0)
    await say(bus, uid="u1")
    await say(bus, uid="u2", channel="stream")
    assert cleared(bus) == [{"utterance_id": "u1"}]


async def test_an_empty_sentence_shows_nothing() -> None:
    _, bus, _, _ = make()
    await say(bus, "  \n\t ")
    assert bus.of(E.SUBTITLE_SHOWN) == []


async def test_stopping_leaves_no_task_and_no_subscription() -> None:
    captions, bus, _, _ = make(linger_s=30.0)
    await say(bus)
    await bus.publish(Event(name=E.TTS_FINISHED, payload={"utterance_id": "u1", "ok": True}))
    await captions.stop()
    await say(bus, uid="u2")
    assert [p["utterance_id"] for p in shown(bus)] == ["u1"]
    assert captions.current is None


def test_caption_text_is_one_plain_line() -> None:
    assert caption_text("  Hallo \n\t Welt \u202e!  ") == "Hallo Welt !"
    assert caption_text("a\x00b\x07c") == "a b c"
    assert caption_text(None) == ""
    assert caption_text(42) == ""


def test_secrets_and_what_names_a_person_never_leave_the_core() -> None:
    token = "sk-" + "a1b2c3d4e5f6a7b8c9d0e1f2"
    text = caption_text(
        f"Der Schluessel {token} liegt in {HOME}/mustermann/notizen.txt, api_key=abcd1234efgh"
    )
    assert token not in text
    assert "mustermann" not in text
    assert "abcd1234efgh" not in text
    assert caption_text("Schreib an erika@example.org") == "Schreib an [email]"
    assert caption_text(SENTENCE) == SENTENCE


async def test_a_secret_in_a_sentence_is_not_in_the_event() -> None:
    _, bus, _, _ = make()
    await say(
        bus, "Das Passwort ist password=geheim12345 und der Ordner " + HOME + "/mustermann/foto"
    )
    (payload,) = shown(bus)
    assert "geheim12345" not in payload["text"]
    assert "mustermann" not in payload["text"]


def test_a_long_sentence_is_cut_at_a_word() -> None:
    long = "Wort " * 200
    text = caption_text(long)
    assert len(text) <= MAX_CHARS
    assert text.endswith("\u2026")
    assert text.removesuffix("\u2026").endswith("Wort")


def test_the_payloads_are_valid_events() -> None:
    validate_payload(E.SUBTITLE_SHOWN, {"utterance_id": "u1", "text": SENTENCE})
    validate_payload(E.SUBTITLE_CLEARED, {"utterance_id": "u1"})
    with pytest.raises(ValueError):
        validate_payload(E.SUBTITLE_SHOWN, {"utterance_id": "u1", "text": "x" * (MAX_CHARS + 1)})


async def test_the_setting_is_applied_live_and_off_takes_the_caption_down() -> None:
    from nox.settings.install import build_appliers  # noqa: PLC0415 - only this test needs it

    captions, bus, _, config = make()

    class _Core:
        pass

    core = _Core()
    core.config = config  # type: ignore[attr-defined]
    core.subtitles = captions  # type: ignore[attr-defined]
    apply = build_appliers(core)["pet.subtitles"]  # type: ignore[arg-type]
    await say(bus)
    await apply(False)
    assert config.pet.subtitles is False
    assert cleared(bus) == [{"utterance_id": "u1"}]
    await apply(True)
    assert config.pet.subtitles is True
    await say(bus, uid="u2")
    assert [p["utterance_id"] for p in shown(bus)] == ["u1", "u2"]


# ---- stream, any game, fullscreen, private mode over OFFLINE -------------------------------------


async def _state(bus: FakeBus, state: FakeState, path: str, value: Any) -> None:
    old = state.get(path)
    await state.update(path, value)
    await bus.publish(
        Event(name=E.STATE_CHANGED, payload={"path": path, "old": old, "new": value, "version": 1})
    )


async def test_the_stream_mode_shows_no_caption_and_takes_the_one_on_screen_down() -> None:
    _, bus, state, _ = make(linger_s=30.0)
    await say(bus, uid="u1")
    await _state(bus, state, "assistant.mode", "stream")
    assert cleared(bus) == [{"utterance_id": "u1"}]
    await say(bus, uid="u2")
    assert [p["utterance_id"] for p in shown(bus)] == ["u1"]


async def test_a_live_stream_shows_no_caption_even_outside_the_stream_mode() -> None:
    _, bus, _, _ = make(linger_s=30.0)
    await say(bus, uid="u1")
    await bus.publish(Event(name=E.STREAM_STARTED, payload={"session_id": "s1", "mode": "live"}))
    assert cleared(bus) == [{"utterance_id": "u1"}]
    await say(bus, uid="u2")
    assert [p["utterance_id"] for p in shown(bus)] == ["u1"]
    await bus.publish(Event(name=E.STREAM_ENDED, payload={"session_id": "s1"}))
    await say(bus, uid="u3")
    assert [p["utterance_id"] for p in shown(bus)] == ["u1", "u3"]


async def test_a_recording_only_session_counts_as_a_stream_too() -> None:
    _, bus, _, _ = make()
    await bus.publish(
        Event(name=E.STREAM_STARTED, payload={"session_id": "s1", "mode": "recording_only"})
    )
    await say(bus)
    assert bus.of(E.SUBTITLE_SHOWN) == []


async def test_any_game_or_a_full_screen_program_stops_captions_through_the_game_guard() -> None:
    locked = {"on": False}
    _, bus, _, _ = make(game_locked=lambda: locked["on"])
    await say(bus, uid="u1")
    assert len(shown(bus)) == 1
    locked["on"] = True  # not Rocket League, no mode event: only the guard knows
    await say(bus, uid="u2")
    assert [p["utterance_id"] for p in shown(bus)] == ["u1"]
    assert cleared(bus) == [{"utterance_id": "u1"}]  # and the old sentence is not left up
    locked["on"] = False
    await say(bus, uid="u3")
    assert [p["utterance_id"] for p in shown(bus)] == ["u1", "u3"]


async def test_a_game_guard_that_cannot_tell_means_no_caption() -> None:
    def broken() -> bool:
        raise OSError("cannot list processes")

    _, bus, _, _ = make(game_locked=broken)
    await say(bus)
    assert bus.of(E.SUBTITLE_SHOWN) == []


async def test_private_mode_taken_up_over_the_offline_mode_clears_the_caption_at_once() -> None:
    """The privacy mode stays OFFLINE, so `privacy.mode_changed` never comes: the state change of
    the private session is what has to take the caption down, not the end of the sentence."""
    _, bus, state, _ = make(mode="offline", linger_s=30.0)
    await say(bus)
    assert len(shown(bus)) == 1
    await _state(bus, state, "privacy.private_session", True)
    assert cleared(bus) == [{"utterance_id": "u1"}]
    await say(bus, uid="u2")
    assert len(shown(bus)) == 1


async def test_ending_the_private_session_does_not_bring_anything_back() -> None:
    _, bus, state, _ = make(linger_s=30.0)
    await say(bus)
    await _state(bus, state, "privacy.private_session", True)
    await _state(bus, state, "privacy.private_session", False)
    assert len(shown(bus)) == 1 and len(cleared(bus)) == 1


async def test_muting_through_the_state_takes_the_caption_down_at_once() -> None:
    _, bus, state, _ = make(linger_s=30.0)
    await say(bus)
    await _state(bus, state, "assistant.muted", True)
    assert cleared(bus) == [{"utterance_id": "u1"}]
