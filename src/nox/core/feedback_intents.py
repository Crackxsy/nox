"""Spoken settings for waiting and signs: "lass mich ausreden", "Töne aus".

Like the mode switches (`nox.core.mode_intents`) these are commands, so they are recognised in
front of the model and written the same way the settings page writes (`config.set`). A pattern
must match the whole sentence, and a question is never a command.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from nox.core.config import NoxConfig
from nox.core.logging import get_logger

log = get_logger(__name__)

__all__ = ["PATIENCE_STEP_MS", "SettingsGate", "match_setting_intent"]

PATIENCE_STEP_MS = 250
_ADJUST_MIN_MS, _ADJUST_MAX_MS = -400, 1200

_ON = r"(an|ein|on)"
_OFF = r"(aus|ab|off)"
_PLEASE = re.compile(r"\b(bitte|mal|please|nox)\b")
_NOISE = re.compile(r"[!.…,;:\"'`´’-]+")

#: (intent, pattern for the whole normalised sentence)
_PATTERNS: tuple[tuple[str, str], ...] = (
    ("longer", r"lass mich( erst| doch)? ausreden"),
    ("longer", r"(warte|wart) (etwas |ein bisschen |noch )?länger( bis ich fertig bin)?"),
    ("longer", r"du unterbrichst mich( ständig| immer)?"),
    ("longer", r"let me finish( talking| speaking)?|wait( a bit)? longer|give me more time"),
    ("shorter", r"(warte|wart) (etwas |ein bisschen )?(kürzer|weniger lang|nicht so lange)"),
    ("shorter", r"du wartest zu lange?|antworte schneller|du kannst schneller antworten"),
    ("shorter", r"answer (faster|sooner)|wait( a bit)? less|you wait too long"),
    ("learn_on", r"lerne? meine (sprech)?pausen|learn my pauses"),
    ("learn_off", r"(lerne? meine (sprech)?pausen nicht( mehr)?)|stop learning my pauses"),
    ("sounds_on", rf"(töne|klänge) (wieder )?{_ON}|sounds (back )?on"),
    ("sounds_off", rf"(töne|klänge) {_OFF}|sounds off"),
    ("receipt_on", rf"stille quittung {_ON}|quiet confirmations? on"),
    ("receipt_off", rf"stille quittung {_OFF}|quiet confirmations? off"),
    ("waiting_off", rf"(zwischen|warte)zeichen {_OFF}|waiting signs? off"),
    ("waiting_motion", rf"(zwischen|warte)zeichen {_ON}|waiting signs? on"),
    ("waiting_sound", r"(zwischen|warte)zeichen als ton|waiting sign as (a )?sound"),
)
_COMPILED = tuple((intent, re.compile(pattern)) for intent, pattern in _PATTERNS)

_FIXED: Mapping[str, tuple[str, Any]] = {
    "learn_on": ("voice.patience.learn", True),
    "learn_off": ("voice.patience.learn", False),
    "sounds_on": ("voice.feedback.sounds", True),
    "sounds_off": ("voice.feedback.sounds", False),
    "receipt_on": ("voice.feedback.silent_receipt", True),
    "receipt_off": ("voice.feedback.silent_receipt", False),
    "waiting_off": ("voice.feedback.waiting_sign", "off"),
    "waiting_motion": ("voice.feedback.waiting_sign", "motion"),
    "waiting_sound": ("voice.feedback.waiting_sign", "sound"),
}

_REPLIES: Mapping[str, tuple[str, str]] = {
    "longer": ("Okay, ich warte jetzt länger.", "Okay, I'll wait longer now."),
    "shorter": ("Okay, ich antworte jetzt früher.", "Okay, I'll answer sooner now."),
    "longest": ("Länger als jetzt warte ich nicht.", "I won't wait any longer than this."),
    "shortest": ("Kürzer geht es nicht.", "I can't wait any less than this."),
    "learn_on": ("Ich lerne deine Sprechpausen, nur als Zahlen.", "I'll learn your pauses."),
    "learn_off": (
        "Ich lerne deine Pausen nicht mehr und habe das Gelernte vergessen.",
        "I've stopped learning your pauses and forgot what I learned.",
    ),
    "sounds_on": ("Töne sind an.", "Sounds are on."),
    "sounds_off": ("Töne sind aus.", "Sounds are off."),
    "receipt_on": (
        "Stille Quittung ist an: klappt etwas, nicke ich nur.",
        "Quiet confirmations are on: when something works, I just nod.",
    ),
    "receipt_off": ("Stille Quittung ist aus.", "Quiet confirmations are off."),
    "waiting_off": ("Zwischenzeichen sind aus.", "Waiting signs are off."),
    "waiting_motion": ("Beim Warten bewege ich mich kurz.", "I'll move while you wait."),
    "waiting_sound": ("Beim Warten hörst du einen leisen Ton.", "You'll hear a soft sound."),
}
_NOT_SAVED = ("Das konnte ich nicht speichern.", "I couldn't save that.")

#: `values -> the `config.set` response`.
Apply = Callable[[dict[str, Any]], Awaitable[Mapping[str, Any]]]


def match_setting_intent(text: str) -> str | None:
    if "?" in text:
        return None
    folded = _NOISE.sub(" ", text.lower())
    folded = " ".join(_PLEASE.sub(" ", folded).split())
    return next((intent for intent, pattern in _COMPILED if pattern.fullmatch(folded)), None)


class SettingsGate:
    """The orchestrator's settings gate. Same contract as `PresetGate`."""

    def __init__(self, *, config: NoxConfig, apply: Apply) -> None:
        self._config = config
        self._apply = apply

    def claims(self, text: str) -> bool:
        return match_setting_intent(text) is not None

    async def handle(self, text: str, language: str) -> str | None:
        intent = match_setting_intent(text)
        if intent is None:
            return None
        pick = 0 if language.lower().startswith("de") else 1
        if intent in ("longer", "shorter"):
            now = self._config.voice.patience.adjust_ms
            step = PATIENCE_STEP_MS if intent == "longer" else -PATIENCE_STEP_MS
            value = min(_ADJUST_MAX_MS, max(_ADJUST_MIN_MS, now + step))
            if value == now:
                return _REPLIES["longest" if intent == "longer" else "shortest"][pick]
            path: str = "voice.patience.adjust_ms"
        else:
            path, value = _FIXED[intent]
        result = await self._apply({path: value})
        if result.get("errors"):
            log.warning("settings_intent.not_saved", path=path)
            return _NOT_SAVED[pick]
        log.info("settings_intent.applied", path=path)
        return _REPLIES[intent][pick]
