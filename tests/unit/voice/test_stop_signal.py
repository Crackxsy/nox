"""A stop phrase reaches the core whatever Nox is doing: it may still be thinking."""

from __future__ import annotations

import asyncio

import pytest

from nox.core.events import E
from nox.voice.base import TtsRequest
from tests.unit.voice.conftest import FakeAudioInput, FakeAudioOutput, FakeStt, FakeTts, settle
from tests.unit.voice.test_pipeline import make_pipeline, utterance


@pytest.mark.parametrize("require_wake_word", [False, True])
async def test_stop_while_silent_is_signalled_without_the_words(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput, require_wake_word: bool
) -> None:
    p, rec, _ = make_pipeline(
        audio_in, audio_out, stt=FakeStt("Stopp!"), require_wake_word=require_wake_word
    )
    await p.start()
    audio_in.push_all(utterance())
    await settle(60)
    assert rec.names().count(E.VOICE_STOP_PHRASE) == 1
    assert set(rec.last(E.VOICE_STOP_PHRASE)) == {"language"}
    await p.stop()


async def test_ordinary_talk_signals_no_stop(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    p, rec, _ = make_pipeline(audio_in, audio_out, stt=FakeStt("stopp den Stream nicht"))
    await p.start()
    audio_in.push_all(utterance())
    await settle(60)
    assert E.VOICE_STOP_PHRASE not in rec.names()
    await p.stop()


async def test_stop_said_over_a_sentence_that_ended_meanwhile_is_not_lost(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    """Said over "let me check": the sentence is over before the words are understood, but the
    work behind it goes on."""
    release = asyncio.Event()

    class Slow(FakeStt):
        async def transcribe(self, *args: object, **kwargs: object) -> object:
            await release.wait()
            return await super().transcribe(*args, **kwargs)

    tts = FakeTts(chunks=100, delay=0.01)
    # A barge-in level no test tone reaches: loudness alone cuts nothing off.
    p, rec, _ = make_pipeline(audio_in, audio_out, tts=tts, stt=Slow("Stopp"), barge_in_min_db=0.0)
    await p.start()
    say = asyncio.create_task(p.say(TtsRequest(utterance_id="turn:1", text="Ich schaue nach.")))
    await asyncio.sleep(0.03)
    audio_in.push_all(utterance())
    await settle(50)
    await say
    release.set()
    await settle(50)
    assert audio_out.stops == []
    assert rec.names().count(E.VOICE_STOP_PHRASE) == 1
    await p.stop()


async def test_stop_that_cuts_off_another_announcement_still_reaches_the_core(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    """The loudness rule hushes a notice before the word is understood. The notice was not the
    answer being worked on, so only the signal ends that work."""
    tts = FakeTts(chunks=100, delay=0.01)
    p, rec, _ = make_pipeline(audio_in, audio_out, tts=tts, stt=FakeStt("Stopp"))
    await p.start()
    say = asyncio.create_task(p.say(TtsRequest(utterance_id="notice", text="Ein Hinweis.")))
    await asyncio.sleep(0.03)
    audio_in.push_all(utterance())
    await settle(60)
    await say
    assert audio_out.stops == ["barge_in"]
    assert rec.names().count(E.VOICE_STOP_PHRASE) == 1
    await p.stop()
