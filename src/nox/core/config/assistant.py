"""Sections that tune the assistant itself: voice, language models, the pet, attention, memory,
the proactive layer and the local sensors.
"""

from __future__ import annotations

from typing import Literal, get_args

from pydantic import Field, field_validator, model_validator

from nox.core.config.games import DEFAULT_GAME_PROCESSES
from nox.core.config.types import StrictSection, require_ordered
from nox.core.logging import get_logger

log = get_logger(__name__)

__all__ = [
    "AiConfig",
    "AiProvidersConfig",
    "AiRouterConfig",
    "AttentionConfig",
    "ClaudeCodeProviderConfig",
    "MemoryConfig",
    "OllamaProviderConfig",
    "PetConfig",
    "ProactiveConfig",
    "QuietHoursConfig",
    "SensorForegroundConfig",
    "SensorGameConfig",
    "SensorIdleConfig",
    "SensorResourcesConfig",
    "SensorsConfig",
    "SttConfig",
    "TtsConfig",
    "VoiceChannelsConfig",
    "VoiceConfig",
]


# ---- voice --------------------------------------------------------------------------------------


#: Whisper sizes faster-whisper downloads by name. Bigger is more accurate and slower; `small` on
#: the CPU answers in about a second for a short sentence.
WhisperModel = Literal["tiny", "base", "small", "medium", "large-v3-turbo"]
#: `ui` (the default) follows the interface language (`nox.core.config.speech`). `de` and `en`
#: fix the language; `auto` detects it but stays with German unless the audio is clearly English.
#: Plain detection turned "Hallo Nox" into "Hello Nox" and answered in English.
SttLanguage = Literal["ui", "de", "en", "auto"]
#: Words Whisper is told to expect. Without them "Lass uns streamen" came back as "striam".
DEFAULT_STT_VOCABULARY = [
    "Nox",
    "Stream",
    "streamen",
    "Twitch",
    "OBS",
    "Szene",
    "Clip",
    "Chat",
    "Minecraft",
    "Rocket League",
]


class SttConfig(StrictSection):
    engine: str = "faster-whisper"
    model: WhisperModel = "small"
    device: str = "cpu"
    language: SttLanguage = "ui"
    vocabulary: list[str] = Field(default_factory=lambda: list(DEFAULT_STT_VOCABULARY))
    vad: bool = True
    wake_word: str = "Nox"
    push_to_talk_hotkey: str = "ctrl+alt+space"
    #: `ptt_only` (the default) opens the microphone only while push-to-talk is held: nothing is
    #: captured, let alone transcribed, unless the user asks for it. `continuous` keeps the
    #: microphone open behind the wake-word gate, which costs CPU and needs a wake-word model to be
    #: precise — switch to it deliberately.
    listening_mode: Literal["continuous", "ptt_only"] = "ptt_only"
    #: `openwakeword` is used when the package and a model file are both available, and falls back
    #: to `text` - matching on the transcript - with a `limited` health reason otherwise.
    wake_word_engine: Literal["openwakeword", "text"] = "openwakeword"
    #: Model file for the acoustic detector, relative to `<models_dir>/openwakeword` or absolute.
    #: Empty = every model file in that directory. openWakeWord ships no model for "Nox".
    wake_word_model: str = ""
    wake_word_threshold: float = Field(default=0.5, ge=0.0, le=1.0)
    #: How long a detection keeps the gate open for the utterance that follows it.
    wake_window_s: float = Field(default=8.0, gt=0.0)
    #: After Nox has answered a spoken request, the next sentence needs no wake word when it
    #: starts within this many seconds (hands-free listening only). 0 = always say the name.
    conversation_window_s: float = Field(default=8.0, ge=0.0)
    #: Keeps the voice kill phrase reachable without an acoustic model for it: short segments are
    #: still transcribed, checked for the kill phrase and then discarded, never reported.
    kill_phrase_watchdog: bool = True
    kill_watchdog_max_ms: int = Field(default=2500, ge=0)

    @field_validator("model", mode="before")
    @classmethod
    def _known_model(cls, value: object) -> object:
        if isinstance(value, str) and value not in get_args(WhisperModel):
            log.warning("config.stt.unknown_model", value=value, using="small")
            return "small"
        return value

    @field_validator("language", mode="before")
    @classmethod
    def _known_language(cls, value: object) -> object:
        if isinstance(value, str) and value not in get_args(SttLanguage):
            log.warning("config.stt.unknown_language", value=value, using="ui")
            return "ui"
        return value


