"""Talking over Nox: a detector trigger alone does not cut an answer off, loud speech does.

The first half drives the gate with frames; the second drives a whole pipeline with a real
segmenter, so what is pinned is the behaviour: a cough or room noise leaves the answer playing,
a sentence spoken at the microphone stops it, a key press stops it at once.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

import numpy as np
import pytest
from pydantic import ValidationError

from nox.core.events import E
from nox.voice.barge_in import (
    DEFAULT_MIN_DB,
    DEFAULT_MIN_MS,
    MAX_BARGE_DELAY_MS,
    BargeInGate,
    BargeInThreshold,
    ThresholdSource,
    is_stop_phrase,
)
from nox.voice.base import TtsRequest
from nox.voice.pipeline import DefaultVoicePipeline, PipelineConfig
from nox.voice.vad import Segmenter
from tests.unit.voice.conftest import (
    FakeAudioInput,
    FakeStt,
    FakeTts,
    frames_of,
    noise,
    settle,
    tone,
)
from tests.unit.voice.test_interrupt_generations import Events, HeldOutput

LOUD = 0.3  # about -13 dBFS: a voice at the microphone
QUIET = 0.01  # about -43 dBFS: speech-like to the detector, far below a voice at the microphone


def frame(amp: float) -> np.ndarray:
    return tone(30, amp=amp)[:480]


# ---- the gate ---------------------------------------------------------------------------------


def test_the_defaults_are_the_documented_ones() -> None:
    assert (DEFAULT_MIN_MS, DEFAULT_MIN_DB) == (180, -38.0)
    config = PipelineConfig()
    assert (config.barge_in_min_ms, config.barge_in_min_db) == (180, -38.0)


def test_loud_frames_add_up_to_the_minimum_and_it_fires_once() -> None:
    gate = BargeInGate()
    gate.arm()

    fired = [gate.observe(frame(LOUD)) for _ in range(8)]

    assert fired == [False] * 5 + [True] + [False] * 2  # 6 frames of 30 ms = 180 ms
    assert gate.armed is False  # it fired and is done


def test_quiet_frames_never_add_up() -> None:
    gate = BargeInGate()
    gate.arm()

    assert not any(gate.observe(frame(QUIET)) for _ in range(300))
    assert gate.armed and gate.loud_ms == 0  # still waiting for something that is not noise


def test_a_level_exactly_at_the_threshold_counts() -> None:
    gate = BargeInGate(min_ms=30, min_db=-20.0)
    gate.arm()
    level = np.full(480, 0.1, dtype=np.float32)  # RMS 0.1 = -20 dBFS

    assert gate.observe(level) is True
    gate.arm()
    assert gate.observe(level * 0.9) is False  # a little under it


def test_pauses_between_words_do_not_reset_the_count() -> None:
    gate = BargeInGate(min_ms=90)
    gate.arm()

    assert [gate.observe(frame(a)) for a in (LOUD, QUIET, LOUD, QUIET, LOUD)] == [
        False,
        False,
        False,
        False,
        True,
    ]


def test_nothing_fires_while_it_is_not_armed() -> None:
    gate = BargeInGate()

    assert not any(gate.observe(frame(LOUD)) for _ in range(20))


def test_disarming_forgets_what_was_counted() -> None:
    gate = BargeInGate()
    gate.arm()
    for _ in range(4):
        gate.observe(frame(LOUD))
    gate.disarm()
    gate.arm()

    assert gate.loud_ms == 0
    assert [gate.observe(frame(LOUD)) for _ in range(6)].index(True) == 5  # all over again


def test_zero_milliseconds_is_the_old_behaviour_any_detected_speech_counts() -> None:
    gate = BargeInGate(min_ms=0)
    gate.arm()

    assert gate.observe(frame(QUIET)) is True


@pytest.mark.parametrize("kwargs", [{"min_ms": -1}, {"frame_ms": 0}])
def test_nonsense_numbers_are_refused(kwargs: dict[str, int]) -> None:
    with pytest.raises(ValueError, match="min_ms"):
        BargeInGate(**kwargs)


@pytest.mark.parametrize(
    "field", [{"barge_in_min_ms": -1}, {"barge_in_min_ms": 301}, {"barge_in_min_db": 3.0}]
)
def test_the_configuration_has_sane_bounds(field: dict[str, float]) -> None:
    with pytest.raises(ValidationError):
        PipelineConfig(**field)


# ---- the pipeline -----------------------------------------------------------------------------


class Rig:
    def __init__(
        self,
        *,
        barge_threshold: ThresholdSource | None = None,
        heard_text: str = "Nox wie spät ist es",
        echo_possible: Callable[[], bool] = lambda: False,
        clock: Callable[[], float] = time.perf_counter,
        **config: object,
    ) -> None:
        self.audio_in = FakeAudioInput()
        self.out = HeldOutput()
        self.events = Events()
        self.stt = FakeStt(heard_text)
        self.pipeline = DefaultVoicePipeline(
            audio_in=self.audio_in,
            audio_out=self.out,
            stt=self.stt,
            tts=FakeTts(),
            emit=self.events,
            capture_allowed=lambda: True,
            config=PipelineConfig(**config),  # type: ignore[arg-type]
            segmenter=Segmenter(sample_rate=16000, end_silence_ms=300, min_segment_ms=200),
            barge_threshold=barge_threshold,
            echo_possible=echo_possible,
            clock=clock,
        )

    async def said(self, amp: float = QUIET) -> None:
        """A short utterance, ended by silence, and the transcription of it done."""
        await self.feed(frames_of(tone(450, amp=amp)))
        await self.feed(frames_of(noise(600)))
        for _ in range(20):
            await settle()
            if self.stt.calls:
                break
        await settle()

    async def frames_until_cut(self, amp: float = LOUD, *, limit: int = 60) -> int:
        """Feed loud frames one by one; how many it took until the answer was cut off."""
        for count, one in enumerate(frames_of(tone(30 * limit, amp=amp)), start=1):
            await self.feed([one])
            if self.out.stops:
                return count
        return 0

    async def speaking(self, text: str = "Eine lange Antwort.") -> asyncio.Task[None]:
        await self.pipeline.start()
        task = asyncio.create_task(self.pipeline.say(TtsRequest(utterance_id="s1", text=text)))
        await self.out.playing.wait()
        return task

    async def feed(self, frames: list[np.ndarray]) -> None:
        for f in frames:
            self.audio_in.push(f)
            await settle()


async def test_loud_speech_over_nox_stops_the_answer() -> None:
    rig = Rig()
    task = await rig.speaking()

    await rig.feed(frames_of(tone(600, amp=LOUD)))
    await asyncio.wait_for(task, 1)

    assert rig.out.stops == ["barge_in"]
    assert rig.events.ids(E.TTS_INTERRUPTED) == ["s1"]
    await rig.pipeline.stop()


async def test_the_answer_is_cut_when_the_speech_has_lasted_long_enough_not_before() -> None:
    rig = Rig()
    task = await rig.speaking()
    frames = frames_of(tone(600, amp=LOUD))

    # The detector opens the segment on frame 3; the frames that opened it count too, so the
    # sixth loud frame from the onset (180 ms) is the one that cuts the answer off.
    await rig.feed(frames[:5])
    assert rig.out.stops == []
    await rig.feed(frames[5:6])
    await asyncio.wait_for(task, 1)

    assert rig.out.stops == ["barge_in"]
    await rig.pipeline.stop()


async def test_quiet_room_noise_that_the_detector_takes_for_speech_leaves_the_answer_alone() -> (
    None
):
    rig = Rig()
    task = await rig.speaking()

    await rig.feed(frames_of(tone(1500, amp=QUIET)))

    assert rig.events.of(E.VOICE_INPUT_STARTED)  # the detector did open a segment
    assert rig.out.stops == [] and not task.done()  # and the answer went on
    rig.out.release.set()
    await asyncio.wait_for(task, 1)
    await rig.pipeline.stop()


async def test_a_short_loud_sound_such_as_a_cough_leaves_the_answer_alone() -> None:
    rig = Rig()
    task = await rig.speaking()

    await rig.feed(
        frames_of(tone(150, amp=LOUD))
    )  # five frames: the detector starts, the gate waits
    await rig.feed(frames_of(noise(900)))  # silence

    assert rig.events.of(E.VOICE_INPUT_STARTED)
    assert rig.out.stops == [] and not task.done()
    rig.out.release.set()
    await asyncio.wait_for(task, 1)
    await rig.pipeline.stop()


async def test_a_short_sound_does_not_count_towards_the_next_one() -> None:
    rig = Rig()
    task = await rig.speaking()
    await rig.feed(frames_of(tone(150, amp=LOUD)))
    await rig.feed(frames_of(noise(900)))  # the segment ends here, what was counted is forgotten

    await rig.feed(frames_of(tone(150, amp=LOUD)))  # a second cough

    assert rig.out.stops == []
    rig.out.release.set()
    await asyncio.wait_for(task, 1)
    await rig.pipeline.stop()


async def test_the_key_press_is_the_users_word_and_interrupts_at_once() -> None:
    rig = Rig()
    task = await rig.speaking()

    await rig.pipeline.push_to_talk(True)
    await asyncio.wait_for(task, 1)

    assert rig.out.stops == ["barge_in"]  # no frame of audio was needed
    await rig.pipeline.stop()


async def test_with_a_minimum_of_zero_any_detected_speech_interrupts_as_before() -> None:
    rig = Rig(barge_in_min_ms=0)
    task = await rig.speaking()

    await rig.feed(frames_of(tone(150, amp=QUIET)))
    await asyncio.wait_for(task, 1)

    assert rig.out.stops == ["barge_in"]
    await rig.pipeline.stop()


async def test_a_higher_threshold_asks_for_a_louder_voice() -> None:
    rig = Rig(barge_in_min_db=-5.0)
    task = await rig.speaking()

    await rig.feed(frames_of(tone(600, amp=0.1)))  # -23 dBFS: loud, but not that loud

    assert rig.out.stops == []
    rig.out.release.set()
    await asyncio.wait_for(task, 1)
    await rig.pipeline.stop()


async def test_barge_in_can_be_switched_off() -> None:
    rig = Rig(barge_in=False)
    task = await rig.speaking()

    await rig.feed(frames_of(tone(600, amp=LOUD)))
    await rig.pipeline.push_to_talk(True)

    assert rig.out.stops == []
    rig.out.release.set()
    await asyncio.wait_for(task, 1)
    await rig.pipeline.stop()


async def test_speech_that_began_before_nox_spoke_is_not_talked_over() -> None:
    """The user is already talking when Nox begins to answer something else: not a barge-in."""
    rig = Rig()
    await rig.pipeline.start()
    await rig.feed(frames_of(tone(300, amp=LOUD)))  # the segment opens with no speech to talk over
    task = asyncio.create_task(
        rig.pipeline.say(TtsRequest(utterance_id="s1", text="Eine Erinnerung."))
    )
    await rig.out.playing.wait()

    await rig.feed(frames_of(tone(600, amp=LOUD)))

    assert rig.out.stops == []
    rig.out.release.set()
    await asyncio.wait_for(task, 1)
    await rig.pipeline.stop()


async def test_an_interruption_that_already_happened_is_not_repeated_by_the_same_speech() -> None:
    rig = Rig()
    task = await rig.speaking()
    await rig.feed(frames_of(tone(600, amp=LOUD)))
    await asyncio.wait_for(task, 1)

    await rig.feed(frames_of(tone(600, amp=LOUD)))  # the user is still talking

    assert rig.out.stops == ["barge_in"]  # once
    await rig.pipeline.stop()


# ---- one decision point: a stricter rule from elsewhere --------------------------------------

#: What a rule for loudspeakers asks for: louder and longer than the default.
LOUDSPEAKER = BargeInThreshold(min_ms=240, min_db=-30.0)
BETWEEN = 0.028  # about -34 dBFS: above the default -38, under the loudspeaker rule's -30
FRAME_MS = 30


def loudspeakers() -> BargeInThreshold:
    return LOUDSPEAKER


def test_two_rules_make_one_threshold_the_stricter_value_of_each() -> None:
    ours = BargeInThreshold(min_ms=180, min_db=-38.0)

    assert ours.stricter(LOUDSPEAKER) == BargeInThreshold(min_ms=240, min_db=-30.0)
    assert ours.stricter(BargeInThreshold(min_ms=90, min_db=-50.0)) == ours
    assert ours.stricter(BargeInThreshold(min_ms=0, min_db=-90.0, by_voice=False)).by_voice is False


async def test_without_another_rule_the_answer_is_cut_180_ms_after_the_onset() -> None:
    rig = Rig()
    task = await rig.speaking()

    frames = await rig.frames_until_cut()
    await asyncio.wait_for(task, 1)

    assert frames * FRAME_MS == 180
    await rig.pipeline.stop()


async def test_the_stricter_rule_applies_once_not_one_after_the_other() -> None:
    """A rule of 240 ms in the detector in front of this gate's 180 ms would make about half a
    second. Handed to the gate instead, the decision comes 240 ms after the onset."""
    rig = Rig(barge_threshold=loudspeakers)
    task = await rig.speaking()

    frames = await rig.frames_until_cut()
    await asyncio.wait_for(task, 1)

    assert frames * FRAME_MS == 240 <= MAX_BARGE_DELAY_MS
    await rig.pipeline.stop()


async def test_whatever_a_rule_asks_for_the_decision_takes_at_most_300_ms() -> None:
    rig = Rig(barge_threshold=lambda: BargeInThreshold(min_ms=2000, min_db=-30.0))
    task = await rig.speaking()

    frames = await rig.frames_until_cut()
    await asyncio.wait_for(task, 1)

    assert frames * FRAME_MS == MAX_BARGE_DELAY_MS == 300
    await rig.pipeline.stop()


async def test_what_passes_the_default_but_not_the_stricter_rule_leaves_the_answer_alone() -> None:
    default, strict = Rig(), Rig(barge_threshold=loudspeakers)
    first = await default.speaking()
    assert await default.frames_until_cut(BETWEEN) > 0  # loud enough for the default
    await first

    second = await strict.speaking()
    assert await strict.frames_until_cut(BETWEEN, limit=20) == 0

    strict.out.release.set()
    await second
    await default.pipeline.stop()
    await strict.pipeline.stop()


async def test_a_rule_that_says_nothing_or_breaks_leaves_the_default_in_force() -> None:
    def broken() -> BargeInThreshold:
        raise OSError("cannot read the output device")

    for source in (lambda: None, broken):
        rig = Rig(barge_threshold=source)
        task = await rig.speaking()

        assert await rig.frames_until_cut() * FRAME_MS == 180
        await task
        await rig.pipeline.stop()


# ---- what never waits for the gate ------------------------------------------------------------


def no_voice() -> BargeInThreshold:
    return BargeInThreshold(min_ms=0, min_db=-90.0, by_voice=False)


async def test_half_duplex_cuts_nothing_by_voice() -> None:
    rig = Rig(barge_threshold=no_voice)
    task = await rig.speaking()

    assert await rig.frames_until_cut(limit=40) == 0

    rig.out.release.set()
    await asyncio.wait_for(task, 1)
    await rig.pipeline.stop()


async def test_push_to_talk_interrupts_at_once_whatever_the_rule_says() -> None:
    rig = Rig(barge_threshold=no_voice)
    task = await rig.speaking()

    await rig.pipeline.push_to_talk(True)
    await asyncio.wait_for(task, 1)

    assert rig.out.stops == ["barge_in"]
    await rig.pipeline.stop()


async def test_the_kill_phrase_acts_whatever_the_rule_says() -> None:
    rig = Rig(barge_threshold=no_voice, heard_text="Nox Notaus")
    task = await rig.speaking()

    await rig.said(LOUD)
    await asyncio.wait_for(task, 1)

    assert rig.out.stops == ["kill_phrase"]
    assert rig.events.of(E.VOICE_KILL_PHRASE)
    await rig.pipeline.stop()


@pytest.mark.parametrize("heard", ["Stopp", "Nox, stop.", "Halt!", "Sei still."])
async def test_a_stop_phrase_hushes_nox_even_when_the_loudness_rule_said_no(heard: str) -> None:
    rig = Rig(heard_text=heard)
    task = await rig.speaking()

    await rig.said(QUIET)  # too quiet for the gate: only the words can do it
    await asyncio.wait_for(task, 1)

    assert rig.out.stops == ["barge_in"]
    assert rig.events.of(E.VOICE_TRANSCRIPT_READY) == []  # nothing for the model to answer
    await rig.pipeline.stop()


async def test_a_request_that_begins_with_stop_is_not_a_stop_phrase() -> None:
    rig = Rig(heard_text="Nox, stoppe den Stream")
    task = await rig.speaking()

    await rig.said(QUIET)

    assert rig.out.stops == [] and rig.events.of(E.VOICE_TRANSCRIPT_READY)
    rig.out.release.set()
    await asyncio.wait_for(task, 1)
    await rig.pipeline.stop()


async def test_stop_said_while_nox_is_silent_is_an_ordinary_request() -> None:
    rig = Rig(heard_text="Stopp")
    await rig.pipeline.start()

    await rig.said(LOUD)

    assert rig.out.stops == []
    assert rig.events.of(E.VOICE_TRANSCRIPT_READY)
    await rig.pipeline.stop()


async def test_with_barge_in_switched_off_a_stop_phrase_does_not_interrupt() -> None:
    rig = Rig(barge_in=False, heard_text="Stopp")
    task = await rig.speaking()

    await rig.said(LOUD)

    assert rig.out.stops == []
    rig.out.release.set()
    await asyncio.wait_for(task, 1)
    await rig.pipeline.stop()


@pytest.mark.parametrize(
    "text",
    ["Stopp", "stop!", "STOPP.", "Nox, stop.", "Hey Nox, stopp!", "Halt", "Sei still.", "Ruhe!"],
)
def test_stop_phrases(text: str) -> None:
    assert is_stop_phrase(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "Stopp den Stream",
        "stop the music",
        "Nox, stoppe den Timer",
        "halt mal die Klappe bitte",
        "Notaus",
        "Nox",
        "",
        "Wie spät ist es",
    ],
)
def test_other_utterances_are_not_stop_phrases(text: str) -> None:
    assert is_stop_phrase(text) is False


async def test_a_looser_rule_from_elsewhere_loosens_nothing() -> None:
    rig = Rig(barge_threshold=lambda: BargeInThreshold(min_ms=0, min_db=-90.0))
    task = await rig.speaking()
    assert await rig.frames_until_cut(QUIET, limit=20) == 0  # still not loud enough

    rig.out.release.set()
    await asyncio.wait_for(task, 1)
    await rig.pipeline.stop()
    second = Rig(barge_threshold=lambda: BargeInThreshold(min_ms=0, min_db=-90.0))
    again = await second.speaking()

    assert await second.frames_until_cut() * FRAME_MS == 180  # and still not any sooner
    await again
    await second.pipeline.stop()


async def test_a_loud_stop_phrase_interrupts_once() -> None:
    """The loudness rule cuts the answer first; the words, transcribed later, do not cut again."""
    rig = Rig(heard_text="Stopp")
    task = await rig.speaking()

    await rig.said(LOUD)
    await asyncio.wait_for(task, 1)

    assert rig.out.stops == ["barge_in"]
    assert rig.events.of(E.VOICE_TRANSCRIPT_READY) == []
    await rig.pipeline.stop()


async def test_a_late_stop_phrase_does_not_cut_what_was_said_afterwards() -> None:
    """The stop was said over an answer that something else has ended meanwhile: the sentence
    that plays when the words are finally understood is not the one the user meant."""
    rig = Rig(heard_text="Stopp")
    rig.stt.delay = 0.0
    task = await rig.speaking()
    gate = asyncio.Event()
    transcribe = rig.stt.transcribe

    async def slow(audio: np.ndarray, sample_rate: int, *, language: str = "auto") -> object:
        await gate.wait()
        return await transcribe(audio, sample_rate, language=language)

    rig.stt.transcribe = slow  # type: ignore[method-assign,assignment]
    await rig.feed(frames_of(tone(450, amp=QUIET)))
    await rig.feed(frames_of(noise(600)))  # the segment is over, its words are not known yet
    await rig.pipeline.interrupt(reason="new_input")
    await asyncio.wait_for(task, 1)
    rig.out.playing.clear()
    later = asyncio.create_task(
        rig.pipeline.say(TtsRequest(utterance_id="s2", text="Etwas Neues."))
    )
    await rig.out.playing.wait()

    gate.set()
    for _ in range(10):
        await settle()

    assert rig.out.stops == ["new_input"] and not later.done()
    rig.out.release.set()
    await later
    await rig.pipeline.stop()
