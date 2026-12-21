"""The fixed reason codes a health check may report, and the one place their meanings are written.

`/health` needs no authentication. A reason in it used to be free text: a folder name, an exception
message, a device name. Now every reason is one of the codes below - a short lower-case word with
underscores that carries no path, no exception text and nothing about the user. What actually went
wrong goes to the local log (`health.detail`), where the logging filter masks secrets and personal
data as everywhere else (`nox.core.logging`).

`HealthService` enforces it: a probe that returns anything that is not a code here is reported as
`detail_in_log`, and its text is logged instead (`nox.core.health`). The dashboard turns each code
into a German or English sentence (`ui/dashboard/src/i18n/labels.ts`, `reasonLine`); a test there
reads this file, so a code without a sentence fails CI.

Adding a code: add it to `REASON_CODES` with a one-line description, and its two sentences
(`health_reason_<code>`) to the dashboard dictionaries.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping
from typing import Any, Final

from nox.core.events import HealthStatus
from nox.core.logging import get_logger

__all__ = [
    "DETAIL_IN_LOG",
    "OK",
    "PROBE_ERROR",
    "PROBE_TIMEOUT",
    "REASON_CODES",
    "forget_detail",
    "gate_reason",
    "is_public_component",
    "is_reason_code",
    "is_shown_component",
    "mask_paths",
    "note_detail",
    "provider_reason_code",
    "unnamed_component",
]

log = get_logger(__name__)

#: What a code looks like. Short on purpose: it is a key, never a sentence.
CODE_PATTERN: Final = re.compile(r"[a-z][a-z0-9_]{1,47}")

OK: Final = "ok"
PROBE_TIMEOUT: Final = "probe_timeout"
PROBE_ERROR: Final = "probe_error"
DETAIL_IN_LOG: Final = "detail_in_log"

#: Every reason a health check may report, with what it means. The empty reason ("nothing to add")
#: is allowed as well and is not listed.
REASON_CODES: Final[Mapping[str, str]] = {
    # -- any check (literal keys, one per line: the dashboard's label test reads this table)
    "ok": "works",
    "probe_timeout": "the check did not answer in time",
    "probe_error": "the check itself failed; the local log says why",
    "detail_in_log": "the check gave no fixed reason; the local log has its text",
    "starting": "still starting",
    "disabled": "switched off in the settings",
    # -- db
    "db_not_opened": "the database is not open yet",
    "db_unreachable": "the database does not answer",
    # -- vault, memory.vault
    "vault_missing": "the notes folder does not exist",
    "vault_not_a_directory": "the notes folder path is not a folder",
    "vault_unreadable": "the notes folder cannot be read",
    # -- voice
    "worker_not_running": "the voice worker is not running",
    "worker_starting": "the voice worker is starting",
    "cannot_speak": "no voice could be loaded",
    "cannot_hear": "speech recognition could not be loaded",
    "cannot_speak_or_hear": "neither a voice nor speech recognition could be loaded",
    "speech_model_missing": "the speech model is not installed; it can be downloaded",
    "speech_model_unsupported": "the speech model is not installed and cannot be downloaded",
    "speech_model_unverified": "the speech model has no recorded SHA-256 and is not loaded",
    "speech_model_corrupt": "the speech model's files do not match their SHA-256 and are not used",
    "fallback_voice": "speaking with the fallback voice; the configured one did not load",
    "mic_no_input": "no input from the microphone; retrying",
    "mic_retrying": "the microphone failed; retrying",
    "mic_not_started": "the microphone has not been opened yet",
    "mic_failed": "the microphone does not work",
    "speech_pauses": "noticeable pauses between spoken sentences",
    "vad_fallback": "simple speech detection; the neural detector could not be used",
    "headphones_recommended": "headphones recommended: the microphone can hear Nox's own voice",
    # -- tokens
    "token_missing": "there is no session token",
    "token_pending": "the session token has not been written yet",
    "token_not_restricted": "the token file could not be restricted to this account",
    # -- secrets
    "secrets_keyring": "PIN and tokens are in the system keyring",
    "secrets_file": "PIN and tokens are in an owner-only file (no system keyring)",
    "secrets_keyring_unreachable": "the system keyring cannot be reached; PIN changes are refused",
    "secrets_not_opened": "the secret store is not open yet",
    # -- ai.*
    "not_probed": "not checked yet",
    "usage_limit": "the usage limit is reached; tried again later",
    "login_required": "the sign-in has expired or is missing",
    "login_unverified": "the sign-in could not be verified",
    "not_installed": "the program is not installed",
    "model_not_pulled": "the model is not downloaded",
    "unreachable": "cannot be reached",
    "last_request_failed": "the last request failed",
    "provider_limited": "works with limits; the local log says why",
    "provider_unavailable": "does not answer; the local log says why",
    # -- system.disk
    "disk_probe_failed": "free disk space could not be read",
    "disk_critical": "the disk is almost full",
    "disk_low": "disk space is running low",
    # -- security.audit_write, security.audit_chain, security.pin
    "audit_write_failing": "the audit log cannot be written; changing actions are refused",
    "audit_entries_lost": "some audit entries could not be written",
    "audit_chain_broken": "the audit hash chain is broken",
    "audit_chain_error": "the audit chain could not be checked",
    "audit_chain_stalled": "the audit chain could not be checked in time",
    "audit_chain_pending": "the audit chain has not been checked yet",
    "audit_chain_slow": "the audit chain check is taking long",
    "pin_weak": "the PIN is shorter than today's minimum; it still works",
    # -- system.config
    "config_rejected": "a config file was rejected; defaults are used",
    # -- system.level (nox.health.degraded)
    "critical_degraded": "a critical component does not work; the components say which",
    # -- day
    "reminders_failing": "the reminder loop keeps failing",
    "calendar_failing": "a calendar cannot be fetched",
    "no_calendar": "no calendar connected; reminders work",
    # -- lan
    "lan_failed": "network access could not start",
    "lan_cert_check_failed": "the last certificate check failed",
    # -- memory.embeddings
    "embeddings_unavailable": "semantic search is not available",
    "vault_scan_failed": "the first scan of the notes failed",
    # -- pm
    "pm_indexing": "the notes are being indexed",
    # -- rl.vision
    "vision_unavailable": "the game image analysis is not available",
    # -- sensors
    "no_sensors": "no sensor runs on this computer",
    "sensor_failing": "a sensor reports errors",
    # -- plugin.*
    "plugin_unknown": "this plugin is not known",
    "plugin_worker_gone": "the plugin's process has ended",
    "plugin_starting": "the plugin is starting",
    "plugin_stopping": "the plugin is stopping",
    "plugin_not_spawned": "the plugin is enabled and not started yet",
    "plugin_not_enabled": "the plugin is not enabled",
    "plugin_profile_blocked": "the plugin is not active in this profile",
    "plugin_stopped": "the plugin is stopped",
    "plugin_failed": "the plugin failed",
    # -- twitch.login, obs.login
    "twitch_service_missing": "the Twitch sign-in is not available",
    "twitch_login_expired": "the Twitch sign-in has expired",
    "twitch_code_pending": "waiting for the code to be entered at Twitch",
    "twitch_unreachable": "Twitch cannot be reached",
    "twitch_signed_out": "not signed in to Twitch",
    "obs_login_failed": "OBS refused the sign-in",
}


def is_reason_code(reason: str) -> bool:
    """Whether `reason` may appear in `/health` as it is: empty, or a code listed above."""
    return reason == "" or reason in REASON_CODES


def gate_reason(component: str, reason: object) -> str:
    """`reason` if it may be shown to anyone, else `detail_in_log` (and its text in the local log).

    The one gate every `system.health_changed` and every `/health` reason passes through:
    `HealthService` for the checks, `nox.health.degraded` for the system level.
    """
    if isinstance(reason, str) and is_reason_code(reason):
        return reason
    return note_detail(component, DETAIL_IN_LOG, reason)


# -- component names -----------------------------------------------------------------------------

#: A component name `/health` may show as it is: dotted lower-case words, as the core names its own
#: checks (`system.disk`, `ai.claude_code`, `plugin.obs`). A plugin's id is its folder name, which
#: anyone can choose (a self-built plugin); a name outside this shape never reaches `/health`.
COMPONENT_PATTERN: Final = re.compile(r"[a-z][a-z0-9_]{0,31}(?:\.[a-z0-9][a-z0-9_-]{0,31}){0,3}")
#: The longest component name shown as it is.
COMPONENT_MAX: Final = 64
#: The first part of a name that is not shown, when that part itself may not be shown either.
_UNNAMED_PREFIX: Final = "component"


#: A placeholder: the first part of a name and `#<n>`. `#` never occurs in a name that is shown as
#: it is (`COMPONENT_PATTERN`), so no check - a plugin named `unnamed_1` included - can take a
#: placeholder's name and cover or fake another component's status.
PLACEHOLDER_PATTERN: Final = re.compile(r"[a-z][a-z0-9_]{0,31}\.#[1-9][0-9]{0,5}")


def is_public_component(name: str) -> bool:
    """Whether `name` may appear in `/health` and the health events as it is."""
    return len(name) <= COMPONENT_MAX and COMPONENT_PATTERN.fullmatch(name) is not None


def is_shown_component(name: str) -> bool:
    """Whether `name` may appear in `/health` at all: a public name or a placeholder."""
    return is_public_component(name) or PLACEHOLDER_PATTERN.fullmatch(name) is not None


def unnamed_component(name: str, number: int = 1) -> str:
    """The placeholder for a component whose own name may not be shown: `plugin.#2`.

    Only the first part survives (`plugin`), and only when it is a plain word; the rest - a path, a
    line break, a person's name in a folder - is replaced by a number.
    """
    head = name.split(".", 1)[0]
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", head):
        head = _UNNAMED_PREFIX
    return f"{head}.#{max(1, number)}"


#: How an absolute path starts: a Windows drive or share (`C:\`, `\\server\share`), a POSIX root or
#: a home (`/`, `~/`).
_PATH_START = r"(?:[A-Za-z]:[\\/]|\\\\[^\\/\s\"']+[\\/]|~?/(?=[^\s/]))"
#: A quoted path runs to its closing quote, spaces included (`'C:\Program Files\x'`, as Python
#: prints a path in an exception).
_QUOTED_PATH = re.compile(rf"(?<![\w])(['\"])({_PATH_START}[^'\"\r\n]*)\1")
#: An unquoted one runs until whitespace or a quote.
_BARE_PATH = re.compile(rf"(?<![\w:./~\\\]-]){_PATH_START}[^\s\"'<>|]*")


def _last_part(path: str) -> str:
    """`[path]/<last part of path>`, or `[path]` for a bare root."""
    parts = [p for p in re.split(r"[\\/]+", path) if p and not re.fullmatch(r"[A-Za-z]:", p)]
    return f"[path]/{parts[-1]}" if len(parts) > 1 else "[path]"


def mask_paths(text: str) -> str:
    """`text` with every absolute path reduced to its last part: `[path]/vault.db`.

    The local log keeps which file (its role) failed, not where it lives: the folders above it name
    the user, their drive layout and what else they keep. The logging filter masks only the user
    name in a path (`nox.core.redact`); a health detail is written whenever a component changes, so
    it hides the whole path.
    """
    text = _QUOTED_PATH.sub(lambda m: f"{m.group(1)}{_last_part(m.group(2))}{m.group(1)}", text)

    def bare(match: re.Match[str]) -> str:
        path = match.group(0).rstrip(".,;:)]}")
        return _last_part(path) + match.group(0)[len(path) :]

    return _BARE_PATH.sub(bare, text)


#: How long the same code for the same component stays quiet in the log when only its text moved.
DETAIL_REPEAT_S: Final = 600.0
_DIGITS = re.compile(r"\d+")


class _DetailNotes:
    """Logs the detail behind a code once per change and component, not once per health round.

    A detail with a number in it (free megabytes, a failure count, a p95 in milliseconds, lost audit
    entries) changes every round; the numbers are not part of what counts as a change. A new text
    under the same code is logged at most once per `repeat_s`; a new code at once. `forget` (the
    component recovered) clears the memory, so the same failure coming back is logged again.
    """

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        repeat_s: float = DETAIL_REPEAT_S,
    ) -> None:
        self._clock = clock
        self._repeat_s = repeat_s
        #: component -> (code, text with its numbers replaced, when it was logged)
        self._last: dict[str, tuple[str, str, float]] = {}

    def note(self, component: str, code: str, detail: Any) -> str:
        text = mask_paths(str(detail))
        key = _DIGITS.sub("#", text)
        now = self._clock()
        last = self._last.get(component)
        if last is not None and last[0] == code:
            if last[1] == key or now - last[2] < self._repeat_s:
                return code
        self._last[component] = (code, key, now)
        log.warning("health.detail", component=component, reason=code, detail=text)
        return code

    def forget(self, component: str) -> None:
        self._last.pop(component, None)


_notes = _DetailNotes()


def note_detail(component: str, code: str, detail: Any) -> str:
    """Log what lies behind `code` for `component` (to the local log only) and return `code`.

    `return HealthStatus.UNAVAILABLE, note_detail(name, "vault_unreadable", exc)`: the code goes to
    `/health`, the exception text to the log - with every path in it cut to its last part.
    """
    return _notes.note(component, code, detail)


def forget_detail(component: str) -> None:
    """`component` works again: the next detail it reports is logged even if it is the old one."""
    _notes.forget(component)


# -- AI providers --------------------------------------------------------------------------------


def _words(*phrases: str) -> re.Pattern[str]:
    """Whole words or phrases, never part of a longer word: `connect` is not in `disconnected`."""
    return re.compile(r"\b(?:" + "|".join(phrases) + r")\b", re.IGNORECASE)


#: A provider's own words -> the code. First match wins. Each needle is a whole word or phrase, so
#: "disconnected" is not a connection failure and "login" inside another word is not a login. The
#: order matters: "login not verified" is not "login required", and a limit is not a failed login.
_PROVIDER_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (_words("not probed yet"), "not_probed"),
    (_words("disabled in config"), "disabled"),
    (_words("usage limit"), "usage_limit"),
    (_words("login not verified"), "login_unverified"),
    (
        _words(
            "not signed in",
            "not logged in",
            "authenticate",
            "authentication",
            "oauth",
            "log in",
            "login",
        ),
        "login_required",
    ),
    (_words("command not found", "not installed", "no such file", "cannot start"), "not_installed"),
    (_words("not pulled"), "model_not_pulled"),
    (
        _words(
            "timeout",
            "timed out",
            "unreachable",
            "connect",
            "connection",
            "connecterror",
            "connecttimeout",
        ),
        "unreachable",
    ),
    (_words("last request failed"), "last_request_failed"),
)


def provider_reason_code(status: HealthStatus, reason: str) -> str:
    """The code for what an AI provider said about itself (`AiProvider.health`).

    A provider's reason is written for the authenticated provider card and can carry a version, a
    model name or an exception text; `/health` - and a paired device - gets the code instead.
    """
    if is_reason_code(reason):
        return reason
    if status is HealthStatus.AVAILABLE:
        return OK
    for pattern, code in _PROVIDER_PATTERNS:
        if pattern.search(reason):
            return code
    return "provider_limited" if status is HealthStatus.LIMITED else "provider_unavailable"
