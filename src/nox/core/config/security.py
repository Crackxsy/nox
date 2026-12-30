"""Security and privacy sections.

The profile ids are not written out here: they come from `nox.security.constants`, so the
`Literal` the configuration validates against, the profile loader and the shipped
`config/profiles/*.yaml` can never drift apart.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import Field, field_validator

from nox.core.config.types import StrictSection
from nox.core.netloc import NetlocError, split_netloc
from nox.security.constants import (
    DEFAULT_LOOPBACK_ALLOWLIST,
    SECURITY_PROFILE_IDS,
    SecurityProfileId,
)
from nox.security.hardlist import HARD_PROHIBITIONS

__all__ = [
    "DEFAULT_LOOPBACK_ALLOWLIST",
    "SECURITY_PROFILE_IDS",
    "AuditConfig",
    "CaptureConfig",
    "PrivacyConfig",
    "RetentionConfig",
    "SecurityConfig",
    "SecurityProfileId",
    "feed_host",
]


class AuditConfig(StrictSection):
    enabled: bool = True
    retention_days_security: int = Field(default=730, ge=1)
    retention_days_normal: int = Field(default=14, ge=1)


#: A calendar provider: a host name with a domain, or every name below one (`*.example.org`).
#: Never `*` or `*.org`, which would open the whole internet or a whole top-level domain.
_FEED_HOST = re.compile(r"(?:\*\.(?:[a-z0-9-]+\.)+|(?:[a-z0-9-]+\.)+)[a-z0-9-]+")


def feed_host(entry: object) -> str | None:
    """`entry` as a calendar feed host (`calendar_feed_hosts`), or None if it is not one."""
    if not isinstance(entry, str):
        return None
    host = entry.strip().lower().rstrip(".")
    return host if _FEED_HOST.fullmatch(host) else None


def _validated_allowlist(entries: list[str]) -> list[str]:
    """Reject an unparsable allow-list entry while the file is being read.

    An entry the matcher cannot parse would otherwise sit in the configuration looking effective
    and match nothing. The failure mode is a service that is silently unreachable, which is very
    hard to tell apart from the service being down.
    """
    for entry in entries:
        if entry.strip().lower() in ("", "none"):
            continue
        try:
            split_netloc(entry)
        except NetlocError as exc:
            raise ValueError(str(exc)) from exc
    return entries


class SecurityConfig(StrictSection):
    profile: SecurityProfileId = "companion"
    #: When a PIN is configured, require it for a change that *relaxes* the security posture:
    #: leaving a stricter privacy mode, re-enabling a capture device, and editing a `security.*`
    #: or `privacy.*` setting from the dashboard. Tightening never asks for the PIN.
    pin_required_for_security_changes: bool = True
    hard_prohibitions: list[str] = Field(default_factory=lambda: sorted(HARD_PROHIBITIONS))
    #: Global network allow-list (`host`, `host:port`, `*.example.com:443`, `[::1]:443`). A
    #: profile with its own `egress_allowlist`, or with `cloud_allowed: false`, uses that instead.
    egress_allowlist: list[str] = Field(default_factory=list)
    #: Loopback services that stay reachable in privacy mode private or offline. A profile adds
    #: entries to this list rather than replacing it.
    loopback_allowlist: list[str] = Field(default_factory=lambda: list(DEFAULT_LOOPBACK_ALLOWLIST))
    #: Hosts that may only ever be read (GET/HEAD), never written to. A request to one of these
    #: with any other method is denied before it is sent.
    read_only_hosts: list[str] = Field(default_factory=list)
    #: Hosts of the user's own calendar feeds (`calendar.example.org`, `*.example.org`; no port,
    #: HTTPS port 443 only). A profile with `calendar_feeds: true` (companion, stream) may
    #: **read** them (GET/HEAD) in privacy mode full or balanced - nothing else, and nothing is
    #: ever sent to them. Needed for a calendar that is not Google's.
    calendar_feed_hosts: list[str] = Field(default_factory=list)
    audit: AuditConfig = Field(default_factory=AuditConfig)
    #: Where stored credentials live. `auto`: the OS keyring (Windows Credential Manager, macOS
    #: Keychain, Secret Service), or - where none works, as on a headless Raspberry Pi - an
    #: owner-only file in Nox's home folder. `keyring` and `file` force one of the two.
    secret_store: Literal["auto", "keyring", "file"] = "auto"  # noqa: S105 - a backend name

    @field_validator("hard_prohibitions")
    @classmethod
    def _must_contain_hardlist(cls, value: list[str]) -> list[str]:
        missing = HARD_PROHIBITIONS.difference(value)
        if missing:
            raise ValueError(
                "hard_prohibitions may only add entries; missing constant entries: "
                + ", ".join(sorted(missing))
            )
        return sorted(set(value))  # stable order, no duplicates

    @field_validator("egress_allowlist", "loopback_allowlist", "read_only_hosts")
    @classmethod
    def _entries_parse(cls, value: list[str]) -> list[str]:
        return _validated_allowlist(value)

    @field_validator("calendar_feed_hosts")
    @classmethod
    def _feed_hosts_name_one_provider(cls, value: list[str]) -> list[str]:
        hosts: list[str] = []
        for entry in value:
            host = feed_host(entry)
            if host is None:
                raise ValueError(
                    f"calendar_feed_hosts: {entry.strip().lower().rstrip('.')!r} is not a host "
                    "name such as `calendar.example.org` or `*.example.org` (no scheme, port or "
                    "path)"
                )
            hosts.append(host)
        return hosts


class CaptureConfig(StrictSection):
    microphone: bool = True
    camera: bool = False
    #: Off until the owner turns it on.
    screen: bool = False


class RetentionConfig(StrictSection):
    #: Days a conversation turn's text is kept. `0` keeps none (the text is not written at all);
    #: `None` (`null`) keeps it without a time limit (`nox.core.boot.persistence.DbTurnStore`).
    raw_transcripts_days: int | None = Field(default=7, ge=0)
    logs_days: int = Field(default=14, ge=1)
    metrics_days: int = Field(default=365, ge=1)
    viewer_data_inactive_months: int = Field(default=12, ge=1)


class PrivacyConfig(StrictSection):
    mode: Literal["full", "balanced", "private", "offline"] = "balanced"
    capture: CaptureConfig = Field(default_factory=CaptureConfig)
    zones: list[str] = Field(default_factory=list)
    retention: RetentionConfig = Field(default_factory=RetentionConfig)
