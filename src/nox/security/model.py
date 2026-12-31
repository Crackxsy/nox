"""Security contract: permission model, profiles, privacy state, kill switch, audit.

Permission = f(agent, tool, action, mode, risk, target) -> allow | confirm | deny
Enforced below the AI layer: every tool call passes through PermissionEngine.check() before
execution. Hard prohibitions (config security.hard_prohibitions) are never overridable by
profiles, runtime overrides, plugins, voice, chat or an LLM. Changing the security core requires
PIN + controlled restart.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field


class Risk(StrEnum):
    READ = "read"  # observe only, no side effects
    LOW = "low"  # reversible local side effects (write to Nox data, UI)
    MEDIUM = "medium"  # reversible side effects outside Nox (files in allowed roots, OBS scenes)
    HIGH = "high"  # hard to reverse or external (push, publish, delete, money, accounts)
    CRITICAL = "critical"  # security core, secrets, game boundary; always deny or PIN


class Decision(StrEnum):
    ALLOW = "allow"
    CONFIRM = "confirm"  # user confirms via GUI/voice-with-hotkey/Telegram-limited; timeout = deny
    DENY = "deny"


#: What a call takes a picture or sound of ("" for none), as in the `privacy.capture.*` switches.
CaptureKind = Literal["", "screen", "camera", "microphone"]


class AutonomyLevel(int):
    """How much Nox may do on its own: L0 answers only, L5 runs long tasks unattended."""


#: Nox's own tools and their arguments that say what is written or how strong, never which file,
#: device or recipient. Listed by exact name: for every other tool all arguments count.
_VALUE_ARGUMENTS: Mapping[str, frozenset[str]] = {
    "desktop.type_text": frozenset({"text"}),
    "file.write": frozenset({"text"}),
    "home.climate": frozenset({"temperature_c"}),
    "home.cover": frozenset({"position_pct"}),
    "home.light": frozenset(
        {"brightness_pct", "brightness_step_pct", "color_temp_kelvin", "transition_s"}
    ),
    "home.media": frozenset({"volume_pct"}),
    "memory.write": frozenset({"text"}),
    "telegram.send": frozenset({"text"}),
    "twitch.chat.send": frozenset({"text"}),
    "vault.append_inbox": frozenset({"body"}),
}


def argument_binding(tool: str, arguments: Mapping[str, Any]) -> str:
    """A hash of the arguments that say what a call acts on (`PermissionRequest.binding`).

    An argument counts unless `_VALUE_ARGUMENTS` names it for this tool, so an unknown tool or
    argument narrows a remembered answer and never widens it."""
    values = _VALUE_ARGUMENTS.get(tool, frozenset())
    bound = {
        key: sorted(value) if key == "entity_ids" and isinstance(value, list) else value
        for key, value in arguments.items()
        if value is not None and key not in values
    }
    encoded = json.dumps(bound, sort_keys=True, default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:32]


class PermissionRequest(BaseModel):
    model_config = ConfigDict(frozen=True)
    agent: str  # companion|stream|coach|coding|project|research|system|memory|shell|remote
    tool: str  # tool id from the tool catalog, e.g. filesystem, obs, twitch
    action: str  # tool-specific verb, e.g. write, delete, scene.switch
    mode: str  # current primary mode
    risk: Risk
    target: str = ""  # path, scene name, repo, url ... used for zone/root matching
    task_id: str | None = None
    origin: str = "local"  # local | voice | telegram | chat | plugin
    #: The targets of a call that has several, each checked on its own; a "remember" answer is one
    #: grant for each. Never serialised: `target` is what is shown.
    checked_targets: tuple[str, ...] = Field(default=(), exclude=True, repr=False)
    #: False for tools whose confirmation may never become a remembered grant (package.*,
    #: mic.record_long, skill.*). The executor copies it from the tool's `ToolSpec.rememberable`.
    rememberable: bool = True
    #: True when this call sends data off the machine (`ToolSpec.network`): privacy mode
    #: OFFLINE/PRIVATE refuses it like a cloud tool, and a tainted conversation confirms it.
    network: bool = False
    #: The call stores words of the conversation (`ToolSpec.persists_content`): refused in private
    #: mode, and asked about once the conversation holds untrusted content.
    persists_content: bool = False
    #: What the call takes a picture or sound of (`ToolSpec.captures`).
    captures: CaptureKind = ""
    #: The conversation the call belongs to (`nox.security.taint`); empty outside a conversation
    #: (a dashboard click). Taint is tracked per conversation.
    conversation: str = ""
    #: The call's free text for the taint provenance check (`nox.security.taint`): a search query,
    #: a URL, a shell argv. Never serialised - it is compared, not logged.
    lookup: str = Field(default="", exclude=True, repr=False)
    #: The node the call runs on (`nox.node.hub.router`), "" for this core. Its own field - never
    #: read from `target`, which can hold free text (a window title, a purpose).
    device: str = Field(default="", pattern=r"^(|[0-9a-f]{32})$")
    #: The device's name for the confirmation (`CallScope.device_name`, set by the router from
    #: its registry): a node's label, or this core's name while nodes are paired. Shown only:
    #: never matched, never serialised with the request.
    device_name: str = Field(default="", max_length=96, exclude=True, repr=False)
    #: `argument_binding` of the call: together with `target` it is what a remembered answer is
    #: bound to. Never serialised.
    binding: str = Field(default="", exclude=True, repr=False)
    #: The whole call, readable (`nox.security.display`), for the confirmation prompt only:
    #: never matched, logged or serialised with the request.
    detail: str = Field(default="", exclude=True, repr=False)
    #: Part of `detail` was left out for length. Such a call cannot be remembered.
    detail_truncated: bool = Field(default=False, exclude=True)
    #: A value in `detail` is hidden. Such a call cannot be remembered either.
    detail_masked: bool = Field(default=False, exclude=True)


class PermissionResult(BaseModel):
    model_config = ConfigDict(frozen=True)
    decision: Decision
    rule_id: str
    reason: str = ""
    requires_pin: bool = False
    grant_id: str | None = None  # set when a temporary grant ("mach einfach") applied


#: The profiles whose closed cloud and closed memory hold for the conversation too, not only for
#: tools: `PrivacyService` enforces them, and nothing but the person lifts them (`nox.core.modes`).
#: `rocket_league` is not among them: its flag never reached the chat and changing that is a
#: product decision.
SEALING_PROFILES = frozenset({"work", "offline"})


class ProfileRule(BaseModel):
    """One row of a profile. Matching is by glob on each field; first matching rule wins,
    but DENY from hard prohibitions is evaluated first and cannot be overridden."""

    id: str
    agent: str = "*"
    tool: str = "*"
    action: str = "*"
    mode: str = "*"
    risk: str = "*"
    target: str = "*"
    #: The node a rule is for (`device:` - a device id glob). Empty: this core only for an
    #: ALLOW; a rule that allows something never reaches a node unless it names the device.
    device: str = ""
    decision: Decision
    reason: str = ""


class Profile(BaseModel):
    id: str  # companion | coding | stream | research | work | offline
    description: str = ""
    rules: list[ProfileRule]
    # Restrictions a profile may impose beyond tool permissions (router, egress, memory, capture):
    cloud_allowed: bool = True
    egress_allowlist: list[str] = Field(default_factory=list)  # empty = inherit global allowlist
    #: The profile may read the user's own calendar feeds (`security.calendar_feed_hosts`).
    calendar_feeds: bool = False
    # Additive to security.loopback_allowlist: extra loopback services this profile may reach while
    # privacy mode is private or offline - the recording software's control port, say.
    loopback_allowlist: list[str] = Field(default_factory=list)
    memory_writes_allowed: bool = True
    screenshots_to_cloud: bool = False
    filesystem_roots: list[str] = Field(default_factory=list)  # empty = inherit global roots
    tools_allowed: list[str] = Field(default_factory=list)  # empty = inherit
    integrations_allowed: list[str] = Field(default_factory=list)


class TemporaryGrant(BaseModel):
    """'Mach einfach': task- or project-scoped elevation with automatic expiry.

    Never lifts hard prohibitions.
    """

    grant_id: str
    #: task:<id> | project:<id> | repo:<path> | session:<tool>/<action>#<target digest>
    #: | session:<tool>/* (a consent for the whole tool) | site:<action>@<origin>
    #: | cmd:<path>#<digest> argv=<digest> (a remembered shell command, by hash only)
    scope: str
    max_risk: Risk
    expires_at: datetime
    granted_by: str = "user"
    #: What the grant covers in words (the remembered command, `du -sh docs`), for the audit
    #: entry and any list a person reads. Never matched against anything; `scope` decides.
    label: str = ""
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class PermissionEngine(Protocol):
    def check(self, request: PermissionRequest) -> PermissionResult: ...
    def active_profile(self) -> Profile: ...
    def set_profile(self, profile_id: str, *, by: str) -> None: ...
    def grant_temporary(self, grant: TemporaryGrant) -> None: ...
    def revoke(self, grant_id: str) -> None: ...


class KillSwitch(Protocol):
    """Implemented below the AI layer. Triggerable by hotkey, tray, UI, Telegram (/stop), voice.

    Effects: system.level=safe_mode, stop all workers/plugins/tools, capture off, cloud off,
    audit entry. Recovery only by explicit manual restart.
    """

    async def trigger(self, *, by: str, reason: str = "") -> None: ...
    def is_engaged(self) -> bool: ...


class PanicMode(Protocol):
    """Immediately disable microphone, camera, screen capture and cloud/external communication."""

    async def engage(self, *, by: str) -> None: ...
    async def release(self, *, by: str, pin_ok: bool) -> None: ...


class AuditLog(Protocol):
    """Append-only, hash-chained. Every tool action including denied/aborted/failed ones."""

    def append(
        self,
        *,
        actor: str,
        tool: str,
        action: str,
        target: str,
        decision: str,
        result: str,
        task_id: str | None = None,
        details: dict[str, str] | None = None,
    ) -> int: ...
    def verify_chain(self) -> bool: ...


class SecretStore(Protocol):
    """Windows Credential Manager via keyring. Names are namespaced: nox/<component>/<key>."""

    def get(self, name: str) -> str | None: ...
    def set(self, name: str, value: str) -> None: ...
    def delete(self, name: str) -> None: ...
