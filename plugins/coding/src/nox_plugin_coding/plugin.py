"""Coding assistant plugin (`coding` profile only, `plugins/coding/manifest.yaml`).

Wraps `SessionRunner` (`.session`, a resumable, tool-enabled Claude Code CLI session) as four tools
- `coding.session.start`, `coding.session.status.read`, `coding.session.stop`,
`coding.review.request` - and terminates every active session on `security.kill_switch` (never
leave a session running unattended). No `network.egress`: the Claude Code CLI authenticates and
talks to Anthropic itself; this plugin makes no HTTP calls of its own.

`coding.session.start`'s `target` (the workspace root) must resolve under one of the manifest's
configured `filesystem_roots` (kept in step with `config/profiles/coding.yaml` by hand) - an out-
of-root target fails in the tool handler as a `ValueError`, the same "schema validation failure,
not an ambiguous confirm" pattern `obs.scene.switch` uses for its allow-listed `target` (PM and
Coding).
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from nox.core.state import PrivacyMode
from nox.plugins.api import PluginApi

from .review import format_review
from .session import (
    DEFAULT_ALLOWED_TOOLS,
    DEFAULT_MAX_TURNS,
    DEFAULT_PERMISSION_MODE,
    MAX_REPAIR_ATTEMPTS,
    SESSION_TIMEOUT_S,
    SessionOutcome,
    SessionRecord,
    SessionRunner,
    SessionStage,
    ToolUseEvent,
)

EV_STARTED = "coding.session_started"
EV_PROGRESS = "coding.session_progress"
EV_ENDED = "coding.session_ended"
EV_FAILED = "coding.session_failed"


# ---- tool input models ------------------------------------------------------------------------


class EmptyInput(BaseModel):
    """Tools that take no arguments."""


class SessionStartInput(BaseModel):
    target: str = Field(..., min_length=1, description="workspace root, absolute path")
    prompt: str = Field(..., min_length=1, max_length=20000)
    story_id: str = ""
    project_id: str = ""
    max_turns: int = Field(default=DEFAULT_MAX_TURNS, ge=1, le=200)


class SessionStatusReadInput(BaseModel):
    session_id: str = Field(..., min_length=1)


class SessionStopInput(BaseModel):
    session_id: str = Field(..., min_length=1)
    reason: str = "cancelled"


class ReviewRequestInput(BaseModel):
    session_id: str = Field(..., min_length=1)


def _under_any_root(target: str, roots: list[str]) -> bool:
    """Same allow-list pattern as `obs.scene.switch`'s `scene_set` check : a runtime
    config list, checked in the handler, an out-of-list target is a validation failure."""
    if not roots:
        return False
    try:
        resolved = Path(target).resolve()
    except OSError:
        return False
    for root in roots:
        try:
            root_resolved = Path(root).resolve()
        except OSError:
            continue
        if resolved == root_resolved or root_resolved in resolved.parents:
            return True
    return False


class CodingPlugin:
    def __init__(self, api: PluginApi) -> None:
        self.api = api
        self.roots: list[str] = [str(r) for r in api.config.get("filesystem_roots", [])]
        self.runner = SessionRunner(
            command=str(api.config.get("command", "claude")),
            gate=self._privacy_refusal,
            default_model=api.config.get("model", "sonnet") or None,
            permission_mode=str(api.config.get("permission_mode", DEFAULT_PERMISSION_MODE)),
            allowed_tools=tuple(api.config.get("allowed_tools", DEFAULT_ALLOWED_TOOLS)),
            max_repair_attempts=int(api.config.get("max_repair_attempts", MAX_REPAIR_ATTEMPTS)),
            default_max_turns=int(api.config.get("max_turns", DEFAULT_MAX_TURNS)),
            session_timeout_s=float(api.config.get("session_timeout_s", SESSION_TIMEOUT_S)),
        )
        self._unsub_kill_switch: Any = None
        self._unsubs: list[Any] = []

    # -- lifecycle ---------------------------------------------------------------------------

    async def start(self) -> None:
        self._unsub_kill_switch = self.api.events.on("security.kill_switch", self._on_kill_switch)
        self._unsubs = [
            self.api.events.on("privacy.mode_changed", self._on_privacy_mode),
            self.api.events.on("security.panic", self._on_privacy_mode),
            self.api.events.on("ai.provider_limited", self._on_provider_limited),
        ]

    async def stop(self) -> None:
        if self._unsub_kill_switch is not None:
            self._unsub_kill_switch()
            self._unsub_kill_switch = None
        for unsubscribe in self._unsubs:
            unsubscribe()
        self._unsubs = []
        await self.runner.terminate_all(reason="plugin_stop")

    # -- security.kill_switch --------------------------------------------------------------------

    async def _on_kill_switch(self, _name: str, _payload: dict[str, Any]) -> None:
        """Terminate every active session's subprocess immediately."""
        await self._terminate(
            "kill_switch",
            "security.kill_switch engaged",
            "session terminated by the kill switch",
        )

    async def _on_privacy_mode(self, _name: str, _payload: dict[str, Any]) -> None:
        """A switch to private or offline (panic forces offline) ends what is running: it sends
        the workspace to the cloud for as long as it lives."""
        if why := self._privacy_refusal():
            await self._terminate(why, why, "session terminated by the privacy mode")

    async def _on_provider_limited(self, _name: str, payload: dict[str, Any]) -> None:
        if payload.get("provider") != "claude_code":
            return
        try:
            until = datetime.fromisoformat(str(payload.get("until", "")))
        except ValueError:
            return
        self.runner.block_until(until if until.tzinfo else until.replace(tzinfo=UTC))
        if payload.get("kind") == "overage":  # what runs now runs on billed extra usage
            why = "the plan is used up: going on would be billed as extra usage"
            await self._terminate(why, why, "session terminated by the plan limit")

    def _privacy_refusal(self) -> str:
        mode = self.api.privacy.mode
        if mode not in (PrivacyMode.PRIVATE, PrivacyMode.OFFLINE):
            return ""
        return f"privacy mode {mode.value} does not allow the cloud"

    async def _terminate(self, reason: str, why: str, detail: str) -> None:
        """End every active session and report each one, so nothing is left silently dangling.
        Must never raise into the event bus."""
        terminated = await self.runner.terminate_all(reason=reason)
        for record in terminated:
            try:
                await self.api.events.emit(
                    EV_FAILED,
                    {
                        "session_id": record.session_id,
                        "reason": why,
                        "repair_attempts": record.repair_attempts,
                        "detail": detail,
                        **_sizes(record),
                    },
                )
            except Exception as exc:  # noqa: BLE001 - kill switch reporting must never raise
                self.api.log.warning(
                    "coding.kill_switch_report_failed", session_id=record.session_id, error=str(exc)
                )

    # -- progress callback -------------------------------------------------------------------------

    async def _on_started(self, record: SessionRecord) -> None:
        await self.api.events.emit(
            EV_STARTED,
            {
                "session_id": record.session_id,
                "story_id": "",
                "project_id": "",
                "workspace": record.workspace,
            },
        )

    async def _on_progress(
        self, record: SessionRecord, stage: SessionStage, tool_event: ToolUseEvent | None
    ) -> None:
        payload: dict[str, Any] = {
            "session_id": record.session_id,
            "stage": stage.value,
            "detail": "",
            "tool_name": "",
            "files": [],
        }
        if tool_event is not None:
            payload["tool_name"] = tool_event.tool_name
            touched = tool_event.file_touched
            payload["files"] = [touched] if touched else []
            payload["detail"] = f"{tool_event.tool_name} {touched}".strip()
        await self.api.events.emit(EV_PROGRESS, payload)

    # -- tools -------------------------------------------------------------------------------------

    async def session_start(self, data: SessionStartInput) -> dict[str, Any]:
        if not _under_any_root(data.target, self.roots):
            raise ValueError(
                f"{data.target!r} is not under a configured coding workspace root ({self.roots!r})"
            )
        record = await self.runner.run_with_repair(
            workspace=data.target,
            prompt=data.prompt,
            max_turns=data.max_turns,
            on_started=self._on_started,
            on_progress=self._on_progress,
            on_cancelled=self._report_cancelled,
        )
        await self._report_outcome(record)
        return _snapshot(record)

    async def session_status_read(self, data: SessionStatusReadInput) -> dict[str, Any]:
        record = self.runner.get(data.session_id)
        if record is None:
            return {"session_id": data.session_id, "found": False}
        return {"found": True, **_snapshot(record)}

    async def session_stop(self, data: SessionStopInput) -> dict[str, Any]:
        record = await self.runner.cancel(data.session_id, reason=data.reason)
        if record is None:
            return {"session_id": data.session_id, "found": False}
        await self.api.events.emit(
            EV_ENDED,
            {
                "session_id": record.session_id,
                "outcome": record.outcome.value,
                "summary": data.reason,
                "repair_attempts": record.repair_attempts,
                **_sizes(record),
            },
        )
        return {"found": True, **_snapshot(record)}

    async def review_request(self, data: ReviewRequestInput) -> dict[str, Any]:
        record = self.runner.get(data.session_id)
        review = format_review(record)
        return {"session_id": data.session_id, "text": review.as_text(), **review.as_dict()}

    async def _report_cancelled(self, record: SessionRecord) -> None:
        try:
            await self.api.events.emit(
                EV_ENDED,
                {
                    "session_id": record.session_id,
                    "outcome": record.outcome.value,
                    "summary": record.last_error,
                    "repair_attempts": record.repair_attempts,
                    **_sizes(record),
                },
            )
        except Exception as exc:  # noqa: BLE001 - the cancellation must still go up
            self.api.log.warning(
                "coding.cancel_report_failed", session_id=record.session_id, error=str(exc)
            )

    async def _report_outcome(self, record: SessionRecord) -> None:
        if record.outcome is SessionOutcome.ENDED:
            await self.api.events.emit(
                EV_ENDED,
                {
                    "session_id": record.session_id,
                    "outcome": record.outcome.value,
                    "summary": record.last_result_text[:500],
                    "repair_attempts": record.repair_attempts,
                    **_sizes(record),
                },
            )
        elif record.outcome is SessionOutcome.FAILED:
            review = format_review(record)
            await self.api.events.emit(
                EV_FAILED,
                {
                    "session_id": record.session_id,
                    "reason": record.last_error,
                    "repair_attempts": record.repair_attempts,
                    "detail": review.as_text(),
                    **_sizes(record),
                },
            )


