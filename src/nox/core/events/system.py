"""Payload models for the core itself: system lifecycle, health, security, voice, the
model router, the pet, plugins and Rocket League."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from nox.core.events.base import HealthStatus


class HealthChanged(BaseModel):
    component: str
    status: HealthStatus
    reason: str = ""


class ModeChanged(BaseModel):
    previous: str
    current: str
    layers: list[str] = Field(default_factory=list)
    reason: str = ""
    # a game (e.g. Rocket League) is in the foreground: background work pauses
    game_running: bool = False


class StateChanged(BaseModel):
    path: str  # dotted path in NoxState, e.g. "assistant.mood.energy"
    old: Any = None
    new: Any = None
    version: int


class TranscriptReady(BaseModel):
    text: str
    language: str
    confidence: float = Field(ge=0.0, le=1.0)
    addressed_to_nox: bool
    duration_ms: int
    latency_ms: int
    #: Taken as meant for Nox only because it followed Nox's answer - no wake word, no key.
    follow_up: bool = False


class VoiceKillPhrase(BaseModel):
    """Emitted by the voice worker when "Nox Notaus"/"Nox emergency stop" is heard.

    Never via the LLM.
    """

    by: str = "voice"
    reason: str = "kill phrase"
    language: str = ""


class VoiceStopPhrase(BaseModel):
    """A stop phrase ("Stopp") was heard. Carries no words."""

    language: str = ""


class VoiceSttFailed(BaseModel):
    """Words meant for Nox could not be recognised. Carries no words."""

    language: str = ""
    #: How many failed in a row.
    failures: int = 1


class VoiceCaptureNotice(BaseModel):
    """The voice worker's microphone changed state in a way the user should hear about."""

    notice: Literal["deaf", "recovered", "unstable"]
    #: Why, as the voice health code (`ok`, `mic_retrying`, `mic_no_input`): never a system
    #: message or a device name.
    reason: str = ""


class TtsStarted(BaseModel):
    text: str
    channel: str  # private | stream | both
    engine: str
    utterance_id: str


class TtsLevel(BaseModel):
    """RMS loudness (0..1) of the audio block just played, measured at the output device."""

    utterance_id: str
    channel: str  # private | stream | both
    level: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    #: The paired node that played it (its voice satellite); empty: this core.
    device: str = ""


class AiRequestStarted(BaseModel):
    request_id: str
    provider: str
    role: str  # classify | chat | reason | code | background
    mode: str


class AiRequestCancelled(BaseModel):
    request_id: str
    provider: str


class AiResponseReady(BaseModel):
    request_id: str
    provider: str
    text: str
    latency_ms: int
    tokens_in: int | None = None
    tokens_out: int | None = None
    degraded: bool = False
    degraded_reason: str = ""


class AiRequestFailed(BaseModel):
    request_id: str
    provider: str
    error: str
    fallback_to: str | None = None


class AiProviderLimited(BaseModel):
    """A provider's plan limit is used up. Published once per limit, when the router first learns
    of it; the provider is out of the chain until `until`."""

    provider: str
    kind: str  # five_hour | seven_day | seven_day_opus | seven_day_sonnet | overage | unknown
    until: str  # ISO 8601, UTC
    estimated: bool = False  # `until` is a default delay: the provider did not say when
    #: What answers meanwhile: `local` (a local model), `rules` (fixed answers only) or `none`.
    fallback: str = "rules"


class AiTurnFailed(BaseModel):
    """A turn got no answer from any model. `cause` is a `NoProviderCause`; `until` is set for a
    limit (ISO 8601, UTC) and `estimated` says it is a default delay."""

    cause: str
    language: str = "de"
    until: str = ""
    estimated: bool = False


