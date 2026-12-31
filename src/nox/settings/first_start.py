"""A new installation keeps the microphone closed until its owner has said yes.

The shipped configuration allows the microphone, and installations that have run for a while rely
on that. So the question is opened once, before the very first session is written down: it is held
in `privacy.json` (`awaiting_microphone`) until the first start in the dashboard, the Settings page
or `nox onboard` answers it. An installation that has run before is never touched.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from nox.core.logging import get_logger
from nox.security.privacy import PRIVACY_STATE_FILE, PrivacyNotSavedError
from nox.settings.layers import (
    UserConfigError,
    load_existing_user_layer,
    resolve_user_config_path,
)

log = get_logger(__name__)

__all__ = ["keep_microphone_closed_until_asked"]


def _answered_in_user_config() -> bool:
    """Whether `user.yaml` says yes or no to the microphone. An unreadable file says neither."""
    try:
        layer: Any = load_existing_user_layer(resolve_user_config_path())
    except (OSError, UserConfigError):
        return False
    for key in ("privacy", "capture"):
        layer = layer.get(key) if isinstance(layer, Mapping) else None
    return isinstance(layer, Mapping) and "microphone" in layer


def _never_asked(core: Any) -> bool:
    """True only for an installation with nothing to show from earlier: anything that hints at
    one leaves the microphone as it is."""
    sessions = getattr(core, "sessions", None)
    if sessions is None or sessions.list_recent(1):
        return False
    backups = getattr(core, "backups", None)
    if backups is not None and backups.held():  # an empty stand-in database after a recovery
        return False
    if core.config.identity.user_display_name.strip():
        return False
    if (Path(core.config.paths.data_dir) / PRIVACY_STATE_FILE).exists():
        return False
    return not _answered_in_user_config()


async def keep_microphone_closed_until_asked(core: Any) -> None:
    """To be awaited before this start's session is written and before anything can listen."""
    privacy = core.security.privacy
    if _never_asked(core):
        log.info("settings.microphone_waits_for_a_yes")
        try:
            await privacy.await_microphone_answer()
        except PrivacyNotSavedError:  # closed for this run; the next start reads the strictest
            log.error("settings.microphone_question_not_saved")
    if not privacy.awaiting_microphone:
        return
    if _answered_in_user_config():
        await privacy.microphone_answered(core.config.privacy.capture.microphone)
    else:  # what the dashboard and the Settings page read
        core.config.privacy.capture.microphone = False