class TtsConfig(StrictSection):
    #: Supertonic 3 is the default; when its model files or its extra are missing the worker speaks
    #: with Piper and reports `limited` (`nox.worker.main.load_tts`).
    engine: Literal["piper", "kokoro", "supertonic"] = "supertonic"
    #: Empty = the engine's own default (Supertonic: F3). Deliberately not "F3" here: a voice name
    #: belongs to one engine, and switching the engine to Piper must not inherit a Supertonic name.
    voice: str = ""
    rate: float = Field(default=1.0, gt=0.0, le=4.0)
    volume: float = Field(default=0.8, ge=0.0, le=1.0)
    streaming: bool = True
    #: Supertonic flow-matching steps: fewer is faster, more is slightly more natural (upstream
    #: uses 8). Ignored by the other engines.
    steps: int = Field(default=5, ge=1, le=32)
    #: Sentences synthesised while the one before them is still heard, so a long answer has no
    #: pause at every sentence boundary. 0 = off (each sentence is synthesised when its turn
    #: comes); 2 is the most that is ever worth the work.
    prefetch_sentences: int = Field(default=1, ge=0, le=2)
    #: The most audio one look-ahead sentence may buffer, in seconds.
    prefetch_buffer_s: float = Field(default=20.0, gt=0.0, le=120.0)
    #: The look-ahead only starts while the machine's processor load is below this fraction: with
    #: a game keeping it busy a sentence is synthesised when its turn comes, never in its way.
    prefetch_cpu_ceiling: float = Field(default=0.85, gt=0.0, le=1.0)
    #: Fade of the first and last milliseconds of each sentence (no click between sentences).
    edge_fade_ms: float = Field(default=4.0, ge=0.0, le=20.0)
    #: Cut the silence the engine leaves in front of and behind each sentence (about half a
    #: second each on the default engine), so sentences follow each other closely.
    trim_silence: bool = True
    #: What counts as silence there, in dBFS.
    silence_threshold_db: float = Field(default=-50.0, ge=-90.0, le=-20.0)
    #: Write numbers, dates, units and abbreviations out in words before the engine reads them.
    normalize_text: bool = True


class VoiceChannelsConfig(StrictSection):
    private_device: str = ""
    stream_device: str = ""
    routing: Literal["private", "stream", "both", "mute"] = "private"


class VadConfig(StrictSection):
    """Which detector tells speech from other sound, and how sure it must be."""

    #: `silero` is the neural detector (MIT, bundled with the voice extra); it falls back to
    #: `energy` - loudness only, which calls any loud sound speech - when its model or runtime is
    #: missing or too slow, and the voice health line says so.
    engine: Literal["silero", "energy"] = "silero"
    #: A Silero model file, relative to `<models_dir>/silero` or absolute. Empty = the copy that
    #: ships with faster-whisper. Only builds whose SHA-256 Nox knows are loaded.
    model: str = ""
    #: Speech starts at this probability and ends below `threshold_off` (hysteresis).
    threshold: float = Field(default=0.5, gt=0.0, lt=1.0)
    threshold_off: float = Field(default=0.35, gt=0.0, lt=1.0)
    #: Time allowed for one 32 ms block (measured: about 0.1 ms). A detector that misses it for
    #: 25 blocks in a row is replaced by the energy detector.
    budget_ms: float = Field(default=40.0, gt=0.0, le=500.0)
    #: Silence that ends an utterance. The neural detector does not flicker inside a sentence, so
    #: 400 ms is enough (the loudness detector needed 600 ms and still cut sentences at a pause).
    end_silence_ms: int = Field(default=400, ge=100, le=3000)

    @model_validator(mode="after")
    def _off_below_on(self) -> VadConfig:
        return require_ordered(self, "threshold_off", "threshold")


