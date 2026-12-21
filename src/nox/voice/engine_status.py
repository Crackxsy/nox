"""Whether the voice worker could load its engines, and how that is worded for the user.

The worker reports a word per engine in `worker.ready`, the core turns them into the `voice`
health code. The codes are fixed on purpose: `/health` needs no authentication, so an exception
text (which can carry a path) never gets in here - that is in the voice worker's log. The dashboard
words the codes (`nox.core.health_reasons`).
"""

from __future__ import annotations

from typing import Literal

from nox.core.events import HealthStatus
from nox.voice.models import WHISPER_REVISIONS

SpeechState = Literal["ok", "fallback", "none"]
#: `missing`: the speech model is not on disk. `none`: it could not be loaded for another reason.
HearingState = Literal["ok", "missing", "none"]

#: The `voice` health codes for the engines (`nox.core.health_reasons`); the shell reacts to them.
CANNOT_SPEAK = "cannot_speak"
CANNOT_HEAR = "cannot_hear"
CANNOT_BOTH = "cannot_speak_or_hear"
WORKER_DOWN = "worker_not_running"
#: The speech model is not on disk: Nox can download it (`SPEECH_MODEL_MISSING`), or it cannot
#: because the configured size has no pinned revision (`SPEECH_MODEL_UNSUPPORTED`).
SPEECH_MODEL_MISSING = "speech_model_missing"
SPEECH_MODEL_UNSUPPORTED = "speech_model_unsupported"
FALLBACK_VOICE = "fallback_voice"


def _hearing_code(hearing: str, stt_model: str) -> str:
    if hearing != "missing":
        return CANNOT_HEAR
    return SPEECH_MODEL_MISSING if stt_model in WHISPER_REVISIONS else SPEECH_MODEL_UNSUPPORTED


def engine_health(
    speech: str, hearing: str, stt_model: str = ""
) -> tuple[HealthStatus, str] | None:
    """The `voice` health code for what the engines can do; None when there is nothing to say.

    Why an engine did not load is in the voice worker's log and in `nox doctor`."""
    deaf = hearing != "ok"
    if speech == "none":
        if deaf:
            return HealthStatus.UNAVAILABLE, CANNOT_BOTH
        return HealthStatus.LIMITED, CANNOT_SPEAK
    if deaf:
        return HealthStatus.LIMITED, _hearing_code(hearing, stt_model)
    if speech == "fallback":
        return HealthStatus.LIMITED, FALLBACK_VOICE
    return None
