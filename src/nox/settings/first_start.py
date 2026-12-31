"""The microphone stays closed until there is proof of a yes, or of an installation that was
already in use.

The shipped configuration allows the microphone, and installations that have run for a while rely
on that. So on every other start the question is opened before anything can listen or connect: it
is held in `privacy.json` (`awaiting_microphone`) until the first start in the dashboard, the
Settings page or `nox onboard` answers it with yes, or the owner switches the microphone in Nox.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from nox.core.logging import get_logger
from nox.data.repos import SessionRepository
from nox.security.privacy import PrivacyNotSavedError
from nox.settings.layers import (
    UserConfigError,
    load_existing_user_layer,
    resolve_user_config_path,
)

log = get_logger(__name__)

__all__ = ["keep_microphone_closed_until_asked"]


def _yes_in_user_config() -> bool:
    """Whether `user.yaml` says `true`. A no, another value or an unreadable file is no yes."""
    try:
        layer: Any = load_existing_user_layer(resolve_user_config_path())
    except (OSError, UserConfigError):
        return False
    for key in ("privacy", "capture"):
        layer = layer.get(key) if isinstance(layer, Mapping) else None
    return isinstance(layer, Mapping) and layer.get("microphone") is True


def _proof_of_the_past(core: Any) -> bool:
    """An answer given in Nox, a session of an earlier start, or a database that was lost. A name,
    a database or a privacy file alone proves nothing: an unfinished first start leaves them too."""
    if core.security.privacy.microphone_choice is not None:
        return True
    # An empty stand-in after a recovery: there was a database before.
    if core.backups is not None and core.backups.held():
        return True
    return bool(SessionRepository(core.db).list_recent(1))


async def keep_microphone_closed_until_asked(core: Any) -> None:
    """To be awaited as soon as the privacy service exists: before this start writes its session,
    and before anything can connect or listen."""
    privacy = core.security.privacy
    said_yes = _yes_in_user_config()
    if not (said_yes or privacy.awaiting_microphone or _proof_of_the_past(core)):
        log.info("settings.microphone_waits_for_a_yes")
        try:
            await privacy.await_microphone_answer()
        except PrivacyNotSavedError:  # closed for this run; the next start reads the strictest
            log.error("settings.microphone_question_not_saved")
    if not privacy.awaiting_microphone:
        return
    if said_yes:
        await privacy.microphone_answered(core.config.privacy.capture.microphone)
    else:  # what the dashboard and the Settings page read
        core.config.privacy.capture.microphone = False