class EchoConfig(StrictSection):
    """What to do about Nox hearing its own voice from loudspeakers (`nox.voice.echo`)."""

    #: `auto`: nothing for headphones, the threshold rule for loudspeakers and unknown outputs.
    #: `half_duplex`: the voice alone never cuts Nox off (stop phrase, kill phrase and
    #: push-to-talk still do).
    mode: Literal["auto", "off", "threshold", "half_duplex"] = "auto"
    #: While Nox speaks, speech must be this loud (dBFS) ...
    start_db: float = Field(default=-30.0, ge=-90.0, le=0.0)
    #: ... for this long in total to cut the answer off.
    min_ms: int = Field(default=240, ge=0, le=300)
    #: A segment opening this soon after Nox stops is still compared with Nox's words.
    tail_ms: int = Field(default=400, ge=0, le=3000)


PriorityLevel = Literal["below_normal", "normal", "above_normal"]


class VoicePerformanceConfig(StrictSection):
    """How hard the voice worker presses on the machine (Windows priority classes)."""

    #: The worker's scheduling priority. `normal` by default: speech recognition is bursty CPU work
    #: that must not outrank a game or an encoder; only the audio callbacks are time-critical, and
    #: they run on the audio driver's own threads.
    priority: PriorityLevel = "normal"
    #: The priority while a game is in the foreground (`system.mode_changed` with `game_running`).
    game_priority: PriorityLevel = "below_normal"
    #: CPU threads for speech recognition. 0 = physical cores, at most 8. Fixed when the model is
    #: loaded, so a change applies at the next start of the voice service; on a machine that also
    #: runs a game, 2 to 4 keeps frame times steadier at the price of a slower transcript.
    cpu_threads: int = Field(default=0, ge=0, le=32)


class PatienceConfig(StrictSection):
    """How long Nox waits at a pause before it takes the sentence as finished
    (`nox.voice.patience`). Only pause lengths are learned, never anything that was said."""

    #: Learn the speaker's pauses. Switching it off forgets what was learned.
    learn: bool = True
    #: Added to the learned (or configured) waiting time; "warte länger" raises it.
    adjust_ms: int = Field(default=0, ge=-400, le=1200)
    #: The file the learned pause lengths live in. Filled in by the core for the voice worker;
    #: empty = learned pauses are kept only until the worker stops.
    store: str = ""


class FeedbackConfig(StrictSection):
    """Signs that are not sentences (`nox.core.feedback`)."""

    #: Short soft tones for heard, done, a question back and an error.
    sounds: bool = True
    #: What happens when an answer to something spoken takes a while.
    waiting_sign: Literal["off", "motion", "sound", "both"] = "motion"
    waiting_after_s: float = Field(default=1.5, ge=0.8, le=10.0)
    #: A preset that simply worked is answered with a tone and a nod instead of a sentence.
    silent_receipt: bool = False


class VoiceConfig(StrictSection):
    stt: SttConfig = Field(default_factory=SttConfig)
    tts: TtsConfig = Field(default_factory=TtsConfig)
    channels: VoiceChannelsConfig = Field(default_factory=VoiceChannelsConfig)
    vad: VadConfig = Field(default_factory=VadConfig)
    echo: EchoConfig = Field(default_factory=EchoConfig)
    performance: VoicePerformanceConfig = Field(default_factory=VoicePerformanceConfig)
    patience: PatienceConfig = Field(default_factory=PatienceConfig)
    feedback: FeedbackConfig = Field(default_factory=FeedbackConfig)
    barge_in: bool = True
    #: Talking over Nox: how much loud speech (milliseconds, at most 300) cuts the answer off, and
    #: how loud "loud" is (dBFS). A cough or a quiet noise should not end a turn; a loud echo of
    #: Nox's own voice through loudspeakers can still pass.
    barge_in_min_ms: int = Field(default=180, ge=0, le=300)
    barge_in_min_db: float = Field(default=-38.0, ge=-90.0, le=0.0)
    #: Root for the voice model files (`<models_dir>/piper`, `/kokoro`, `/openwakeword`). Empty
    #: resolves to `<paths.data_dir>/models`. The voice worker only ever receives this section of
    #: the configuration, so a moved `paths.data_dir` has to be repeated here.
    models_dir: str = ""


# ---- language models ----------------------------------------------------------------------------


#: The AI backends Nox ships. A chain naming anything else could never be served, so it is not a
#: value the configuration accepts - and the dashboard offers exactly these.
ProviderId = Literal["claude_code", "ollama", "rules"]


