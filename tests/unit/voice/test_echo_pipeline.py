"""Echo protection at work: a stricter barge-in, a detector that stays open, own words dropped.

Everything here is fakes: no sound device is opened and nothing is played.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from nox.core.config.assistant import VoiceConfig
from nox.core.events import E
from nox.voice.barge_in import BargeInThreshold
from nox.voice.echo import EchoGuard, EchoMode, EchoParams, OutputKind
from nox.voice.echo_text import SpokenLog, Verdict, judge
from nox.worker import main as worker_main
from tests.unit.voice.conftest import frames_of, noise, settle, tone
from tests.unit.voice.test_barge_in import LOUD, QUIET, Rig

SAID = "Heute ist das Wetter in der Stadt ziemlich wechselhaft."


class Probe:
    def __init__(self, kind: OutputKind) -> None:
        self.answer = kind
        self.asked = 0

    def kind(self, device: str) -> OutputKind:
        self.asked += 1
        return self.answer


def guard_for(kind: OutputKind, mode: EchoMode = EchoMode.AUTO) -> EchoGuard:
    guard = EchoGuard(params=EchoParams(mode=mode), probe=Probe(kind))
    guard.detect()
    return guard


def loudspeaker_rig(heard: str, *, mode: EchoMode = EchoMode.AUTO, **kwargs: Any) -> Rig:
    guard = guard_for(OutputKind.LOUDSPEAKER, mode)
    return Rig(
        barge_threshold=guard.barge_threshold,
        echo_possible=lambda: True,
        heard_text=heard,
        require_wake_word=False,
        **kwargs,
    )


async def stop(rig: Rig, task: asyncio.Task[None]) -> None:
    rig.out.release.set()
    await task
    await rig.pipeline.stop()


def transcripts(rig: Rig) -> list[str]:
    return [p["text"] for name, p in rig.events.items if name == E.VOICE_TRANSCRIPT_READY]


# ---- the rule handed to the barge-in gate ----------------------------


@pytest.mark.parametrize("kind", [OutputKind.LOUDSPEAKER, OutputKind.UNKNOWN])
def test_over_loudspeakers_the_gate_is_asked_for_a_louder_longer_voice(kind: OutputKind) -> None:
    assert guard_for(kind).barge_threshold() == BargeInThreshold(min_ms=240, min_db=-30.0)


@pytest.mark.parametrize("kind", [OutputKind.HEADPHONES, OutputKind.SILENT])
def test_without_an_echo_path_the_default_stays(kind: OutputKind) -> None:
    assert guard_for(kind).barge_threshold() is None


def test_half_duplex_lets_no_voice_cut_nox_off() -> None:
    threshold = guard_for(OutputKind.LOUDSPEAKER, EchoMode.HALF_DUPLEX).barge_threshold()
    assert threshold is not None and threshold.by_voice is False


def test_asking_for_the_rule_changes_nothing_and_looks_at_nothing() -> None:
    probe = Probe(OutputKind.LOUDSPEAKER)
    spawned: list[object] = []
    guard = EchoGuard(probe=probe, spawn=spawned.append)
    before = dict(vars(guard))
    first = guard.barge_threshold()
    assert guard.barge_threshold() == first
    assert vars(guard) == before and probe.asked == 0 and spawned == []


# ---- a quiet stop is not lost ----------------------------


@pytest.mark.parametrize("mode", [EchoMode.AUTO, EchoMode.HALF_DUPLEX])
@pytest.mark.parametrize("heard", ["Stopp", "Nox, stopp.", "Halt"])
async def test_a_quiet_stop_over_loudspeakers_still_stops_the_answer(
    heard: str, mode: EchoMode
) -> None:
    rig = loudspeaker_rig(heard, mode=mode)
    task = await rig.speaking(SAID)
    await rig.said(amp=QUIET)
    assert rig.stt.calls, "the segment must open and be transcribed while Nox speaks"
    assert rig.out.stops == ["barge_in"]
    await stop(rig, task)


async def test_a_quiet_kill_phrase_over_loudspeakers_still_acts() -> None:
    rig = loudspeaker_rig("Nox Notaus")
    task = await rig.speaking(SAID)
    await rig.said(amp=QUIET)
    assert rig.out.stops == ["kill_phrase"]
    await stop(rig, task)


@pytest.mark.parametrize(
    ("heard", "reason"),
    [
        ("heute ist das Wetter stopp", "barge_in"),
        ("heute ist das Wetter in der Stadt Nox Notaus", "kill_phrase"),
    ],
)
async def test_stop_and_kill_words_inside_the_echo_are_not_thrown_away_with_it(
    heard: str, reason: str
) -> None:
    rig = loudspeaker_rig(heard)
    task = await rig.speaking(SAID)
    await rig.said(amp=QUIET)
    assert rig.out.stops == [reason]
    assert transcripts(rig) == []
    await stop(rig, task)


# ---- Nox's own words ----------------------------


async def test_noxs_own_words_are_not_a_request() -> None:
    rig = loudspeaker_rig("das Wetter in der Stadt ziemlich wechselhaft")
    task = await rig.speaking(SAID)
    await rig.said(amp=QUIET)
    assert rig.stt.calls and transcripts(rig) == [] and rig.out.stops == []
    await stop(rig, task)


async def test_what_the_user_says_over_nox_still_arrives() -> None:
    rig = loudspeaker_rig("mach bitte das Licht an")
    task = await rig.speaking(SAID)
    await rig.said(amp=QUIET)
    assert transcripts(rig) == ["mach bitte das Licht an"]
    await stop(rig, task)


async def test_without_an_echo_path_nothing_is_compared() -> None:
    rig = Rig(heard_text="das Wetter in der Stadt", require_wake_word=False)
    task = await rig.speaking(SAID)
    await rig.said(amp=QUIET)
    assert transcripts(rig) == ["das Wetter in der Stadt"]
    await stop(rig, task)


@pytest.mark.parametrize(("later_s", "expected"), [(0.2, 0), (5.0, 1)])
async def test_the_echo_is_still_recognised_just_after_nox_stopped_but_not_later(
    later_s: float, expected: int
) -> None:
    now = [100.0]
    rig = loudspeaker_rig("das Wetter in der Stadt", clock=lambda: now[0])
    task = await rig.speaking(SAID)
    rig.out.release.set()
    await task
    now[0] += later_s
    await rig.said(amp=QUIET)
    for _ in range(5):
        await settle()
    assert len(transcripts(rig)) == expected
    await rig.pipeline.stop()


async def test_the_key_press_is_the_users_word_even_when_it_repeats_nox() -> None:
    rig = loudspeaker_rig("das Wetter in der Stadt")
    task = await rig.speaking(SAID)
    await rig.pipeline.push_to_talk(True)
    await rig.feed(frames_of(tone(450, amp=LOUD)))
    await rig.pipeline.push_to_talk(False)
    await rig.feed(frames_of(noise(300)))
    for _ in range(20):
        await settle()
    assert transcripts(rig) == ["das Wetter in der Stadt"]
    await stop(rig, task)


# ---- the comparison itself ----------------------------


def own(*sentences: str) -> tuple[tuple[str, ...], ...]:
    log = SpokenLog()
    for sentence in sentences:
        log.started(sentence, sentence)
    return log.since(0.0)


@pytest.mark.parametrize(
    ("heard", "verdict"),
    [
        (SAID, Verdict.ECHO),
        ("Wetter in der Stadt", Verdict.ECHO),
        ("das Wetter in Berlin", Verdict.ECHO),  # three of four words: one misheard
        ("das Wetter bitte nicht", Verdict.USER),  # two of them are not enough
        ("in der Stadt", Verdict.ECHO),
        ("der Stadt", Verdict.USER),  # too short to say anything
        ("wie wird das Wetter in der Stadt morgen früh wohl sein", Verdict.USER),
        ("Stadt der in Wetter", Verdict.USER),  # the words, not what was said
        ("das Wetter in der Stadt sei still", Verdict.STOP),
        ("Ruhe das Wetter in der Stadt", Verdict.STOP),
        ("heute Wetter Stadt", Verdict.USER),  # single words scattered through it
        ("", Verdict.USER),
    ],
)
def test_what_counts_as_noxs_own_words(heard: str, verdict: Verdict) -> None:
    assert judge(heard, own(SAID)) is verdict


def test_a_stop_word_nox_said_itself_stops_nothing() -> None:
    said = "Sag einfach stopp, wenn es dir reicht."
    assert judge("einfach stopp wenn es dir reicht", own(said)) is Verdict.ECHO


def test_a_transcript_may_span_two_sentences_in_either_form() -> None:
    log = SpokenLog()
    log.started("Der Timer läuft.", "Der Timer läuft.")
    log.started("Noch 10 Minuten.", "Noch zehn Minuten.")
    words = log.since(0.0)
    assert judge("Timer läuft noch 10 Minuten", words) is Verdict.ECHO
    assert judge("Timer läuft noch zehn Minuten", words) is Verdict.ECHO


def test_only_sentences_heard_since_the_moment_count_and_only_the_last_ones() -> None:
    log = SpokenLog(keep=2)
    first = log.started("eins", "eins")
    first.ended_at = 5.0
    second = log.started("zwei", "zwei")
    second.ended_at = 9.0
    assert log.since(5.0) == (("eins", "zwei"),)
    assert log.since(5.1) == (("zwei",),)
    assert log.since(9.1) == ()
    log.started("drei", "drei")
    assert log.since(0.0) == (("zwei", "drei"),)


# ---- the worker hands both to the pipeline ----------------------------------------------------


async def test_the_worker_gives_the_pipeline_the_rule_and_the_echo_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chain = SimpleNamespace(
        segmenter=object(),
        guard=SimpleNamespace(barge_threshold=lambda: None),
        echo_possible=lambda: True,
    )
    built: dict[str, Any] = {}

    class Engine:
        async def load(self) -> None:
            return None

    class Worker:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs, self.stt, self.tts = kwargs, None, None

        async def run(self) -> None:
            await self.kwargs["component_loader"](VoiceConfig())
            self.kwargs["pipeline_factory"](object(), lambda: True, VoiceConfig())

    async def load_tts(tts: Any, cfg: Any) -> Any:
        return tts

    components = {
        "stt": Engine(),
        "tts": Engine(),
        "audio_in": SimpleNamespace(sample_rate=16000),
        "audio_out": object(),
    }
    monkeypatch.setattr("nox.ipc.client.IpcClient", lambda *a, **k: object())
    monkeypatch.setattr(worker_main, "VoiceWorker", Worker)
    monkeypatch.setattr(worker_main, "build_components", lambda cfg, service: components)
    monkeypatch.setattr(worker_main, "load_tts", load_tts)
    monkeypatch.setattr(worker_main, "build_capture_chain", lambda *a, **k: chain)
    monkeypatch.setattr(worker_main, "build_wake_gate", lambda cfg: None)
    monkeypatch.setattr(worker_main, "DefaultVoicePipeline", lambda **kw: built.update(kw))

    assert await worker_main.run_worker("voice", "ws://example.invalid", "t", VoiceConfig()) == 0

    assert built["barge_threshold"] is chain.guard.barge_threshold
    assert built["echo_possible"] is chain.echo_possible
    assert built["segmenter"] is chain.segmenter
    assert built["config"].echo_tail_ms == VoiceConfig().echo.tail_ms
