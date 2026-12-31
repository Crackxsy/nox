"""`config.get` / `config.set`: the write half of the dashboard's Settings page.

A `config.set` is accepted per path, not per request: an unknown or non-editable path, and a value
the pydantic models reject, are reported in `errors` while the remaining paths still apply. That
matters for a settings form, where one bad number should not silently discard the four fields next
to it.

Validation is the real thing, never a re-implementation: the candidate user layer is merged onto
the Defaults layer and validated by `NoxConfig` itself, exactly the way `nox.core.config.
load_config` validates the User layer at boot. Only then is `user.yaml` written - a rejected value
never reaches the file.

The audit entry records the *paths* that changed. Values never appear in it, in a log line or in
an event payload: a setting can carry a channel name, a hotkey or a display name, and the audit
log is explicitly designed to hold no private content.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from nox.core.config import NoxConfig, read_yaml_layer
from nox.core.config.migrations import migrate_layer
from nox.core.config.tolerant import repair_layer
from nox.core.events import E, Event, EventBus
from nox.core.logging import get_logger
from nox.security.gate import (
    PIN_FIRST_SETTINGS,
    SECURITY_SETTING_PREFIXES,
    PinRequiredError,
    SecurityChangeGate,
)
from nox.security.model import AuditLog
from nox.settings.layers import deep_merge, load_existing_user_layer, write_user_config
from nox.settings.schema import (
    ConfigFieldSpec,
    InvalidChoiceError,
    UnknownSettingError,
    check_choice,
    describe,
    describe_all,
    nest,
    read_value,
)

log = get_logger(__name__)

#: Switches outside the security and privacy areas that widen what Nox keeps about the user:
#: turning one on needs the PIN, when one is set. Off is always allowed.
_PIN_TO_SWITCH_ON = ("memory.capture_enabled",)

#: `path -> coroutine(value)`, run after a value validated and before the response is returned.
Applier = Callable[[Any], Awaitable[None]]


def _error_for(path: str, exc: ValidationError) -> str:
    """The message for `path` if pydantic named it, else the first message it did name."""
    messages: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(part) for part in err["loc"])
        if loc == path:
            return str(err["msg"])
        messages.append(f"{loc}: {err['msg']}")
    return "; ".join(messages) or "invalid value"


def usable_user_layer(defaults: dict[str, Any], existing: dict[str, Any]) -> dict[str, Any]:
    """The part of the user's file that applies (`nox.core.config.tolerant`)."""
    migrate_layer(existing)
    return repair_layer(defaults, existing, NoxConfig.model_validate).data


def preset_paths(values: Mapping[str, Any] | Sequence[str]) -> list[str]:
    """The submitted `presets.*` paths: presets start registered programs and, marked
    `from_satellites`, can be started at a voice satellite - every write to them needs the
    PIN when one is set, whatever it changes (a preset starts a program)."""
    return [path for path in values if path == "presets" or path.startswith("presets.")]


def security_paths(values: Mapping[str, Any] | Sequence[str]) -> list[str]:
    """The submitted paths that belong to the security or privacy area, in submitted order.
    `home.cleartext_host` sends the Home Assistant token over the network unencrypted."""
    prefixes = (*SECURITY_SETTING_PREFIXES, "home.cleartext_host")
    return [path for path in values if path.startswith(prefixes)]


