"""The PIN gate in front of changes that relax the security posture.

`security.pin_required_for_security_changes` is a promise the product makes in its own
configuration file. This module is what keeps it: when the setting is on **and** a PIN is
configured, a change that weakens protection has to carry that PIN.

What counts as relaxing, and what deliberately does not:

* leaving a stricter privacy mode (private or offline -> balanced or full) is gated; switching
  *to* a stricter mode never is, because a user reaching for more privacy must not be stopped,
  and a forgotten PIN must never be able to trap Nox in an open state,
* turning a capture device back on is gated; turning one off is not,
* editing a `security.*` or `privacy.*` setting from the dashboard is gated,
* changing a stored credential is gated - that check already lived in the secrets service and
  stays there,
* switching the assistant mode is gated only where the mode's security profile would allow more
  than both the current and the configured one; the shipped everyday modes stay free on the
  default setup while their profiles are unedited, so the PIN is not typed without reading
  (`nox.core.modes` decides which switch that is).

Without a PIN configured - a fresh install - nothing is gated: there is no secret to prove, and a
gate that cannot be satisfied is a lock-out, not a protection. The exception are the switches in
`PIN_FIRST_SETTINGS`, which cannot be turned on until a PIN exists and go off when it is removed.
The dashboard and `nox pin set` set one.
"""

from __future__ import annotations

from nox.core.state import PrivacyMode
from nox.security._logging import get_logger
from nox.security.audit_sink import SafeAuditLog
from nox.security.model import AuditLog
from nox.security.secrets import PinManager

log = get_logger(__name__)

__all__ = [
    "PIN_FIRST_SETTINGS",
    "SECURITY_SETTING_PREFIXES",
    "PinRequiredError",
    "SecurityChangeGate",
    "relaxes_privacy",
]

#: Configuration paths whose change is a security change.
#: `ipc.lan.` opens the dashboard to the home network; `desktop.computer_use.` lets Nox move the
#: mouse and press keys; `plugins.` decides which code Nox starts.
SECURITY_SETTING_PREFIXES: tuple[str, ...] = (
    "security.",
    "privacy.",
    "ipc.lan.",
    "desktop.computer_use.",
    "plugins.",
)

#: Switches that let others in or let Nox act on the computer: turning one on needs a PIN to
#: exist, whether or not changes ask for it. Turning one off never does.
PIN_FIRST_SETTINGS: tuple[str, ...] = (
    "ipc.lan.enabled",
    "ipc.lan.allow_public_clients",
    "desktop.computer_use.enabled",
)

#: Privacy modes ordered from most to least protective. A move toward the end relaxes.
_MODE_ORDER: tuple[PrivacyMode, ...] = (
    PrivacyMode.OFFLINE,
    PrivacyMode.PRIVATE,
    PrivacyMode.BALANCED,
    PrivacyMode.FULL,
)


class PinRequiredError(PermissionError):
    """A security-relevant change was attempted without the PIN it needs."""

    def __init__(self, action: str, reason: str) -> None:
        super().__init__(reason)
        self.action = action
        self.reason = reason


def relaxes_privacy(current: PrivacyMode, target: PrivacyMode) -> bool:
    """Whether moving from `current` to `target` gives Nox more freedom than it has now."""
    return _MODE_ORDER.index(target) > _MODE_ORDER.index(current)


class SecurityChangeGate:
    """Verifies the PIN for a relaxing change, or explains why one is needed."""

    def __init__(
        self,
        pin: PinManager,
        *,
        required: bool,
        audit: AuditLog | None = None,
    ) -> None:
        self._pin = pin
        self._required = required
        self._audit = SafeAuditLog(audit)

    @property
    def configured(self) -> bool:
        """Whether the setting is on at all, independently of whether a PIN exists."""
        return self._required

    def has_pin(self) -> bool:
        """Whether a PIN is known to exist; an unreadable store does not count
        (`PinManager.is_proven`, unlike `is_required`)."""
        return self._pin.is_proven()

    def is_required(self) -> bool:
        """Whether a relaxing change needs a PIN right now."""
        return self._required and self._pin.is_set()

    def device_failures(self, device_id: str) -> int:
        """Wrong PINs a paired device gave since it last gave the right one."""
        return self._pin.device_failures(device_id)

    async def require(
        self,
        pin: str | None,
        *,
        action: str,
        by: str,
        device: str = "",
        device_limit: int = 0,
    ) -> None:
        """Raise `PinRequiredError` unless `pin` unlocks `action`.

        Verification runs in a thread: the hash is deliberately expensive and this is called from
        IPC handlers on the event loop.
        """
        if not self.is_required():
            return
        if not pin:
            self._deny(action, by, "no PIN supplied")
            raise PinRequiredError(action, f"{action} requires the security PIN")
        status = await self._pin.verify_pin_async(
            pin, by=by, device=device, device_limit=device_limit
        )
        if status.ok:
            return
        self._deny(action, by, status.reason)
        raise PinRequiredError(action, f"{action} denied: {status.reason}")

    def _deny(self, action: str, by: str, reason: str) -> None:
        log.warning("security.pin_gate_denied", action=action, by=by, reason=reason)
        self._audit.append(
            actor=by,
            action=action,
            target="security_change",
            decision="deny",
            result="denied",
            details={"reason": reason},
        )
