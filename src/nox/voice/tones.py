"""Nox's own short tones, computed here: no sound file and no third-party material.

Each is one or two soft sine notes with a smooth rise and fall, quiet and shorter than a quarter
of a second. `waiting` is the quietest: it only says that something is still going on.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal, get_args

import numpy as np

__all__ = ["CUES", "SAMPLE_RATE", "Cue", "tone"]

Cue = Literal["heard", "done", "question", "error", "waiting"]
CUES: tuple[str, ...] = get_args(Cue)
SAMPLE_RATE = 24_000

#: Per cue: the peak level (full scale = 1.0) and the notes as (frequency Hz, length ms).
_NOTES: dict[str, tuple[float, tuple[tuple[float, int], ...]]] = {
    "heard": (0.08, ((659.3, 70),)),
    "done": (0.09, ((784.0, 70), (1046.5, 90))),
    "question": (0.09, ((587.3, 90), (880.0, 120))),
    "error": (0.09, ((392.0, 100), (293.7, 130))),
    "waiting": (0.045, ((523.3, 90),)),
}


@lru_cache(maxsize=len(_NOTES))
def tone(cue: str) -> bytes:
    """The cue as 16-bit mono PCM at `SAMPLE_RATE`; `KeyError` for an unknown name."""
    peak, notes = _NOTES[cue]
    parts = []
    for frequency, length_ms in notes:
        count = SAMPLE_RATE * length_ms // 1000
        time = np.arange(count) / SAMPLE_RATE
        envelope = np.sin(np.pi * np.arange(count) / (count - 1)) ** 2
        parts.append(peak * envelope * np.sin(2 * np.pi * frequency * time))
    return (np.concatenate(parts) * 32767).astype("<i2").tobytes()
