"""Nox answers to its name alone and says when it could not understand (BEF-sprache-V024, V031)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from nox.core.events import E
from nox.voice.base import Transcript
from tests.unit.core.test_feedback import make as make_feedback
from tests.unit.fakes import make_orchestrator, wait_until
from tests.unit.voice.conftest import FakeAudioInput, FakeAudioOutput, FakeStt, settle
from tests.unit.voice.test_pipeline import make_pipeline, utterance


class BrokenStt(FakeStt):
    def __init__(self) -> None:
        super().__init__()
        self.broken = True

    async def transcribe(self, *args: Any, **kwargs: Any) -> Transcript:
        if self.broken:
            raise RuntimeError("decoder failed")
        return await super().transcribe(*args, **kwargs)


async def test_the_name_alone_gets_a_tone_and_a_movement() -> None:
    _, signs, _, _, bus = make_feedback()
    await bus.fire(E.VOICE_TRANSCRIPT_READY, {"text": "", "addressed_to_nox": True})
    await wait_until(lambda: bool(signs.cues and signs.moves), what="no sign for the bare name")
    assert signs.cues == ["heard"]


async def test_words_of_others_that_are_empty_get_no_sign() -> None:
    _, signs, _, _, bus = make_feedback()
    await bus.fire(E.VOICE_TRANSCRIPT_READY, {"text": "", "addressed_to_nox": False})
    await asyncio.sleep(0.01)
    assert (signs.cues, signs.moves) == ([], [])


async def test_a_failed_recognition_after_the_key_is_reported_and_counted(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    stt = BrokenStt()
    p, rec, _ = make_pipeline(audio_in, audio_out, stt=stt)
    await p.start()
    for expected in (1, 2):
        await p.push_to_talk(True)
        audio_in.push_all(utterance())
        await settle(60)
        await p.push_to_talk(False)
        await settle(60)
        assert rec.last(E.VOICE_STT_FAILED)["failures"] == expected
    assert set(rec.last(E.VOICE_STT_FAILED)) == {"language", "failures"}

    stt.broken = False
    await p.push_to_talk(True)
    audio_in.push_all(utterance())
    await settle(60)
    await p.push_to_talk(False)
    await settle(60)
    stt.broken = True
    await p.push_to_talk(True)
    audio_in.push_all(utterance())
    await settle(60)
    await p.push_to_talk(False)
    await settle(60)
    assert rec.last(E.VOICE_STT_FAILED)["failures"] == 1
    await p.stop()


async def test_a_failed_recognition_of_talk_in_the_room_stays_quiet(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    p, rec, _ = make_pipeline(audio_in, audio_out, stt=BrokenStt())
    await p.start()
    audio_in.push_all(utterance())
    await settle(60)
    assert E.VOICE_STT_FAILED not in rec.names()
    await p.stop()


async def test_the_failure_is_said_aloud_and_help_follows_after_three() -> None:
    orch, bus, _, speaker, _ = make_orchestrator()
    orch.failure_may_speak = lambda: True
    await orch.start()
    for failures in (1, 2, 3):
        await bus.fire(E.VOICE_STT_FAILED, {"language": "de", "failures": failures})
        await wait_until(lambda n=failures: len(speaker.said) == n, what="nothing was said")
    await orch.stop()
    texts = [r.text for r in speaker.said]
    assert texts[0] == texts[1] and "nicht verstanden" in texts[0]
    assert "Mikrofon" in texts[2]


@pytest.mark.parametrize("situation", ["muted_by_rule", "safe_mode"])
async def test_the_failure_is_not_said_when_nox_has_to_be_quiet(situation: str) -> None:
    orch, bus, _, speaker, _ = make_orchestrator()
    orch.failure_may_speak = lambda: True
    await orch.start()
    if situation == "safe_mode":
        await bus.fire(E.SECURITY_KILL_SWITCH, {"by": "ui"})
    else:
        orch.failure_may_speak = lambda: False
    await bus.fire(E.VOICE_STT_FAILED, {"language": "de", "failures": 1})
    await asyncio.sleep(0.05)
    assert speaker.said == []
    await orch.stop()