#: The local model first, then Claude when it cannot answer, then the rules that always answer.
#: Hard turns ask `default_reasoner` first (`nox.ai.escalation`).
DEFAULT_FALLBACK_CHAIN: list[ProviderId] = ["ollama", "claude_code", "rules"]


class AiRouterConfig(StrictSection):
    default_reasoner: ProviderId = "claude_code"
    fallback_chain: list[ProviderId] = Field(default_factory=lambda: list(DEFAULT_FALLBACK_CHAIN))
    background_budget_share: float = Field(default=0.30, ge=0.0, le=1.0)
    reserve_for_stream: bool = True
    #: Per-role provider chains, e.g. `chat: [claude_code, ollama, rules]` to answer chat from
    #: Claude first. A role without an entry uses `fallback_chain`.
    roles: dict[str, list[str]] = Field(default_factory=dict)
    health_ttl_s: float = Field(default=60.0, gt=0.0)
    #: Seconds until a chat answer has to start before the next model is asked (`nox.ai.router`).
    first_chunk_timeout_s: float = Field(default=20.0, gt=0.0)


class ClaudeCodeProviderConfig(StrictSection):
    enabled: bool = True
    command: str = "claude"
    #: API key, Console/Bedrock/Vertex login or extra usage: off, so nothing costs extra.
    allow_paid_usage: bool = False
    timeout_s: float = Field(default=120.0, gt=0.0)
    model: str = ""  # empty = the CLI default; an alias (sonnet, haiku) or a full id
    safe_mode: bool = True  # no user hooks, plugins or tool servers in Nox's requests
    max_budget_usd: float = Field(default=0.0, ge=0.0)
    #: A real 1-token request with every health check: costs quota, so off (see `nox.ai.config`).
    health_roundtrip: bool = False
    # The conversation session (`nox.ai.providers.claude_persistent`); see `nox.ai.config`.
    persistent: bool = True
    prewarm: bool = True
    effort: str = Field(default="low", pattern=r"^(|low|medium|high|xhigh|max)$")
    reason_model: str = "opus"
    session_turns: int = Field(default=40, ge=1)
    session_max_turns: int = Field(default=25, ge=1)
    web_search: bool = True


class OllamaProviderConfig(StrictSection):
    enabled: bool = True
    base_url: str = "http://127.0.0.1:11434"
    # The same name as `nox.ai.config.DEFAULT_OLLAMA_MODEL` and `config/defaults.yaml`: the core
    # configuration does not import the AI package, and a test holds the three to each other.
    model: str = "qwen3:4b-instruct"
    gpu_allowed_modes: list[str] = Field(
        default_factory=lambda: ["companion", "coding", "research", "work", "idle"]
    )
    timeout_s: float = Field(default=60.0, gt=0.0)

    @field_validator("gpu_allowed_modes")
    @classmethod
    def _never_in_game(cls, value: list[str]) -> list[str]:
        if "rocket_league" in value:
            raise ValueError("ollama GPU use is never allowed in rocket_league mode")
        return value


class AiProvidersConfig(StrictSection):
    claude_code: ClaudeCodeProviderConfig = Field(default_factory=ClaudeCodeProviderConfig)
    ollama: OllamaProviderConfig = Field(default_factory=OllamaProviderConfig)


class AiConfig(StrictSection):
    router: AiRouterConfig = Field(default_factory=AiRouterConfig)
    providers: AiProvidersConfig = Field(default_factory=AiProvidersConfig)


# ---- pet and attention --------------------------------------------------------------------------


#: Every creature the pet window can draw. `funzel` is a 3D figure (a model file under
#: `ui/pet/public/models/<id>/`, drawn with WebGL). The next five are drawn in code
#: (`ui/pet/src/variants`) and need no art; the `sprite:` ones are photographed creatures with a
#: deformation rig and key-pose art under `ui/pet/public/variants/<id>/`. A test holds this list
#: and those folders to each other, so neither can gain an entry the other does not know about.
PetVariant = Literal[
    "funzel",
    "neutral",
    "imp",
    "fox",
    "owl",
    "cat",
    "sprite:meereswolf",
    "sprite:eulenfuchs",
    "sprite:katzendrache",
    "sprite:mottenkatze",
    "sprite:kaninchenkatze",
    "sprite:koalaflughund",
    "sprite:chamster",
]
PET_VARIANTS: tuple[str, ...] = get_args(PetVariant)


