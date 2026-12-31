"""The connection test behind the Settings page's "Verbindung testen" button.

It deliberately does not go through the plugin. A user who has just typed a host and pasted a
token wants to know whether *that* works, right now - not whether a worker that was started five
minutes ago with the old values is still connected. So this is one REST request to Home
Assistant's `/api/` endpoint through the core's own egress guard, and its result says which of the
four things went wrong in words the Settings page can act on:

* `no_token` - nothing stored under `nox/home/access_token` yet,
* `blocked` - the active privacy mode or the profile allow-list refused the host,
* `unauthorized` - the host answered, and rejected the token,
* `unreachable` - nothing answered at that address,
* `cleartext_refused` - another computer did not answer over TLS, and the owner has not allowed
  sending the token unencrypted to it.

The token leaves this computer without TLS only to the host named in `home.cleartext_host`
(`uses_tls`); whenever it did, the result carries a warning.

`ok` also carries the Home Assistant version, which is the one piece of evidence that the thing
answering really is Home Assistant and not some other service on that port.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

from nox.core.config import HomeConfig
from nox.core.logging import get_logger
from nox.core.netloc import is_loopback
from nox.security.egress import EgressDenied

log = get_logger(__name__)

__all__ = [
    "CLEARTEXT_HINT",
    "ProbeResult",
    "cleartext_warning",
    "probe_home_assistant",
    "uses_tls",
]

#: A connection test a person is waiting for. Longer than this and "unreachable" is the answer.
PROBE_TIMEOUT_S = 5.0

#: Said when only TLS was tried because clear text is not allowed for this address.
CLEARTEXT_HINT = (
    "nothing answered over TLS, and the access token is not sent unencrypted to another computer. "
    "Serve Home Assistant over TLS, or allow it by entering its address as home.cleartext_host"
)


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """What the Settings page needs: a verdict, a machine-readable code, and the raw detail."""

    ok: bool
    code: str
    detail: str = ""
    ha_version: str = ""
    warning: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "code": self.code,
            "detail": self.detail,
            "ha_version": self.ha_version,
            "warning": self.warning,
        }


def _named_host(typed: str) -> str:
    """The computer named in `home.cleartext_host`, also when it was typed as `http://name` or
    `name:8123`; `""` for anything else."""
    text = typed.strip().casefold().removeprefix("http://").split("/", 1)[0]
    if "@" in text:
        return ""
    if text.startswith("["):
        return text[1:].partition("]")[0]
    if text.count(":") == 1:
        return text.partition(":")[0]
    return text  # a name, an IPv4 address or a bare IPv6 address


def uses_tls(settings: HomeConfig) -> bool:
    """Whether the connection to Home Assistant is encrypted: always when `home.tls` says so, and
    towards another computer unless its owner named that very address for clear text."""
    if settings.tls:
        return True
    if is_loopback(settings.host):
        return False
    named = _named_host(settings.cleartext_host)
    return not named or named != settings.host.strip().casefold().strip("[]")


def cleartext_warning(settings: HomeConfig) -> str:
    """What to tell the user when the access token crosses the network unencrypted, else `""`."""
    if uses_tls(settings) or is_loopback(settings.host):
        return ""
    return (
        f"the access token and every command go unencrypted (http) to {settings.host}: others "
        "on that network can read them. Serve Home Assistant over TLS and set home.tls"
    )


def _base_url(settings: HomeConfig) -> str:
    scheme = "https" if uses_tls(settings) else "http"
    return f"{scheme}://{settings.host}:{settings.port}"


async def probe_home_assistant(
    settings: HomeConfig,
    token: str | None,
    client_factory: Callable[..., httpx.AsyncClient],
) -> ProbeResult:
    """One guarded `GET /api/` against the configured instance. Never raises for an expected
    failure."""
    if not token:
        return ProbeResult(ok=False, code="no_token")
    url = f"{_base_url(settings)}/api/"
    warning = cleartext_warning(settings)
    try:
        async with client_factory(timeout=PROBE_TIMEOUT_S) as client:
            response = await client.get(url, headers={"Authorization": f"Bearer {token}"})
    except EgressDenied as exc:
        log.info("home.probe_blocked", host=settings.host, port=settings.port, rule=exc.rule_id)
        return ProbeResult(ok=False, code="blocked", detail=exc.reason)
    except httpx.HTTPError as exc:
        detail = type(exc).__name__
        if uses_tls(settings) and not settings.tls:
            return ProbeResult(ok=False, code="cleartext_refused", detail=CLEARTEXT_HINT)
        return ProbeResult(ok=False, code="unreachable", detail=detail, warning=warning)
    if response.status_code in (401, 403):
        return ProbeResult(ok=False, code="unauthorized", warning=warning)
    if response.status_code != httpx.codes.OK:
        status = str(response.status_code)
        return ProbeResult(ok=False, code="http_error", detail=status, warning=warning)
    version = await _version(client_factory, settings, token)
    return ProbeResult(ok=True, code="ok", detail=warning, ha_version=version, warning=warning)


async def _version(
    client_factory: Callable[..., httpx.AsyncClient], settings: HomeConfig, token: str
) -> str:
    """Home Assistant's reported version, or `""` when `/api/config` is not readable.

    A token that may call `/api/` but not `/api/config` is unusual but possible; an empty version
    is the honest answer, not a reason to call the whole test a failure.
    """
    try:
        async with client_factory(timeout=PROBE_TIMEOUT_S) as client:
            response = await client.get(
                f"{_base_url(settings)}/api/config",
                headers={"Authorization": f"Bearer {token}"},
            )
        if response.status_code != httpx.codes.OK:
            return ""
        payload = response.json()
    except (EgressDenied, httpx.HTTPError, ValueError):
        return ""
    return str(payload.get("version", "")) if isinstance(payload, dict) else ""