def _sizes(record: SessionRecord) -> dict[str, Any]:
    """How much went to the cloud and came back, for the core's cloud record."""
    return {
        "model": record.model,
        "chars_in": record.chars_in,
        "chars_out": record.chars_out,
        "input_units": record.input_units,
        "output_units": record.output_units,
        "cost": record.cost,
        "limit_resets_at": record.limit_resets_at,
    }


def _snapshot(record: SessionRecord) -> dict[str, Any]:
    return {
        "session_id": record.session_id,
        "cli_session_id": record.cli_session_id,
        "workspace": record.workspace,
        "stage": record.stage.value,
        "outcome": record.outcome.value,
        "repair_attempts": record.repair_attempts,
        "files_touched": list(record.files_touched),
        "last_error": record.last_error,
        #: The session's own last words - why it did or did not change anything.
        "summary": record.last_result_text[:500],
    }


def create(api: PluginApi) -> CodingPlugin:
    plugin = CodingPlugin(api)
    api.tools.register(
        "coding.session.start",
        SessionStartInput,
        plugin.session_start,
        "medium",
        description="Start a resumable, tool-enabled Claude Code session scoped to a workspace.",
        side_effects=True,
        local=True,
    )
    api.tools.register(
        "coding.session.status.read",
        SessionStatusReadInput,
        plugin.session_status_read,
        "read",
        description="Read the current status of a tracked coding session.",
        side_effects=False,
        local=True,
    )
    api.tools.register(
        "coding.session.stop",
        SessionStopInput,
        plugin.session_stop,
        "low",
        description="Cancel a running coding session gracefully.",
        side_effects=True,
        local=True,
    )
    api.tools.register(
        "coding.review.request",
        ReviewRequestInput,
        plugin.review_request,
        "medium",
        description="Short triage of a coding session's outcome: what, why, next.",
        side_effects=False,
        local=True,
    )
    return plugin
