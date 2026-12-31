"""A new installation keeps the microphone closed until its owner has said yes.

The shipped configuration allows the microphone, and installations that have run for a while rely
on that. So the rule is applied once, at the very first start: the microphone is switched off and
kept that way (`privacy.json`) until the first start in the dashboard, the Settings page or
`nox onboard` is answered with yes. An installation that has run before is never touched.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from nox.core.logging import get_logger
from nox.security.privacy import PRIVACY_STATE_FILE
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
    if sessions is None:
        return False
    if any(row.id != core.session_id for row in sessions.list_recent(2)):
        return False
    backups = getattr(core, "backups", None)
    if backups is not None and backups.held():  # an empty stand-in database after a recovery
        return False
    if core.config.identity.user_display_name.strip():
        return False
    if (Path(core.config.paths.data_dir) / PRIVACY_STATE_FILE).exists():
        return False
    return not _answered_in_user_config()


def keep_microphone_closed_until_asked(core: Any) -> asyncio.Task[Any] | None:
    """Switch the microphone off on a new installation; returns the task doing it."""
    if not _never_asked(core):
        return None
    log.info("settings.microphone_waits_for_a_yes")
    core.config.privacy.capture.microphone = False
    # "system": this is not the owner choosing.
    return asyncio.get_running_loop().create_task(
        core.security.privacy.set_capture(microphone=False, by="system")
    )