class PetStateChanged(BaseModel):
    functional: str  # idle|listening|thinking|speaking|working|error|muted|privacy|unavailable
    mood: dict[str, float] = Field(default_factory=dict)
    expression: str = "normal"  # one of the 21 expression states
    intensity: float = Field(default=0.5, ge=0.0, le=1.0)
    #: A held posture on top of the state, for what Nox is unsure of or waits to be answered:
    #: "unsure" (the last thing heard was recognised with low confidence) or "asking" (a question
    #: waits for the user's answer). Always shown with a word next to it; "" when neither.
    posture: Literal["", "unsure", "asking"] = ""
    #: Why the figure rests while Nox is otherwise idle: "microphone_off" (no capture allowed) or
    #: "quiet_hours"; "" when it is awake. A muted Nox is the functional state `muted`.
    rest: Literal["", "microphone_off", "quiet_hours"] = ""
    #: The user's quiet hours are on (awake or not): the figure moves less.
    quiet: bool = False


class SubtitleShown(BaseModel):
    """The sentence being said, for the caption under the desktop pet."""

    utterance_id: str
    text: str = Field(max_length=400)


class SubtitleCleared(BaseModel):
    """The caption is over: the sentence ended, or something made it unwelcome."""

    utterance_id: str = ""


class PrivacyModeChanged(BaseModel):
    previous: str
    current: str  # full | balanced | private | offline
    by: str  # user | hotkey | telegram | system
    #: Same numbering as `CaptureChanged.seq`/`epoch`, so a worker never lets an older mode event
    #: relax a newer mode. 0 / "" means unnumbered: such an event may only tighten the mode.
    seq: int = 0
    epoch: str = ""


class CaptureChanged(BaseModel):
    microphone: bool
    camera: bool
    screen: bool
    cloud: bool
    #: Rises with every state the privacy service hands out (event or registration reply), so a
    #: worker can drop a state that a newer one already overtook. 0 means unnumbered: such a state
    #: may only tighten what a worker holds.
    seq: int = 0
    #: Names the core instance that numbered it; new after every core start, where `seq` starts
    #: again from one. Stamps of different epochs are not compared.
    epoch: str = ""


class KillSwitch(BaseModel):
    by: str  # hotkey | tray | ui | telegram | voice | supervisor
    reason: str = ""
    #: The stop is a panic: whoever has to act before it ends does so now.
    panic: bool = False


class PermissionRequested(BaseModel):
    request_id: str
    agent: str
    tool: str
    action: str
    mode: str
    risk: str
    target: str = ""
    #: The whole call, readable: arguments, command line, address. Invisible characters are
    #: written out and secret values hidden. Delivered only to clients that may answer.
    detail: str = ""
    detail_truncated: bool = False
    #: A value in `detail` is hidden; the prompt says so.
    detail_masked: bool = False
    #: When an unanswered question becomes "no" (ISO 8601), so every dashboard can count down.
    expires_at: str = ""
    #: How long a remembered "allow" lasts, so the button can say so instead of "always".
    remember_ttl_s: float = 0.0
    #: The words that led here were spoken at a node's voice satellite: its name, shown as
    #: "von Sprach-Satellit <name>". Empty for everything else.
    voice_satellite: str = ""
    #: Where the call runs, set by the core's router from its registry (never from the model or
    #: a tool's text): a node's id and label, or "core" and this core's computer name once nodes
    #: are paired. Both empty for a call here while no node is paired.
    device_id: str = ""
    device_name: str = ""


class PermissionDecided(BaseModel):
    request_id: str
    decision: str  # allow | confirm | deny
    rule_id: str
    by: str  # policy (no answer in time, or a rule) | the answering client's id | pin
    reason: str = ""


class ProfileSwitchFailed(BaseModel):
    """A mode switch could not apply the security profile `target`."""

    target: str
    #: The profile in force now.
    active: str
    #: Nox fell back to a stricter profile than the one it was in.
    closed: bool = False


class AuditEntry(BaseModel):
    seq: int
    actor: str
    tool: str
    action: str
    target: str = ""
    decision: str
    result: str  # ok | denied | failed | aborted
    task_id: str | None = None
    prev_hash: str
    hash: str


class PluginLifecycle(BaseModel):
    plugin_id: str
    version: str
    reason: str = ""


class HealthReport(BaseModel):
    components: dict[str, HealthChanged]
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
