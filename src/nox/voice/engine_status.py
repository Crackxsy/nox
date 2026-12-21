"""Whether the voice worker could load its engines, and how that is worded for the user.

The worker reports a word per engine in `worker.ready`, the core turns them into the `voice`
health line. The sentences are fixed on purpose: `/health` needs no authentication, so an
exception text (which can carry a path) never gets in here - that is in the voice worker's log.
"""

from __future__ import annotations

from typing import Literal

from nox.core.events import HealthStatus
from nox.voice.models import WHISPER_REVISIONS, WHISPER_UNPINNED, WhisperModelError

SpeechState = Literal["ok", "fallback", "none"]
#: `missing`: the speech model is not on disk. `unverified`: it has no pinned SHA-256, so Nox does
#: not load it. `corrupt`: its files differ from the pinned ones or are incomplete, so Nox does not
#: load them. `none`: it could not be loaded for another reason.
HearingState = Literal["ok", "missing", "unverified", "corrupt", "none"]

CANNOT_SPEAK = "cannot speak"
CANNOT_HEAR = "cannot hear"
CANNOT_BOTH = "cannot speak and cannot hear"
WORKER_DOWN = "worker not running"

_SEE_LOG = "`nox doctor` and the voice log say why"


def hearing_state_for(exc: BaseException) -> HearingState:
    """The `worker.ready` word for a speech model that did not load."""
    from nox.voice.stt.faster_whisper_engine import WhisperModelMissingError  # noqa: PLC0415

    if isinstance(exc, WhisperModelMissingError):
        return "missing"
    if isinstance(exc, WhisperModelError):
        return "unverified" if exc.code == WHISPER_UNPINNED else "corrupt"
    return "none"


def _hearing_detail(hearing: str, stt_model: str) -> str:
    if hearing == "unverified":
        return (
            f"the speech model '{stt_model}' has no recorded SHA-256, so Nox does not load it; "
            "choose tiny, base or small in Settings -> Voice and download it there"
        )
    if hearing == "corrupt":
        return (
            f"the files of the speech model '{stt_model}' do not match their recorded SHA-256 "
            "(or are incomplete) and are not used; download it again in the dashboard "
            "(Settings -> Voice), then restart Nox"
        )
    if hearing != "missing":
        return f"speech recognition did not load; {_SEE_LOG}"
    if stt_model in WHISPER_REVISIONS:
        return (
            f"the speech model '{stt_model}' is not installed; download it in the dashboard "
            "(Settings -> Voice), then restart Nox"
        )
    return (
        f"the speech model '{stt_model}' is not installed and Nox cannot download it; choose "
        "tiny, base or small in Settings -> Voice and download it there"
    )


def engine_health(
    speech: str, hearing: str, stt_model: str = ""
) -> tuple[HealthStatus, str] | None:
    """The `voice` health line for what the engines can do; None when there is nothing to say."""
    deaf = hearing != "ok"
    if speech == "none":
        no_voice = f"no voice loaded ({_SEE_LOG})"
        if deaf:
            detail = f"{no_voice}; {_hearing_detail(hearing, stt_model)}"
            return HealthStatus.UNAVAILABLE, f"{CANNOT_BOTH}: {detail}"
        return HealthStatus.LIMITED, f"{CANNOT_SPEAK}: {no_voice}"
    if deaf:
        return HealthStatus.LIMITED, f"{CANNOT_HEAR}: {_hearing_detail(hearing, stt_model)}"
    if speech == "fallback":
        return (
            HealthStatus.LIMITED,
            f"speaking with the fallback voice: the configured one did not load; {_SEE_LOG}",
        )
    return None
