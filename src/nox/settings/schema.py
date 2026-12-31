"""What the dashboard may edit, and what each of those settings *is* - derived, not hand-kept.

Two hand-written things live here, because neither can be read off a pydantic model:

* :data:`EDITABLE_PATHS` - the allow-list. `config.set` writes nothing that is not in it, so a
  compromised or buggy dashboard cannot rewrite `security.hard_prohibitions`, a filesystem root or
  a supervisor command line through the Settings page.
* :data:`LIVE_APPLY_PATHS` - the paths the running core can genuinely adopt without a restart.
  Everything else is honestly reported as `restart_required`; claiming a live apply that does not
  happen would be exactly the "no fake capabilities" failure the project forbids.

Everything else - the value type, the enum options, the numeric bounds - is read out of
`nox.core.config.NoxConfig` at call time, so a field that gains an option or a tighter bound never
needs a second edit here.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import UnionType
from typing import Any, Literal, Union, get_args, get_origin

from annotated_types import Ge, Gt, Le, Lt
from pydantic import BaseModel
from pydantic.fields import FieldInfo

from nox.core.config import NoxConfig
from nox.paths import PLUGINS_DIR, nox_home
from nox.plugins.manifest import discover_manifest_paths
from nox.security.privacy import BUILTIN_ZONES
from nox.settings.devices import device_choices
from nox.voice.models import engine_models_dir

#: Dotted path -> UI group. The order is the order the dashboard renders.
EDITABLE_PATHS: dict[str, str] = {
    "identity.name": "identity",
    "identity.user_display_name": "identity",
    "identity.ui_language": "identity",
    "identity.speech_language": "identity",
    "voice.stt.model": "voice",
    "voice.stt.listening_mode": "voice",
    "voice.stt.wake_word_engine": "voice",
    "voice.tts.engine": "voice",
    "voice.stt.language": "voice",
    "voice.stt.wake_word": "voice",
    "voice.stt.vocabulary": "voice",
    "voice.stt.push_to_talk_hotkey": "voice",
    "voice.tts.voice": "voice",
    "voice.tts.rate": "voice",
    "voice.tts.volume": "voice",
    # Supertonic only: how many flow-matching steps a sentence gets (speed against naturalness).
    "voice.tts.steps": "voice",
    "voice.channels.routing": "voice",
    # Where Nox speaks: the private device (headphones; empty = the system default) and the
    # stream device (a virtual cable OBS records Nox from; empty = none). `routing: both` plays
    # to both - the stream track plus monitoring on the headphones. Picked from a list.
    "voice.channels.private_device": "voice",
    "voice.channels.stream_device": "voice",
    # How long Nox waits at a pause (`nox.voice.patience`) and its signs (`nox.core.feedback`).
    # All of them can also be changed by saying so (`nox.core.feedback_intents`).
    "voice.patience.learn": "voice",
    "voice.patience.adjust_ms": "voice",
    "voice.feedback.sounds": "voice",
    "voice.feedback.waiting_sign": "voice",
    "voice.feedback.waiting_after_s": "voice",
    "voice.feedback.silent_receipt": "voice",
    "privacy.capture.microphone": "privacy",
    "privacy.capture.camera": "privacy",
    "privacy.capture.screen": "privacy",
    # Apps, window words and the shipped areas Nox never looks at. Adding is free; taking one
    # away is a security change (`nox.settings.editor`).
    "privacy.zones": "privacy",
    "security.profile": "privacy",
    # Days a conversation's text is kept: 0 keeps none, `null` ("forever") keeps it all. Read at
    # start. A privacy setting, so the PIN gate applies.
    "privacy.retention.raw_transcripts_days": "privacy",
    "ai.router.default_reasoner": "ai",
    "ai.router.fallback_chain": "ai",
    "pet.variant": "pet",
    "pet.greeting_enabled": "pet",
    "pet.subtitles": "pet",
    "pet.subtitles_private": "pet",
    "stream.twitch.channel": "integrations",
    # #26: the Twitch bot's own knobs, moved out of `plugins/twitch/manifest.yaml`. The plugin
    # reads them from the configuration, so editing them here is what changes its behaviour -
    # at its next start, like every other plugin-side setting (never a live apply).
    "stream.twitch.bot_names": "integrations",
    "stream.twitch.relevance_cooldown_s": "integrations",
    "stream.twitch.rate_limit_max_messages": "integrations",
    "stream.twitch.rate_limit_window_s": "integrations",
    "stream.twitch.rate_limit_min_gap_s": "integrations",
    "stream.twitch.min_backoff_s": "integrations",
    "stream.twitch.max_backoff_s": "integrations",
    # What `!streamplan` answers and which other bots Nox ignores (read at plugin start).
    "stream.twitch.schedule_text": "integrations",
    "stream.twitch.ignored_chatters": "integrations",
    "stream.twitch.chat_mood": "integrations",
    # Saying on stream that Nox's voice is AI-generated (`nox.stream.disclosure`). Read at start,
    # like the Twitch knobs: the chat line is posted per session, the overlay label set at boot.
    "stream.ai_voice_disclosure.enabled": "integrations",
    "stream.ai_voice_disclosure.chat_text": "integrations",
    "stream.ai_voice_disclosure.overlay_label": "integrations",
    # The Home Assistant connection. The `home` plugin worker reads these at start, so none of
    # them can be applied live - the same reason the Twitch knobs above are not on
    # `LIVE_APPLY_PATHS` either. The access token is not a setting: it lives in the credential
    # manager and is managed through `secrets.set`.
    "home.host": "home",
    "home.port": "home",
    "home.tls": "home",
    "home.cleartext_host": "home",
    "home.areas_allowed": "home",
    "remote.enabled": "remote",
    # Network access for paired devices (`nox.lan`). Restart-only: the listener binds at start.
    # Turning it on is a security change, so it needs the PIN when one is set.
    "ipc.lan.enabled": "remote",
    "memory.capture_enabled": "memory",
    "memory.full_scan_on_boot": "memory",
    "plugins.enabled": "plugins",
    # Mouse and key combinations (`nox.desktop.computer_use`). A security setting: the PIN gate
    # applies (`nox.security.gate.SECURITY_SETTING_PREFIXES`).
    "desktop.computer_use.enabled": "privacy",
    # Presets are lists of models, not scalars, so they carry the "structured" kind: the
    # generic settings form skips them and the Presets page edits them with a form that
    # understands steps. The write path is the same one every other setting uses, which is
    # what gives them the same validation against `NoxConfig` and the same audit entry.
    "presets.enabled": "presets",
    "presets.actions": "presets",
    "presets.items": "presets",
}

#: Paths the running core adopts immediately (see `nox.settings.editor` for what each one does).
#: Everything not listed here is written to `user.yaml` and reported as `restart_required`.
LIVE_APPLY_PATHS: frozenset[str] = frozenset(
    {
        "identity.name",
        "identity.user_display_name",
        "identity.ui_language",
        "privacy.capture.microphone",
        "privacy.capture.camera",
        "privacy.capture.screen",
        "privacy.zones",
        "pet.variant",
        # Read before every sentence; switching it off takes the caption down at once.
        "pet.subtitles",
        "pet.subtitles_private",
        # The voice worker switches devices for the next utterance (`voice.devices.set`), and the
        # orchestrator reads the routing per utterance.
        "voice.channels.private_device",
        "voice.channels.stream_device",
        "voice.channels.routing",
        "voice.patience.learn",
        "voice.patience.adjust_ms",
        "voice.feedback.sounds",
        "voice.feedback.waiting_sign",
        "voice.feedback.waiting_after_s",
        "voice.feedback.silent_receipt",
        "desktop.computer_use.enabled",
        # Asked for every finished turn (`nox.memory.capture`).
        "memory.capture_enabled",
        "presets.enabled",
        "presets.actions",
        "presets.items",
    }
)

#: The value kinds the dashboard knows how to render. Anything a model expresses that does not map
#: onto one of these is simply not offered for editing (it never reaches `EDITABLE_PATHS`).
ValueKind = Literal[
    "string", "int", "float", "bool", "enum", "list[str]", "multi", "hotkey", "structured"
]


class UnknownSettingError(KeyError):
    """The dotted path is not an editable setting (unknown, or not on the allow-list)."""


class ConfigFieldSpec(BaseModel):
    """One editable setting, as the dashboard needs it to render a control."""

    path: str
    type: ValueKind
    options: list[str] | None = None
    #: For `multi`: the order of the chosen values matters (a fallback chain), so the dashboard
    #: lets the user move them up and down rather than only tick them.
    ordered: bool = False
    #: The setting accepts `null` as a value of its own (retention: "forever"). The dashboard
    #: offers it as a separate choice next to the input.
    nullable: bool = False
    min: float | None = None
    max: float | None = None
    restart_required: bool
    group: str


def _resolve_field(path: str) -> FieldInfo:
    """Walk `NoxConfig`'s nested models along a dotted path and return the leaf's `FieldInfo`."""
    model: type[BaseModel] = NoxConfig
    parts = path.split(".")
    for index, part in enumerate(parts):
        field = model.model_fields.get(part)
        if field is None:
            raise UnknownSettingError(path)
        if index == len(parts) - 1:
            return field
        annotation = field.annotation
        if not (isinstance(annotation, type) and issubclass(annotation, BaseModel)):
            raise UnknownSettingError(path)
        model = annotation
    raise UnknownSettingError(path)


def _unwrap_optional(annotation: Any) -> Any:
    """`X | None` -> `X`; anything else is returned unchanged."""
    if get_origin(annotation) in (Union, UnionType):
        args = [a for a in get_args(annotation) if a is not type(None)]
        if len(args) == 1:
            return args[0]
    return annotation


def _kind_and_options(annotation: Any) -> tuple[ValueKind, list[str] | None]:
    annotation = _unwrap_optional(annotation)
    if get_origin(annotation) is Literal:
        return "enum", [str(a) for a in get_args(annotation)]
    if get_origin(annotation) is list:
        args = get_args(annotation)
        if args and get_origin(args[0]) is Literal:
            return "multi", [str(a) for a in get_args(args[0])]
        if args and args[0] is str:
            return "list[str]", None
        if args:
            return "structured", None
        raise UnknownSettingError("unsupported list element type")
    if annotation is bool:
        return "bool", None
    if annotation is int:
        return "int", None
    if annotation is float:
        return "float", None
    if annotation is str:
        return "string", None
    raise UnknownSettingError(f"unsupported annotation {annotation!r}")


def _bounds(field: FieldInfo) -> tuple[float | None, float | None]:
    """`ge`/`gt` and `le`/`lt` constraints as plain numbers (the UI only needs a slider range)."""
    low: float | None = None
    high: float | None = None
    for meta in field.metadata:
        # `annotated_types` types the bound as a comparable protocol, not a number; every bound
        # this configuration actually uses is an int or a float, and a non-numeric one is simply
        # not reported rather than guessed at.
        if isinstance(meta, Ge | Gt):
            low = _as_float(meta.ge if isinstance(meta, Ge) else meta.gt)
        elif isinstance(meta, Le | Lt):
            high = _as_float(meta.le if isinstance(meta, Le) else meta.lt)
    return low, high


def _as_float(bound: Any) -> float | None:
    return float(bound) if isinstance(bound, int | float) else None


def _installed_plugins(config: NoxConfig | None) -> list[str]:
    """The plugin ids in the plugins folder, which is everything `plugins.enabled` can name."""
    directory = (
        Path(str(config.plugins.dir)) if config is not None and config.plugins.dir else PLUGINS_DIR
    )
    found = {path.parent.name for path in discover_manifest_paths(directory)}
    # Skills Nox built for itself and the user activated live next to the bundled ones.
    found |= {path.parent.name for path in discover_manifest_paths(nox_home() / "plugins")}
    return sorted(found)


def _installed_voices(config: NoxConfig | None) -> list[str] | None:
    """The installed voices of the configured engine, after "" (the engine's default voice).

    Piper has one `.onnx` per voice, Supertonic one style file per voice in `voice_styles/`.
    None for Kokoro: it keeps all its voices in one data file, so there is nothing to list, and
    its voice stays a free-text name.
    """
    engine = config.voice.tts.engine if config is not None else "supertonic"  # the shipped default
    configured = config.voice.models_dir if config is not None else None
    if engine == "piper":
        directory, pattern = engine_models_dir("piper", configured or None), "*.onnx"
    elif engine == "supertonic":
        directory = engine_models_dir("supertonic", configured or None) / "voice_styles"
        pattern = "*.json"
    else:
        return None
    names = sorted(path.stem for path in directory.glob(pattern)) if directory.is_dir() else []
    return ["", *names]


def _output_devices(path: str) -> Callable[[NoxConfig | None], list[str] | None]:
    """The audio output devices plugged in now (`nox.settings.devices`), for a device setting."""

    def choices(config: NoxConfig | None) -> list[str] | None:
        current = str(read_value(config, path)) if config is not None else ""
        return device_choices(current)

    return choices


#: Settings whose valid values are not a fixed `Literal` but what is installed. They are offered as
#: choices like any other, and a value outside them is refused when it is set. A source that
#: returns None has nothing to list, and the setting stays as it is typed.
COMPUTED_CHOICES: dict[str, Callable[[NoxConfig | None], list[str] | None]] = {
    "plugins.enabled": _installed_plugins,
    "voice.tts.voice": _installed_voices,
    "voice.channels.private_device": _output_devices("voice.channels.private_device"),
    "voice.channels.stream_device": _output_devices("voice.channels.stream_device"),
}

#: Lists whose order means something: the first backend is asked first.
ORDERED_PATHS: frozenset[str] = frozenset({"ai.router.fallback_chain"})

#: Key combinations. The dashboard records the keys pressed instead of asking for a spelling.
HOTKEY_PATHS: frozenset[str] = frozenset({"voice.stt.push_to_talk_hotkey"})


class InvalidChoiceError(ValueError):
    """A value outside the choices a setting offers."""


def describe(path: str, config: NoxConfig | None = None) -> ConfigFieldSpec:
    """The schema entry for one editable path. Raises `UnknownSettingError` for anything else.

    `config` is only needed for choices computed from it (`COMPUTED_CHOICES`); without it they
    come from the shipped defaults.
    """
    group = EDITABLE_PATHS.get(path)
    if group is None:
        raise UnknownSettingError(path)
    field = _resolve_field(path)
    kind, options = _kind_and_options(field.annotation)
    computed = COMPUTED_CHOICES[path](config) if path in COMPUTED_CHOICES else None
    if computed is not None:
        options = computed
        kind = "multi" if kind == "list[str]" else "enum"
    if path in HOTKEY_PATHS:
        kind = "hotkey"
    if path == "privacy.zones":
        # The shipped areas, to tick; the user's own entries are typed beside them.
        options = list(BUILTIN_ZONES)
    low, high = _bounds(field)
    return ConfigFieldSpec(
        path=path,
        type=kind,
        options=options,
        ordered=path in ORDERED_PATHS,
        nullable=type(None) in get_args(field.annotation),
        min=low,
        max=high,
        restart_required=path not in LIVE_APPLY_PATHS,
        group=group,
    )


def describe_all(config: NoxConfig | None = None) -> list[ConfigFieldSpec]:
    """Every editable setting, in `EDITABLE_PATHS` order."""
    return [describe(path, config) for path in EDITABLE_PATHS]


def check_choice(spec: ConfigFieldSpec, value: Any) -> None:
    """Refuse a value a computed-choice setting does not offer. Fixed choices are `Literal`s and
    `NoxConfig` refuses those itself."""
    if spec.path not in COMPUTED_CHOICES or spec.options is None:
        return
    values = value if isinstance(value, list) else [value]
    unknown = [str(v) for v in values if str(v) not in spec.options]
    if unknown:
        raise InvalidChoiceError(
            f"not available: {', '.join(unknown)} (choose from {', '.join(spec.options)})"
        )


def read_value(config: NoxConfig, path: str) -> Any:
    """The current value of `path` on a loaded config, JSON-ready (paths become strings)."""
    node: Any = config
    for part in path.split("."):
        node = getattr(node, part)
    if isinstance(node, BaseModel):  # pragma: no cover - not reachable for editable leaves
        return node.model_dump(mode="json")
    return node


def nest(path: str, value: Any) -> dict[str, Any]:
    """`("a.b.c", 1)` -> `{"a": {"b": {"c": 1}}}`, the shape a config layer is written in."""
    parts = path.split(".")
    patch: dict[str, Any] = {}
    node = patch
    for part in parts[:-1]:
        child: dict[str, Any] = {}
        node[part] = child
        node = child
    node[parts[-1]] = value
    return patch