class PetConfig(StrictSection):
    renderer: Literal["web"] = "web"
    #: Where the pet window opens when it has no saved position or the saved one is no longer on
    #: a screen: `left`, `right`, `primary`, or a number counted from the left (`1` is the
    #: leftmost monitor). A monitor that is not there today falls back to the primary one.
    default_monitor: str = "left"
    always_on_top: bool = True
    click_through_when_idle: bool = False
    #: Frame rate of the pet page while nothing is running that needs the machine (the sleep
    #: tiers still go lower). Applied by the shell, so it needs the shell, not just the core.
    fps_target: int = Field(default=60, ge=1, le=240)
    #: Frame rate while a game runs or something owns the screen; never above `fps_target`.
    fps_in_game: int = Field(default=20, ge=1, le=240)
    #: Hide the pet while a program owns the whole screen (a full-screen game, film or
    #: presentation) instead of floating over it; it comes back when that ends. Switching it off
    #: keeps the pet visible and only slows it to `fps_in_game`.
    hide_in_fullscreen: bool = True
    greeting_enabled: bool = True
    #: Show each sentence Nox says as a short caption under the desktop pet. Off unless asked for:
    #: it is the one setting that puts spoken words on a page. Never on the stream overlay, never
    #: in private mode, never in stream mode or while a stream is live, never while any game runs
    #: or a program owns the screen (the fail-closed `GameGuard`, asked for every sentence), and
    #: only for speech routed to both outputs (`nox.pet.subtitles`).
    subtitles: bool = False
    #: Caption speech for the headphones alone as well (the usual routing). A switch of its own:
    #: the pet window is visible in a screen share or a recording. Without `subtitles` it does
    #: nothing; the other conditions above hold unchanged.
    subtitles_private: bool = False
    #: Block unsolicited speech - the greeting and proactive hints, never a reply to the user -
    #: while privacy mode is private or offline: the pet stays silent and just shows it is ready.
    quiet_in_private_modes: bool = True
    #: Which creature the pet window draws. The shell passes it through to the pet page as
    #: `?variant=`; it is never a secret. See `PetVariant` for the choices.
    variant: PetVariant = "funzel"

    @field_validator("variant", mode="before")
    @classmethod
    def _known_variant(cls, value: object) -> object:
        # A configuration written before this list was closed - or edited by hand with a typo -
        # must not stop Nox from starting over how the pet looks. The pet page already draws the
        # neutral shape for an id it does not know; this makes the configuration say so too,
        # and says it in the log rather than nowhere.
        if isinstance(value, str) and value not in PET_VARIANTS:
            log.warning("config.pet.unknown_variant", value=value, using="neutral")
            return "neutral"
        return value


class QuietHoursConfig(StrictSection):
    start: str = Field(default="23:00", pattern=r"^\d{2}:\d{2}$")
    end: str = Field(default="08:00", pattern=r"^\d{2}:\d{2}$")


class AttentionConfig(StrictSection):
    proactivity_level: int = Field(default=3, ge=0, le=5)
    per_mode: dict[str, int] = Field(default_factory=dict)
    interruptions_per_hour: int = Field(default=3, ge=0)
    quiet_hours: QuietHoursConfig = Field(default_factory=QuietHoursConfig)

    @field_validator("per_mode")
    @classmethod
    def _levels_in_range(cls, value: dict[str, int]) -> dict[str, int]:
        for mode, level in value.items():
            if not 0 <= level <= 5:
                raise ValueError(f"per_mode.{mode} must be within 0..5, got {level}")
        return value


# ---- memory, proactivity, sensors ---------------------------------------------------------------


