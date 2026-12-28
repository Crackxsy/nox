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
from collections.abc import Mapping
from typing import Any, Final

from nox.core.events import HealthStatus
from nox.core.logging import get_logger

__all__ = [
    "DETAIL_IN_LOG",
    "OK",
    "PROBE_ERROR",
    "PROBE_TIMEOUT",
    "REASON_CODES",
    "is_reason_code",
    "note_detail",
    "provider_reason_code",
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
    "mic_not_allowed": "the microphone is not allowed right now; Nox does not listen",
    "mic_failed": "the microphone does not work",
    "speech_pauses": "noticeable pauses between spoken sentences",
    "vad_fallback": "simple speech detection; the neural detector could not be used",
    "headphones_recommended": "headphones recommended: the microphone can hear Nox's own voice",
    # -- tokens
    "token_missing": "there is no session token",
    "token_pending": "the session token has not been written yet",
    "token_not_restricted": "the token file could not be restricted to this account",
    "token_file_blocked": "the old token file is held open or read-only",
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
    "config_unreadable": "a settings file cannot be used; protective settings at their strictest",
    "config_settings_ignored": "some settings were not used; nox doctor names them",
    "config_strict_values": "protective settings hold their strictest value; nox doctor names them",
    # -- data.backup
    "db_restored": "the database was damaged and a backup was put back; nox backup status",
    "db_started_empty": "the database was damaged, no backup was usable: safe mode, empty memory",
    "backup_failed": "the last backup failed; the local log says why",
    "backup_no_space": "the last backup failed: not enough space",
    "backup_not_private": "the last backup could not be made readable by this account only",
    "backups_off": "automatic backups are switched off",
    "backup_pending": "no backup yet; the first one follows shortly",
    "backup_overdue": "the last backup is older than planned",
    # -- privacy.transcripts
    "transcripts_not_kept": "conversation text is not kept (0 days)",
    "transcripts_older_waiting": "0 days set; older turns wait for a decision: nox transcripts",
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
    "plugin_disconnected": "the plugin lost its connection to the core; offline until it returns",
    "plugin_not_registered": "the plugin is connected but has not registered again; still offline",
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


class _DetailNotes:
    """Logs the detail behind a code once per change and component, not once per health round."""

    def __init__(self) -> None:
        self._last: dict[str, tuple[str, str]] = {}

    def note(self, component: str, code: str, detail: Any) -> str:
        text = str(detail)
        if self._last.get(component) != (code, text):
            self._last[component] = (code, text)
            log.warning("health.detail", component=component, reason=code, detail=text)
        return code


_notes = _DetailNotes()


def note_detail(component: str, code: str, detail: Any) -> str:
    """Log what lies behind `code` for `component` (to the local log only) and return `code`.

    `return HealthStatus.UNAVAILABLE, note_detail(name, "vault_unreadable", exc)`: the code goes to
    `/health`, the exception text to the log.
    """
    return _notes.note(component, code, detail)


# -- AI providers --------------------------------------------------------------------------------

#: A provider's own words -> the code. First match wins; matched case-insensitively. The order
#: matters: "login not verified" is not "login required", and a limit is not a failed login.
_PROVIDER_PATTERNS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("not probed yet",), "not_probed"),
    (("disabled in config",), "disabled"),
    (("usage limit",), "usage_limit"),
    (("login not verified",), "login_unverified"),
    (
        ("not signed in", "not logged in", "authenticate", "oauth", "log in", "login"),
        "login_required",
    ),
    (("command not found", "not installed", "no such file", "cannot start"), "not_installed"),
    (("not pulled",), "model_not_pulled"),
    (("timeout", "timed out", "unreachable", "connect"), "unreachable"),
    (("last request failed",), "last_request_failed"),
)


def provider_reason_code(status: HealthStatus, reason: str) -> str:
    """The code for what an AI provider said about itself (`AiProvider.health`).

    A provider's reason is written for the authenticated provider card and can carry a version, a
    model name or an exception text; `/health` gets the code instead.
    """
    if is_reason_code(reason):
        return reason
    if status is HealthStatus.AVAILABLE:
        return OK
    lowered = reason.lower()
    for needles, code in _PROVIDER_PATTERNS:
        if any(needle in lowered for needle in needles):
            return code
    return "provider_limited" if status is HealthStatus.LIMITED else "provider_unavailable"
