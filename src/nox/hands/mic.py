"""`mic.record_long`: record a longer stretch of speech, but only with stored consent.

For dictation of the user's own voice this is one thing; for a lesson or a meeting it records other
people, which is lawful only with their consent (§ 201 StGB). So the guard is simple and below the
model: the call names a `context`, and unless `ConsentRepository.has_consent(context)` is true the
tool refuses - no entry, no recording. The confirmation shows who agreed, to which wording and
when. While recording, a visible indicator is on (mic event) - without one there is no tool - and
the raw audio is deleted as soon as it is transcribed (default), so nothing lingers on disk.

Consent alone is not enough: the privacy state must allow the microphone as well (capture setting,
panic, safe mode, privacy zone - `PrivacyService.allows_capture("microphone")`), asked on every
call. Without a way to ask, the tool refuses (fail closed), so a backend wired later cannot record
past the gate the voice worker obeys. Both gates are asked again while the recording runs: panic,
safe mode, a zone, the capture switch, a withdrawn or expired consent stop it, and what was
recorded is discarded.

The capture + transcription backend is injected (`Transcriber`); this module owns only the consent
and privacy gates, the indicator, the stop and the delete-after-transcription contract. HIGH risk,
CONFIRM, never rememberable.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import BaseModel, Field

from nox.core.logging import get_logger
from nox.hands.consents import ConsentRepository
from nox.security.model import Risk
from nox.tools.registry import ToolRegistry, ToolSpec

log = get_logger(__name__)

__all__ = ["Transcriber", "register_mic_tool"]

#: Records for up to `seconds`, transcribes, deletes the raw audio, returns the transcript. The
#: core supplies the real one (local Whisper); a test supplies a fake. It must not persist audio,
#: and on cancellation it must stop capturing and drop what it has.
Transcriber = Callable[[int], Awaitable[str]]
#: Turns the recording indicator on/off (pet, tray, dashboard). Injected.
Indicator = Callable[[bool], Awaitable[None]]
#: True while the privacy state allows the microphone right now. Injected.
CaptureAllowed = Callable[[], bool]

#: How often a running recording asks whether it may go on.
_RECHECK_S = 0.1


class MicInput(BaseModel):
    context: str = Field(min_length=1)
    seconds: int = Field(default=60, ge=1, le=3600)


def register_mic_tool(
    registry: ToolRegistry,
    *,
    consents: ConsentRepository,
    transcribe: Transcriber,
    indicator: Indicator,
    allows_capture: CaptureAllowed | None = None,
) -> None:
    def refusal(context: str) -> dict[str, Any] | None:
        """Why nothing may be recorded for this context right now, or None."""
        if allows_capture is None or not allows_capture():
            log.info("mic.record_refused_capture_off", context=context)
            return {
                "ok": False,
                "error": "capture.not_allowed",
                "detail": (
                    "the microphone is not allowed right now (capture setting, panic, safe mode "
                    "or a privacy zone)"
                ),
            }
        if not consents.has_consent(context):
            log.info("mic.record_refused_no_consent", context=context)
            return {
                "ok": False,
                "error": "consent.missing",
                "detail": (
                    f"no valid consent for context {context!r}; recording others needs "
                    "their consent first (store it with the consent tool/dashboard)"
                ),
            }
        return None

    async def record(payload: dict[str, Any]) -> dict[str, Any]:
        model = MicInput.model_validate(payload)
        if (refused := refusal(model.context)) is not None:
            return refused
        recording: asyncio.Future[str] | None = None
        try:
            await indicator(True)
            # Switching the indicator on takes a moment in which a stop may have come.
            if (refused := refusal(model.context)) is not None:
                return refused
            recording = asyncio.ensure_future(transcribe(model.seconds))
            while True:
                done, _ = await asyncio.wait({recording}, timeout=_RECHECK_S)
                if (refused := refusal(model.context)) is not None:
                    return refused
                if done:
                    break
            transcript = recording.result()
        finally:
            try:
                if recording is not None and not recording.done():
                    recording.cancel()
                    # The indicator stays on until the capture has really ended.
                    await asyncio.wait({recording})
            finally:
                await indicator(False)
        return {"ok": True, "transcript": transcript, "raw_audio_kept": False}

    def preview(payload: dict[str, Any]) -> dict[str, Any]:
        """The confirmation names the consent the recording would rest on."""
        rows = consents.active_for(str(payload.get("context", "")))
        shown = "\n".join(
            f"who: {row.who} | granted: {row.granted_at[:10]} | "
            f"valid until: {row.expires_at[:10]} | wording: {row.wording}"
            for row in rows
        )
        return {**payload, "consent": shown or "none stored or still valid"}

    registry.register(
        ToolSpec(
            name="mic.record_long",
            description="Record and transcribe speech; needs a stored consent for the context.",
            input_model=MicInput,
            risk=Risk.HIGH,
            handler=record,
            side_effects=True,
            local=True,
            rememberable=False,
            targets=lambda p: str(p.get("context", "")),
            preview=preview,
        )
    )