class MemoryConfig(StrictSection):
    """Vault watcher and indexer, the embedding model, and retrieval tuning.

    The vault location itself stays `paths.vault_dir`; it is not repeated here.
    """

    embed_model: str = "nomic-embed-text"
    vault_watch_debounce_s: float = Field(default=2.0, gt=0.0)
    #: Context budget per turn. Retrieved context changes every turn, so it is never in
    #: the model server's prompt prefix cache: on `llama3.2:3b` every token of it costs
    #: about 2.2 ms before the first token of the answer.
    retrieval_max_tokens: int = Field(default=600, ge=256)
    #: Vector score below which a hit is dropped instead of padding the prompt; see
    #: `nox.memory.retrieval.DEFAULT_MIN_SCORE`.
    retrieval_min_score: float = Field(default=0.75, ge=0.0, le=1.0)
    retrieval_k: int = Field(default=8, ge=1, le=50)
    full_scan_on_boot: bool = True
    #: Facts about the user are captured from finished conversation turns (`nox.memory.capture`).
    capture_enabled: bool = True
    #: Quiet time after the last turn before the captured exchanges are examined.
    capture_settle_s: float = Field(default=45.0, ge=5.0, le=600.0)
    #: Examine sooner once this many turns are pending, so a long conversation is not held back.
    capture_batch_turns: int = Field(default=4, ge=1, le=20)
    #: Longest "what you know about the user" block in the system prompt.
    profile_max_chars: int = Field(default=1500, ge=200, le=8000)
    retention_note_version_days: int = Field(default=30, ge=1)


class ProactiveConfig(StrictSection):
    """The notification and attention layer.

    Quiet hours, `proactivity_level`, `per_mode` and `interruptions_per_hour` live under
    `attention` and are reused from there rather than duplicated.
    """

    enabled: bool = True
    #: Dismissed or expired notifications older than this are purged from the database.
    notifications_retention_days: int = Field(default=30, ge=1, le=3650)
    #: Ring-buffer depth behind `proactive.status.read` (entries, not a time window).
    notification_store_limit: int = Field(default=200, ge=10, le=2000)
    #: Announce who is speaking before unsolicited speech, except for urgent and time-critical
    #: messages, where the announcement would cost more than it explains.
    announce_before_speaking: bool = True
    #: Bounds on the learned multiplier for hint frequency. Never applied to urgent messages.
    feedback_min_weight: float = Field(default=0.2, ge=0.0, le=1.0)
    feedback_max_weight: float = Field(default=1.0, ge=0.0, le=1.0)
    feedback_step: float = Field(default=0.05, gt=0.0, le=0.5)
    #: Bias hint timing toward hours of the day whose hints were historically well received.
    timing_learner_enabled: bool = True

    @model_validator(mode="after")
    def _weights_ordered(self) -> ProactiveConfig:
        return require_ordered(self, "feedback_min_weight", "feedback_max_weight")


class SensorForegroundConfig(StrictSection):
    poll_interval_s: float = Field(default=1.0, gt=0.0)


class SensorIdleConfig(StrictSection):
    poll_interval_s: float = Field(default=5.0, gt=0.0)
    #: Two-stage away detection: idle first, away once the user has been gone for a while.
    idle_after_s: float = Field(default=600.0, gt=0.0)
    away_after_s: float = Field(default=1200.0, gt=0.0)

    @model_validator(mode="after")
    def _stages_ordered(self) -> SensorIdleConfig:
        return require_ordered(self, "idle_after_s", "away_after_s")


class SensorResourcesConfig(StrictSection):
    poll_interval_s: float = Field(default=5.0, gt=0.0)
    #: Adaptive sampling: slower while the machine is idle, faster once a threshold is approached.
    idle_poll_interval_s: float = Field(default=15.0, gt=0.0)
    cpu_high_watermark_pct: float = Field(default=80.0, ge=0.0, le=100.0)
    gpu_enabled: bool = True


class SensorGameConfig(StrictSection):
    """The generic process-lifecycle hook.

    A game plugin subscribes to `sensor.process_started` and `sensor.process_ended` instead of
    watching the process list itself.
    """

    poll_interval_s: float = Field(default=5.0, gt=0.0)
    process_names: list[str] = Field(default_factory=lambda: list(DEFAULT_GAME_PROCESSES))


class SensorsConfig(StrictSection):
    """Local awareness sensors: the foreground window and its privacy zone, idle and away,
    resource load, and the generic game-process hook. Samples live in an in-memory ring buffer,
    not in the database.
    """

    enabled: bool = True
    foreground: SensorForegroundConfig = Field(default_factory=SensorForegroundConfig)
    idle: SensorIdleConfig = Field(default_factory=SensorIdleConfig)
    resources: SensorResourcesConfig = Field(default_factory=SensorResourcesConfig)
    game: SensorGameConfig = Field(default_factory=SensorGameConfig)
    #: Ring-buffer depth per sensor for `sensors.status.read` (samples, not a time window).
    history_len: int = Field(default=120, ge=1)
