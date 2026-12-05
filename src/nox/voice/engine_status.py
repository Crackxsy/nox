"""Whether the voice worker could load its engines, and how that is worded for the user.

The worker reports two words in `worker.ready`, the core turns them into the `voice` health line,
and the desktop shell shows a notification for it. The sentences are fixed on purpose: `/health`
needs no authentication, so an exception text (which can carry a path) never gets in here - the
reason itself is in the voice worker's log.
"""

from __future__ import annotations

from typing import Literal

from nox.core.events import HealthStatus

SpeechState = Literal["ok", "fallback", "none"]
HearingState = Literal["ok", "none"]

CANNOT_SPEAK = "cannot speak"
CANNOT_HEAR = "cannot hear"
CANNOT_BOTH = "cannot speak and cannot hear"
WORKER_DOWN = "worker not running"

_HINT = "run `nox voice setup`, then restart Nox (`nox doctor` and the voice log say why)"


def engine_health(speech: str, hearing: str) -> tuple[HealthStatus, str] | None:
    """The `voice` health line for what the engines can do; None when there is nothing to say."""
    if speech == "none" and hearing == "none":
        return HealthStatus.UNAVAILABLE, f"{CANNOT_BOTH}: no engine loaded; {_HINT}"
    if speech == "none":
        return HealthStatus.LIMITED, f"{CANNOT_SPEAK}: no voice loaded; {_HINT}"
    if hearing == "none":
        return HealthStatus.LIMITED, f"{CANNOT_HEAR}: no speech recognition model loaded; {_HINT}"
    if speech == "fallback":
        return (
            HealthStatus.LIMITED,
            f"speaking with the fallback voice: the configured one did not load; {_HINT}",
        )
    return None
