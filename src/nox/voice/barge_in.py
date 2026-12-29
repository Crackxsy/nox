"""When speech from the microphone cuts Nox off - the one place that decides it.

The voice detector opens a segment after about 90 ms of speech-like frames. That is quick, which is
right for listening - and wrong as the only condition for cutting off a spoken answer: a cough, a
door, a keyboard, the room's noise or the tail of Nox's own voice coming back through the speakers
all open segments. If every segment start ended the answer, one such sound would silence the whole
turn, and the user would never know why Nox stopped.

`BargeInGate` asks for more before it says yes: from the onset of the segment (the frames the
detector needed to open it included) it adds up the time of the frames that are clearly loud (at or
above `min_db`), and when that adds up to `min_ms` it is a barge-in. The two numbers are
configurable (`voice.barge_in_min_ms`, `voice.barge_in_min_db`):

* 180 ms: a click or a short cough is over before it, a word such as "stop" is not (about 300 ms),
  so the answer is cut about a fifth of a second after the user starts to speak.
* -38 dBFS: a voice at a normal distance from a headset or desk microphone is roughly -30 to -20
  dBFS there, room noise -60 to -45. A quiet echo of Nox's own output stays under it; a loud echo
  through loudspeakers does not, and removing it is a separate job.

**One decision, one threshold.** Another part of the input side may know that the situation asks
for more - Nox playing over loudspeakers, so that its own voice comes back at the microphone. It
must not add a delay of its own in front of this gate (in the detector, say): two rules in a row
add up their delays and a short "stop" falls through both. It passes a `ThresholdSource` instead:
a callable that returns the stricter `BargeInThreshold` that applies right now, or None. The gate
takes the stricter value of each of the two, once, and never waits for more than
`MAX_BARGE_DELAY_MS` of loud speech, whatever the source asks for. A source that wants no
interruption by voice at all (half duplex) returns `by_voice=False`. The detector itself must keep
opening segments while Nox speaks, whatever the threshold says, because the spoken kill phrase and
the stop phrase are recognised from those segments.

Three things never wait for this gate: pressing push-to-talk (the key is the user saying so), the
kill phrase, and a stop phrase (`is_stop_phrase`) - the last two act as soon as the words are
transcribed.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from nox.voice._logging import get_logger
from nox.voice.engine_status import loggable_error
from nox.voice.stt.wake_word import GREETINGS, is_wake_token, normalize
from nox.voice.vad import frame_rms_db

log = get_logger(__name__)

#: See the module docstring for why these two values.
DEFAULT_MIN_MS = 180
DEFAULT_MIN_DB = -38.0
#: The longest the gate ever asks for: this much loud speech cuts the answer off, whatever the
#: configuration or a `ThresholdSource` asks for.
MAX_BARGE_DELAY_MS = 300

#: Whole utterances that mean "stop talking". Only the whole utterance counts (after a greeting and
#: the wake word): "stop the stream" is a request, not a way to hush Nox.
STOP_PHRASES: frozenset[tuple[str, ...]] = frozenset(
    {
        ("stopp",),
        ("stop",),
        ("halt",),
        ("stopp", "stopp"),
        ("stop", "stop"),
        ("sei", "still"),
        ("ruhe",),
        ("stop", "it"),
        ("be", "quiet"),
        ("abbrechen",),
        ("abbruch",),
        ("brich", "ab"),
        ("cancel",),
    }
)


@dataclass(frozen=True, slots=True)
class BargeInThreshold:
    """How much loud speech cuts an answer off."""

    min_ms: int
    min_db: float
    #: False: no interruption by voice right now (push-to-talk and the spoken phrases still work).
    by_voice: bool = True

    def stricter(self, other: BargeInThreshold) -> BargeInThreshold:
        """The stricter value of each of the two: one threshold, never one after the other."""
        return BargeInThreshold(
            min_ms=max(self.min_ms, other.min_ms),
            min_db=max(self.min_db, other.min_db),
            by_voice=self.by_voice and other.by_voice,
        )


#: Asked when a segment opens over Nox's speech: the stricter rule in force now, or None.
ThresholdSource = Callable[[], BargeInThreshold | None]


def is_stop_phrase(text: str, *, wake_word: str = "Nox") -> bool:
    """Whether the whole utterance asks Nox to stop talking ("Stopp", "Nox, stop")."""
    tokens = normalize(text).split()
    while tokens and tokens[0] in GREETINGS:
        tokens = tokens[1:]
    if tokens and is_wake_token(tokens[0], name=wake_word.lower()):
        tokens = tokens[1:]
    return tuple(tokens) in STOP_PHRASES


class BargeInGate:
    """Adds up the loud speech of one open segment and says when it is long enough."""

    def __init__(
        self,
        *,
        min_ms: int = DEFAULT_MIN_MS,
        min_db: float = DEFAULT_MIN_DB,
        frame_ms: int = 30,
        environment: ThresholdSource | None = None,
    ) -> None:
        if min_ms < 0 or frame_ms < 1:
            raise ValueError("min_ms must not be negative and frame_ms must be positive")
        self._base = BargeInThreshold(min_ms=min(min_ms, MAX_BARGE_DELAY_MS), min_db=min_db)
        self._environment = environment
        self._threshold = self._base
        self._frame_ms = frame_ms
        self._armed = False
        self._loud_ms = 0

    @property
    def armed(self) -> bool:
        return self._armed

    @property
    def loud_ms(self) -> int:
        return self._loud_ms

    @property
    def threshold(self) -> BargeInThreshold:
        """The threshold in force for the segment the gate was last armed for."""
        return self._threshold

    def arm(self) -> None:
        """A segment opened while Nox was speaking: settle the threshold and start adding up."""
        self._threshold = self._resolve()
        self._armed = True
        self._loud_ms = 0

    def _resolve(self) -> BargeInThreshold:
        if self._environment is None:
            return self._base
        try:
            extra = self._environment()
        except Exception as exc:  # noqa: BLE001 - a broken source must not break interrupting
            log.warning("voice.barge_threshold_failed", error=loggable_error(exc))
            return self._base
        if extra is None:
            return self._base
        combined = self._base.stricter(extra)
        return BargeInThreshold(
            min_ms=min(combined.min_ms, MAX_BARGE_DELAY_MS),
            min_db=combined.min_db,
            by_voice=combined.by_voice,
        )

    def disarm(self) -> None:
        """The segment ended, or nothing is being said any more: stop looking."""
        self._armed = False
        self._loud_ms = 0

    def observe(self, frame: np.ndarray) -> bool:
        """Count `frame`; True exactly once, on the frame that makes the speech long enough."""
        if not self._armed or not self._threshold.by_voice:
            return False
        if frame_rms_db(frame) >= self._threshold.min_db:
            self._loud_ms += self._frame_ms
        if self._loud_ms >= self._threshold.min_ms:
            self.disarm()
            return True
        return False
