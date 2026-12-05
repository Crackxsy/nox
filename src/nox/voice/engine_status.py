"""Whether the voice worker could load its engines, and how that is worded for the user.

The worker reports a word per engine in `worker.ready`, the core turns them into the `voice`
health line. The sentences are fixed on purpose: `/health` needs no authentication, so an
exception text (which can carry a path) never gets in here - that is in the voice worker's log.
"""

from __future__ import annotations

from typing import Literal

from nox.core.events import HealthStatus
from nox.voice.models import WHISPER_REVISIONS

SpeechState = Literal["ok", "fallback", "none"]
#: `missing`: the speech model is not on disk. `none`: it could not be loaded for another reason.
HearingState = Literal["ok", "missing", "none"]

CANNOT_SPEAK = "cannot speak"
CANNOT_HEAR = "cannot hear"
CANNOT_BOTH = "cannot speak and cannot hear"
WORKER_DOWN = "worker not running"

_SEE_LOG = "`nox doctor` and the voice log say why"


def _hearing_detail(hearing: str, stt_model: str) -> str:
    if hearing != "missing":
        return f"speech recognition did not load; {_SEE_LOG}"
    if stt_model in WHISPER_REVISIONS:
        return (
            f"the speech model '{stt_model}' is not installed; download it in the dashboard "
            "(Settings -> Voice), then restart Nox"
        )
    return (
        f"the speech model '{stt_model}' is not installed and Nox cannot download it; choose "
        "tiny, base or small in Settings -> Voice and download it there, or place the files "
        "yourself (`nox voice setup` says where)"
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
