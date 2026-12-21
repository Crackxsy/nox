"""Whether the voice worker could load its engines, and how that is worded for the user.

The worker reports a word per engine in `worker.ready`, the core turns them into the `voice`
health code. The codes are fixed on purpose: `/health` needs no authentication, so an exception
text (which can carry a path) never gets in here - that is in the voice worker's log. The dashboard
words the codes (`nox.core.health_reasons`).
"""

from __future__ import annotations

import re
from typing import Literal

from nox.core.events import HealthStatus
from nox.voice.models import WHISPER_REVISIONS, WHISPER_UNPINNED, WhisperModelError

SpeechState = Literal["ok", "fallback", "none"]
#: `missing`: the speech model is not on disk. `unverified`: it has no pinned SHA-256, so Nox does
#: not load it. `corrupt`: its files differ from the pinned ones or are incomplete, so Nox does not
#: load them. `none`: it could not be loaded for another reason.
HearingState = Literal["ok", "missing", "unverified", "corrupt", "none"]

#: The `voice` health codes for the engines (`nox.core.health_reasons`); the shell reacts to them.
CANNOT_SPEAK = "cannot_speak"
CANNOT_HEAR = "cannot_hear"
CANNOT_BOTH = "cannot_speak_or_hear"
WORKER_DOWN = "worker_not_running"
#: The speech model is not on disk: Nox can download it (`SPEECH_MODEL_MISSING`), or it cannot
#: because the configured size has no pinned revision (`SPEECH_MODEL_UNSUPPORTED`).
SPEECH_MODEL_MISSING = "speech_model_missing"
SPEECH_MODEL_UNSUPPORTED = "speech_model_unsupported"
#: The speech model has no recorded SHA-256 (`SPEECH_MODEL_UNVERIFIED`), or its files do not match
#: it or are incomplete (`SPEECH_MODEL_CORRUPT`): Nox does not load it either way.
SPEECH_MODEL_UNVERIFIED = "speech_model_unverified"
SPEECH_MODEL_CORRUPT = "speech_model_corrupt"
FALLBACK_VOICE = "fallback_voice"


#: A file path of either flavour; `redact_paths` keeps only its last part.
_PATH = re.compile(r"(?:[A-Za-z]:)?[\\/](?:[^\\/\s'\"]+[\\/])+([^\\/\s'\"]+)")
_ERROR_TEXT_MAX = 200


def loggable_error(exc: BaseException) -> str:
    """An exception as the voice worker's log may carry it: the class and the message with every
    path cut down to its file name (the models folder says where the user keeps things), at most
    200 characters. A refused speech model is its fixed code and nothing else."""
    if isinstance(exc, WhisperModelError):
        return f"{type(exc).__name__}: {exc.code}"
    text = _PATH.sub(r"\1", str(exc))
    return f"{type(exc).__name__}: {text}"[:_ERROR_TEXT_MAX]


def hearing_state_for(exc: BaseException) -> HearingState:
    """The `worker.ready` word for a speech model that did not load."""
    from nox.voice.stt.faster_whisper_engine import WhisperModelMissingError  # noqa: PLC0415

    if isinstance(exc, WhisperModelMissingError):
        return "missing"
    if isinstance(exc, WhisperModelError):
        return "unverified" if exc.code == WHISPER_UNPINNED else "corrupt"
    return "none"


def _hearing_code(hearing: str, stt_model: str) -> str:
    if hearing == "unverified":
        return SPEECH_MODEL_UNVERIFIED
    if hearing == "corrupt":
        return SPEECH_MODEL_CORRUPT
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
