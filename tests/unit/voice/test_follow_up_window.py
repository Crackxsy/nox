"""After Nox has answered, the next sentence needs no wake word - and only that one.

The window opens when the answer to the user's own spoken request has been heard. Everything that
could let somebody else's talk through is a negative test here.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest

from nox.core.events import E, HealthStatus, validate_payload
from nox.voice.base import Channel, TtsRequest
from nox.voice.pipeline import MAX_FOLLOW_UPS_IN_A_ROW, DefaultVoicePipeline, PipelineConfig
from nox.voice.stt.wake_gate import WakeGate, WakeGateConfig
from nox.voice.vad import Segmenter
from tests.unit.voice.conftest import (
    FakeAudioInput,
    FakeAudioOutput,
    FakeStt,
    FakeTts,
    frames_of,
    noise,
    settle,
    tone,
)

WINDOW_S = 8.0


class Recorder:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, name: str, payload: dict[str, Any]) -> None:
        validate_payload(name, payload)
        self.events.append((name, payload))

    def stops(self) -> int:
        return sum(1 for n, _ in self.events if n == E.VOICE_STOP_PHRASE)

    def heard(self) -> list[tuple[str, bool, bool]]:
        return [
            (p["text"], p["addressed_to_nox"], p["follow_up"])
            for n, p in self.events
            if n == E.VOICE_TRANSCRIPT_READY
        ]


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Sentences(FakeStt):
    """One transcript per utterance, in order."""

    def __init__(self, *texts: str) -> None:
        super().__init__(texts[0])
        self.queue = list(texts)

    async def transcribe(self, *args: Any, **kwargs: Any) -> Any:
        self.text = self.queue.pop(0)
        return await super().transcribe(*args, **kwargs)


class Unsure(Sentences):
    """Like `Sentences`, but the recogniser is hardly sure of anything after the first one."""

    async def transcribe(self, *args: Any, **kwargs: Any) -> Any:
        first = len(self.queue) > 1
        heard = await super().transcribe(*args, **kwargs)
        return heard if first else heard.model_copy(update={"confidence": 0.2})


class Room:
    def __init__(
        self,
        audio_in: FakeAudioInput,
        audio_out: FakeAudioOutput,
        stt: FakeStt,
        *,
        window_s: float = WINDOW_S,
        detector: Any = None,
        **config: Any,
    ) -> None:
        self.audio_in = audio_in
        self.clock = Clock()
        self.rec = Recorder()
        self.allowed = True
        gate = WakeGate(config=WakeGateConfig(conversation_window_s=window_s), clock=self.clock)
        if detector is not None:
            gate.detector = detector
        self.pipeline = DefaultVoicePipeline(
            audio_in=audio_in,
            audio_out=audio_out,
            stt=stt,
            tts=FakeTts(),
            emit=self.rec,
            capture_allowed=lambda: self.allowed,
            config=PipelineConfig(**config),
            segmenter=Segmenter(
                sample_rate=16000, end_silence_ms=300, min_segment_ms=200, pre_roll_ms=60
            ),
            wake_gate=gate,
            clock=self.clock,
        )

    async def says(self, speech_ms: int = 600) -> None:
        frames = frames_of(np.concatenate([noise(300), tone(speech_ms), noise(500)]))
        self.audio_in.push_all(frames)
        await settle(60)

    async def answers(
        self, *, reply: bool = True, channel: Channel = Channel.PRIVATE, text: str = "Zehn Uhr."
    ) -> None:
        await self.pipeline.say(
            TtsRequest(utterance_id="turn:1", text=text, channel=channel, reply_window=reply)
        )


async def room(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput, *texts: str, **options: Any
) -> Room:
    built = Room(audio_in, audio_out, Sentences(*texts), **options)
    await built.pipeline.start()
    return built


async def test_three_follow_ups_in_a_row_need_no_wake_word(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    r = await room(
        audio_in,
        audio_out,
        "Nox wie spät ist es",
        "und in Springfield",
        "und morgen",
        "erinnere mich daran",
    )
    for _ in range(4):
        await r.says()
        await r.answers()
    assert r.rec.heard() == [
        ("wie spät ist es", True, False),
        ("und in Springfield", True, True),
        ("und morgen", True, True),
        ("erinnere mich daran", True, True),
    ]
    await r.pipeline.stop()


async def test_without_an_answer_the_next_sentence_is_not_for_nox(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    r = await room(audio_in, audio_out, "Nox wie spät ist es", "das war ein guter Save")
    await r.says()
    await r.says()
    assert r.rec.heard()[1] == ("das war ein guter Save", False, False)
    await r.pipeline.stop()


@pytest.mark.parametrize(
    ("reply", "channel"),
    [(False, Channel.PRIVATE), (True, Channel.MUTE)],
    ids=["a remark of Nox's own", "an answer nobody hears"],
)
async def test_other_speech_opens_no_window(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput, reply: bool, channel: Channel
) -> None:
    r = await room(audio_in, audio_out, "das war ein guter Save")
    await r.answers(reply=reply, channel=channel)
    await r.says()
    assert r.rec.heard() == [("das war ein guter Save", False, False)]
    await r.pipeline.stop()


async def test_a_remark_after_the_answer_closes_the_window(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    r = await room(audio_in, audio_out, "das war ein guter Save")
    await r.answers()
    await r.answers(reply=False, text="Eine Erinnerung.")
    await r.says()
    assert r.rec.heard() == [("das war ein guter Save", False, False)]
    await r.pipeline.stop()


@pytest.mark.parametrize(("after_s", "taken"), [(WINDOW_S, True), (WINDOW_S + 0.1, False)])
async def test_the_window_holds_exactly_as_long_as_it_says(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput, after_s: float, taken: bool
) -> None:
    r = await room(audio_in, audio_out, "und morgen")
    await r.answers()
    r.clock.now += after_s
    await r.says()
    assert r.rec.heard() == [("und morgen", taken, taken)]
    await r.pipeline.stop()


async def test_a_window_of_zero_seconds_is_off(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    r = await room(audio_in, audio_out, "und morgen", window_s=0.0)
    await r.answers()
    await r.says()
    assert r.rec.heard() == [("und morgen", False, False)]
    await r.pipeline.stop()


async def test_one_answer_opens_the_window_for_one_sentence_only(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    r = await room(audio_in, audio_out, "und morgen", "hast du das gesehen")
    await r.answers()
    await r.says()
    await r.says()
    assert r.rec.heard()[1] == ("hast du das gesehen", False, False)
    await r.pipeline.stop()


@pytest.mark.parametrize("interruption", ["mute", "capture gate", "kill reset", "stop"])
async def test_an_interruption_closes_the_window(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput, interruption: str
) -> None:
    r = await room(audio_in, audio_out, "und morgen")
    await r.answers()
    if interruption == "mute":
        await r.pipeline.set_muted(True)
        await r.pipeline.set_muted(False)
    elif interruption == "capture gate":
        r.allowed = False
        await r.pipeline.refresh_gate()
        r.allowed = True
        await r.pipeline.refresh_gate()
    elif interruption == "kill reset":
        await r.pipeline.reset_kill()
    else:
        await r.pipeline.interrupt(reason="user_stop")
    await r.says()
    assert r.rec.heard() == [("und morgen", False, False)]
    await r.pipeline.stop()


@pytest.mark.parametrize("phrase", ["Stopp.", "Ruhe."])
async def test_a_stop_phrase_closes_the_window_and_is_nothing_to_answer(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput, phrase: str
) -> None:
    r = await room(audio_in, audio_out, phrase, "hast du das gesehen")
    await r.answers()
    await r.says()
    await r.says()
    assert r.rec.heard() == [("hast du das gesehen", False, False)]
    await r.pipeline.stop()


async def test_a_stop_phrase_in_the_window_still_reaches_the_core(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    """Nox may still be at work behind the sentence it just said ("let me check")."""
    r = await room(audio_in, audio_out, "Stopp.")
    await r.answers()
    await r.says()
    assert r.rec.stops() == 1
    assert r.rec.heard() == []
    await r.pipeline.stop()


async def test_speech_the_recogniser_is_unsure_of_is_not_a_follow_up(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    r = Room(audio_in, audio_out, Unsure("Nox hallo", "mumpf mumpf"))
    await r.pipeline.start()
    await r.says()
    await r.answers()
    await r.says()
    assert r.rec.heard()[1] == ("mumpf mumpf", False, False)
    await r.pipeline.stop()


async def test_talk_that_never_pauses_is_not_a_follow_up(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    r = await room(audio_in, audio_out, "und jetzt die Nachrichten")
    r.pipeline.config.max_utterance_ms = 1000
    await r.answers()
    await r.says(speech_ms=3000)
    assert r.rec.heard() == [("und jetzt die Nachrichten", False, False)]
    await r.pipeline.stop()


async def test_a_sentence_begun_before_the_answer_ended_is_not_a_follow_up(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    r = await room(audio_in, audio_out, "nebenbei gesagt")
    audio_in.push_all(frames_of(np.concatenate([noise(300), tone(600)])))
    await settle(60)
    r.clock.now += 1.0
    await r.pipeline.say(
        TtsRequest(utterance_id="turn:1", text="Ja.", channel=Channel.MUTE, reply_window=True)
    )
    audio_in.push_all(frames_of(noise(500)))
    await settle(60)
    assert r.rec.heard() == [("nebenbei gesagt", False, False)]
    await r.pipeline.stop()


async def test_after_many_follow_ups_the_name_is_needed_again(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    follow_ups = [f"weiter {i}" for i in range(MAX_FOLLOW_UPS_IN_A_ROW + 1)]
    r = await room(audio_in, audio_out, "Nox hallo", *follow_ups, "Nox und jetzt", "danke")
    for _ in range(len(follow_ups) + 3):
        await r.says()
        await r.answers()
    addressed = [heard[1] for heard in r.rec.heard()]
    assert MAX_FOLLOW_UPS_IN_A_ROW == 5
    assert addressed == [True] * 6 + [False, True, True]
    await r.pipeline.stop()


class NeverFires:
    """An acoustic detector that hears no wake word, so only the windows let speech through."""

    id = "never"

    @property
    def acoustic(self) -> bool:
        return True

    def health(self) -> tuple[HealthStatus, str]:
        return HealthStatus.AVAILABLE, "fake"

    def push(self, audio: np.ndarray) -> float:
        return 0.0

    def reset(self) -> None:
        return None


async def test_a_follow_up_still_being_spoken_when_the_window_ends_is_heard(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    r = await room(audio_in, audio_out, "und wie wird es am Wochenende", detector=NeverFires())
    await r.answers()
    r.clock.now += WINDOW_S - 1.0
    audio_in.push_all(frames_of(np.concatenate([noise(300), tone(3000)])))
    await settle(200)
    r.clock.now += 5.0
    audio_in.push_all(frames_of(noise(500)))
    await settle(60)
    assert r.rec.heard() == [("und wie wird es am Wochenende", True, True)]
    await r.pipeline.stop()
