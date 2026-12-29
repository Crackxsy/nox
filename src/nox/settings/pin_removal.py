"""What goes off with the security PIN.

Network access and computer control need a PIN to be switched on (`nox.security.gate`); without
one they must not stay on. Every way that takes the PIN away writes these switches first - `nox
pin remove` and the dashboard through `security.pin.set`, `nox pin reset` directly - so a file
that cannot be written leaves the PIN in place.
"""

from __future__ import annotations

from typing import Any

from nox.settings.layers import resolve_user_config_path, write_user_config

__all__ = ["SWITCHED_OFF_PATHS", "save_switched_off"]

_PATCH: dict[str, Any] = {
    "ipc": {"lan": {"enabled": False, "allow_public_clients": False}},
    "desktop": {"computer_use": {"enabled": False}},
}

SWITCHED_OFF_PATHS: tuple[str, ...] = (
    "ipc.lan.enabled",
    "ipc.lan.allow_public_clients",
    "desktop.computer_use.enabled",
)


def save_switched_off() -> None:
    """Write the switches as off into `user.yaml`. Raises `OSError` or `UserConfigError`."""
    write_user_config(resolve_user_config_path(), _PATCH)