class ConfigEditor:
    """Reads and writes the allow-listed settings of one running core."""

    def __init__(
        self,
        *,
        config: NoxConfig,
        defaults_path: Path,
        user_config_path: Path,
        appliers: Mapping[str, Applier] | None = None,
        audit: AuditLog | None = None,
        bus: EventBus | None = None,
        gate: SecurityChangeGate | None = None,
        capture_in_force: Callable[[], Mapping[str, bool]] | None = None,
    ) -> None:
        self._config = config
        self._defaults_path = defaults_path
        self._user_config_path = user_config_path
        self._appliers: dict[str, Applier] = dict(appliers or {})
        self._audit = audit
        self._bus = bus
        self._gate = gate
        self._capture_in_force = capture_in_force
        #: One change at a time: each is checked against, and merged into, what the one before
        #: it wrote.
        self._lock = asyncio.Lock()

    # -- read ------------------------------------------------------------------------------------

    def schema(self) -> list[ConfigFieldSpec]:
        return describe_all(self._config)

    def values(self) -> dict[str, Any]:
        """Current effective value per editable path, read off the live `NoxConfig`."""
        values = {spec.path: read_value(self._config, spec.path) for spec in describe_all()}
        if self._capture_in_force is not None:
            # The kept privacy choice overrides the file, and an unreadable one switches all off.
            for kind, allowed in self._capture_in_force().items():
                values[f"privacy.capture.{kind}"] = allowed
        return values

    def snapshot(self) -> dict[str, Any]:
        """The `config.get` response."""
        return {
            "values": self.values(),
            "schema": [spec.model_dump(mode="json") for spec in self.schema()],
            "user_config_path": str(self._user_config_path),
        }

    # -- write -----------------------------------------------------------------------------------

    async def apply(
        self, values: Mapping[str, Any], *, by: str = "dashboard", pin: str | None = None
    ) -> dict[str, Any]:
        """Validate, persist and - where the running core can - live-apply a batch of settings.

        Reading the two layers and writing the file are blocking disk work and run in a thread:
        this is an async IPC handler, and a settings form should not stall the event loop.
        """
        async with self._lock:
            return await self._apply(values, by=by, pin=pin)

    async def _apply(
        self, values: Mapping[str, Any], *, by: str, pin: str | None
    ) -> dict[str, Any]:
        defaults, existing = await asyncio.to_thread(self._read_layers)
        await self._authorize(values, existing, by=by, pin=pin)
        # What the boot leaves out of the file must not make every later setting fail here.
        existing = usable_user_layer(defaults, existing)

        patch: dict[str, Any] = {}
        accepted: dict[str, Any] = {}
        errors: dict[str, str] = {}

        for path, value in values.items():
            try:
                candidate = deep_merge(patch, nest(path, self._coerce(path, value)))
            except UnknownSettingError:
                errors[path] = "not an editable setting"
                continue
            except InvalidChoiceError as exc:
                errors[path] = str(exc)
                continue
            try:
                NoxConfig.model_validate(deep_merge(defaults, deep_merge(existing, candidate)))
            except ValidationError as exc:
                errors[path] = _error_for(path, exc)
                continue
            patch = candidate
            accepted[path] = value

        if not accepted:
            return {"ok": not errors, "applied": [], "restart_required": [], "errors": errors}

        await asyncio.to_thread(write_user_config, self._user_config_path, patch)

        applied: list[str] = []
        restart_required: list[str] = []
        for path, value in accepted.items():
            applier = self._appliers.get(path)
            if applier is None:
                restart_required.append(path)
                continue
            try:
                await applier(value)
            except Exception as exc:  # noqa: BLE001 - a failed live apply is not a failed write
                log.warning("settings.live_apply_failed", path=path, error=type(exc).__name__)
                restart_required.append(path)
                continue
            applied.append(path)

        changed = sorted(accepted)
        self._audit_change(changed, by=by)
        log.info("settings.changed", paths=changed, restart_required=restart_required)
        if self._bus is not None:
            await self._bus.publish(Event(name=E.SETTINGS_CHANGED, payload={"paths": changed}))
        return {
            "ok": not errors,
            "applied": applied,
            "restart_required": restart_required,
            "errors": errors,
        }

    # -- helpers ---------------------------------------------------------------------------------

    def _read_layers(self) -> tuple[dict[str, Any], dict[str, Any]]:
        """The two layers a candidate is validated against, read in one thread hop."""
        return read_yaml_layer(self._defaults_path), load_existing_user_layer(
            self._user_config_path
        )

    def _only_adds_zones(self, value: Any, existing: Mapping[str, Any]) -> bool:
        """Whether every zone that is in force or in the file stays. Anything that cannot be told
        apart from a removal (another type, another spelling) counts as one."""
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            return False
        privacy = existing.get("privacy")
        written = privacy.get("zones") if isinstance(privacy, Mapping) else None
        kept = [*self._config.privacy.zones, *(written if isinstance(written, list) else [])]
        return all(zone in value for zone in kept)

    async def _authorize(
        self,
        values: Mapping[str, Any],
        existing: Mapping[str, Any],
        *,
        by: str,
        pin: str | None,
    ) -> None:
        """A security or privacy setting - or any `presets.*` setting - needs the PIN, when one is
        configured. The switches in `PIN_FIRST_SETTINGS` are not turned on without one. Adding a
        privacy zone only protects more and is free.

        These are the paths that can weaken what protects the user: the security profile, the
        capture devices. The gate itself decides whether a PIN is required at all; see
        `nox.security.gate`.
        """
        opening = [path for path in PIN_FIRST_SETTINGS if values.get(path) is True]
        if opening and (self._gate is None or not self._gate.has_pin()):
            raise PermissionError(
                f"set a security PIN first (nox pin set), then switch on: {', '.join(opening)}"
            )
        if self._gate is None or not self._gate.is_required():
            return
        # Fail closed: everything but a plain False needs the PIN. The type is only checked later.
        widening = any(values.get(path, False) is not False for path in _PIN_TO_SWITCH_ON)
        guarded = [
            path
            for path in security_paths(values)
            if path != "privacy.zones" or not self._only_adds_zones(values[path], existing)
        ]
        if not widening and not guarded and not preset_paths(values):
            return
        try:
            await self._gate.require(pin, action="config.set", by=by)
        except PinRequiredError as exc:
            raise PermissionError(exc.reason) from exc

    def _coerce(self, path: str, value: Any) -> Any:
        """Reject a non-editable path early; the value itself is validated by `NoxConfig`."""
        spec = describe(path, self._config)  # raises UnknownSettingError if not on the allow-list
        check_choice(spec, value)
        if spec.type == "bool" and not isinstance(value, bool):
            # "false" and 0 are truthy or coerced differently by each reader; a switch is a switch.
            raise InvalidChoiceError("must be true or false")
        return value

    def _audit_change(self, paths: list[str], *, by: str) -> None:
        if self._audit is None:
            return
        self._audit.append(
            actor=by,
            tool="settings",
            action="config.set",
            target=",".join(paths),
            decision="allow",
            result="ok",
            details={"count": str(len(paths))},
        )
