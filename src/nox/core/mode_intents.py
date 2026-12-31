"""Spoken mode switches: "lass uns streamen" starts the stream, "Stream beenden" ends it,
"Arbeitsmodus" closes the cloud and the memory.

Saying "lass uns streamen" used to reach the language model, which talked about streaming and
switched nothing - a user report from a real install. A mode switch is a command, not a topic, so
it is recognised here, in front of the model, the same way presets are.

The rule this module must not break is the fast path's: **it may not swallow a real question or a
statement about streaming.** So a sentence is only a command when it is short, carries no question
mark, does not start with a question word, is not negated, and pairs an invitation ("lass uns",
"ich will", "starte") with the stream itself. "Wann wollen wir streamen?", "Ich will heute nicht
streamen" and "Gestern haben wir gestreamt" all go to the model.

The answer is honest about what happened: it names each stream plugin that is running, and the
reason for each one that is not, rather than announcing a stream that cannot reach Twitch.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field

from nox.core.logging import get_logger
from nox.core.modes import ModeSwitchError, refusal_sentence
from nox.core.state import Mode

log = get_logger(__name__)

__all__ = ["ModeGate", "PluginStatus", "match_mode_intent"]

#: Longest sentence still treated as a command. "Lass uns jetzt Minecraft auf Twitch streamen" is 7.
MAX_WORDS = 10

_QUESTION_WORDS = frozenset(
    {
        "wann", "warum", "wieso", "weshalb", "wie", "was", "wo", "wer", "welche", "welcher",
        "sollen", "sollten", "können", "kannst", "willst", "magst",
        "when", "why", "how", "what", "should", "can", "do", "does",
    }
)  # fmt: skip
_NEGATION = re.compile(r"\b(nicht|kein|keinen|keine|nie|niemals|not|never|dont)\b")

_WORK = r"(arbeits ?modus|work ?mode)"
_START_WORK = [
    # The bare name, or an instruction: "Der Arbeitsmodus gefällt mir" is talk.
    re.compile(rf"^(bitte )?{_WORK}( an| ein| on| bitte)*$"),
    re.compile(
        rf"\b(starte|start|aktiviere|wechsle|wechsel|geh|gehe|schalte|mach|enable|switch)"
        rf"\b.*\b{_WORK}\b"
    ),
    re.compile(rf"\b{_WORK} (starten|aktivieren|einschalten)\b"),
]
#: Leaving work reopens the cloud, so the whole sentence has to be that order (`fullmatch`):
#: only filler words between the verb and the mode, a verb or "aus" behind it ends the sentence.
#: A conjunction, another object, "an" or anything unclear keeps work on.
_FILL = r"(?: (?:den|die|das|dem|der|the|bitte|jetzt|wieder|mal|please|now))*"
_LEAD = r"(?:(?:hey|ok|okay|nox|bitte|jetzt|please|now) )*(?:(?:den|die|das|the) )?"
_TAIL = r"(?: (?:bitte|jetzt|mal|please|now))*"
_OFF_AFTER = (
    r"(?:aus|ab|off|weg|ende|vorbei|schluss|beenden|beende|verlassen|ausschalten|abschalten"
    r"|ausmachen|deaktivieren|stoppen|stopp|stop)"
)
_END_WORK = [
    re.compile(_LEAD + order + _TAIL)
    for order in (
        rf"{_WORK}{_FILL} {_OFF_AFTER}",
        rf"(?:beende|verlasse|verlass|deaktiviere|deaktivier|stoppe|stopp|end|stop|leave|exit"
        rf"|quit|disable|deactivate){_FILL} {_WORK}",
        rf"(?:schalte|schalt|mache|mach){_FILL} {_WORK}{_FILL} "
        rf"(?:aus|ab|weg|ausschalten|abschalten)",
        rf"(?:switch|turn|shut){_FILL} {_WORK}{_FILL} (?:off|down)",
        rf"(?:switch|turn|shut) off{_FILL} {_WORK}",
        rf"(?:(?:geh|gehe)(?: raus)? aus|raus aus|get out of|out of){_FILL} {_WORK}",
    )
]
_START = [
    re.compile(r"\b(lass|lasst)( uns)?\b.*\b(streamen|stream|live)\b"),
    re.compile(
        r"\b(ich will|ich möchte|wir wollen|wir gehen|ich gehe|wir sind)\b.*\b(streamen|live)\b"
    ),
    re.compile(r"\b(starte|start|beginne|mach)\b.*\bstream\b"),
    re.compile(r"\b(stream|streaming) ?(modus|mode)\b"),
    re.compile(r"\b(lets|let us) (stream|go live)\b"),
]
_END = [
    re.compile(r"\bstream\b.*\b(beenden|beende|aus|stoppen|stopp|ende|vorbei|schluss)\b"),
    re.compile(r"\b(beende|stoppe|stopp|end|stop)\b.*\bstream\b"),
]
#: "Back to normal" leaves whichever of these modes is on; work only as a whole order.
_NORMAL_MODE = r"(?:begleiter|normal|normaler|normalen|companion) ?(?:modus|mode)"
_NORMAL = re.compile(rf"\b{_NORMAL_MODE}\b")
_NORMAL_ORDER = re.compile(
    rf"{_LEAD}(?:(?:schalte|schalt|mach|wechsle|wechsel|geh|gehe|go|switch){_FILL} )?"
    rf"(?:(?:zurück|back) )?(?:(?:in|auf|zu|zum|to|into) )?(?:(?:den|the) )?"
    rf"{_NORMAL_MODE}(?: (?:an|ein|on|zurück|bitte|jetzt|please|now))*"
)

#: While the cloud or the memory is closed, starting or ending a stream reopens it, so the loose
#: patterns above are not enough: the whole sentence has to be one of these orders (`fullmatch`).
_STREAM = r"stream(?:ing)?"
_STREAM_MODE = rf"{_STREAM} ?(?:modus|mode)"
_STREAM_ORDERS = [
    re.compile(_LEAD + order + _TAIL)
    for order in (
        rf"(?:lass|lasst)(?: uns)?{_FILL} (?:streamen|live gehen|{_STREAM} starten)",
        rf"(?:ich will|ich möchte|wir wollen){_FILL} (?:streamen|live gehen)",
        rf"(?:wir gehen|ich gehe){_FILL} live",
        rf"(?:starte|start|beginne){_FILL} {_STREAM}(?: an)?",
        rf"(?:mach|mache|schalte|schalt){_FILL} {_STREAM}(?: ?(?:modus|mode))? (?:an|ein)",
        rf"{_STREAM}(?: ?(?:modus|mode))? (?:an|ein|starten|einschalten|aktivieren)",
        rf"{_STREAM_MODE}(?: on)?",
        rf"(?:starte|start|aktiviere|wechsle|wechsel|geh|gehe|schalte|mach|enable|switch)"
        rf"(?: (?:in|auf|zu|zum|to|into))?{_FILL} {_STREAM_MODE}(?: (?:an|ein|on))?",
        r"(?:(?:lets|let us) )?(?:go live|start streaming)",
        r"(?:lets|let us) stream",
    )
]
_END_STREAM_ORDERS = [
    re.compile(_LEAD + order + _TAIL)
    for order in (
        rf"{_STREAM}(?: ?(?:modus|mode))?{_FILL} (?:beenden|beende|aus|stoppen|stopp|ende|vorbei"
        rf"|schluss|off)",
        rf"(?:beende|stoppe|stopp|end|stop){_FILL} {_STREAM}(?: ?(?:modus|mode))?",
    )
]

_APOSTROPHE = re.compile(r"['`´’]")
_PUNCTUATION = re.compile(r"[!.…,;:\"-]+")
_WHITESPACE = re.compile(r"\s+")
_ADDRESS = re.compile(r"^nox\s+|\s+nox$")


def _normalise(text: str) -> str:
    folded = _APOSTROPHE.sub("", text.strip().lower())
    folded = _WHITESPACE.sub(" ", _PUNCTUATION.sub(" ", folded)).strip()
    return _ADDRESS.sub("", folded).strip()


def _command(text: str) -> str:
    """`text` ready for the patterns, or "" when it cannot be a command."""
    if "?" in text:
        return ""
    normalised = _normalise(text)
    words = normalised.split()
    if not words or len(words) > MAX_WORDS or words[0] in _QUESTION_WORDS:
        return ""
    return "" if _NEGATION.search(normalised) else normalised


def _leaves(command: str) -> frozenset[Mode]:
    """The modes an end phrase ends; empty when `command` is none."""
    if _NORMAL_ORDER.fullmatch(command):
        return frozenset({Mode.STREAM, Mode.WORK})
    if _NORMAL.search(command):
        return frozenset({Mode.STREAM})
    if any(pattern.fullmatch(command) for pattern in _END_WORK):
        return frozenset({Mode.WORK})
    if any(pattern.search(command) for pattern in _END):
        return frozenset({Mode.STREAM})
    return frozenset()


def _whole_order(command: str, target: Mode) -> bool:
    """Whether `command` is nothing but the order that leads to `target` (stream or companion)."""
    if target is Mode.STREAM:
        orders = _STREAM_ORDERS
    else:
        orders = [_NORMAL_ORDER, *_END_WORK, *_END_STREAM_ORDERS]
    return any(pattern.fullmatch(command) for pattern in orders)


def match_mode_intent(text: str) -> Mode | None:
    """The mode `text` asks for out loud, otherwise None; `Mode.COMPANION` for an end phrase."""
    command = _command(text)
    if not command:
        return None
    if _leaves(command):
        return Mode.COMPANION
    if any(pattern.search(command) for pattern in _START_WORK):
        return Mode.WORK
    if any(pattern.search(command) for pattern in _START):
        return Mode.STREAM
    return None


@dataclass(frozen=True, slots=True)
class PluginStatus:
    """One plugin's state after a switch: running, or not running with the reason (empty while
    it is still starting)."""

    plugin_id: str
    running: bool
    reason: str = ""


#: Spoken names; an id this table does not know is said as it is.
_PLUGIN_NAMES = {"twitch": "Twitch", "obs": "OBS", "clips": "Clips"}

SwitchMode = Callable[[Mode], Awaitable[str]]
StreamPlugins = Callable[[], Sequence[PluginStatus]]


def _name(plugin_id: str) -> str:
    return _PLUGIN_NAMES.get(plugin_id, plugin_id)


@dataclass(slots=True)
class ModeGate:
    """The orchestrator's mode gate: a spoken switch runs, and the reply says how it went.

    `switch` changes the mode and its profile (`nox.core.modes.switch_mode`). `sealed` says
    whether the profile in force keeps the cloud or the memory closed. `stream_plugins`
    reports the plugins the stream profile runs; their workers need a moment after the switch, so
    the gate waits up to `settle_s` for each to be running or to have failed before it answers.
    """

    switch: SwitchMode
    current_mode: Callable[[], str]
    stream_plugins: StreamPlugins
    sealed: Callable[[], bool]
    settle_s: float = 8.0
    poll_s: float = 0.25
    sleep: Callable[[float], Awaitable[None]] = field(default=asyncio.sleep)

    def _target(self, text: str) -> Mode | None:
        """The mode `text` asks this gate for. While work is on or a sealing profile is in force,
        a stream or an end of one needs the whole sentence: anything else is talk."""
        target = match_mode_intent(text)
        if target not in (Mode.STREAM, Mode.COMPANION):
            return target
        if self.current_mode() != Mode.WORK.value and not self.sealed():
            return target
        return target if _whole_order(_command(text), target) else None

    def _leaving(self, text: str) -> bool:
        """Whether an end phrase names the mode that is on: otherwise it is talk, not a command,
        and "stop the stream" never reopens the cloud from work mode."""
        return self.current_mode() in {mode.value for mode in _leaves(_command(text))}

    def claims(self, text: str) -> bool:
        target = self._target(text)
        if target is Mode.COMPANION:
            return self._leaving(text)
        return target is not None

    async def handle(self, text: str, language: str) -> str | None:
        target = self._target(text)
        if target is None:
            return None
        german = not language.lower().startswith("en")
        if target is Mode.COMPANION:
            if not self._leaving(text):
                return None
            left = self.current_mode()
            try:
                await self.switch(Mode.COMPANION)
            except ModeSwitchError as exc:
                return refusal_sentence(exc, language)
            if left == Mode.WORK.value:
                log.info("mode_intent.work_ended")
                return "Arbeitsmodus aus." if german else "Work mode off."
            log.info("mode_intent.stream_ended")
            if german:
                return "Stream-Modus aus. Ich bin wieder ganz bei dir."
            return "Stream mode off. I'm all yours again."
        if target is Mode.WORK:
            return await self._enter_work(language, german=german)
        if self.current_mode() == Mode.STREAM.value:
            return self._report(already=True, german=german)
        try:
            profile = await self.switch(Mode.STREAM)
        except ModeSwitchError as exc:
            return refusal_sentence(exc, language)
        log.info("mode_intent.stream_started", profile=profile)
        await self._wait_for_plugins()
        return self._report(already=False, german=german)

    async def _enter_work(self, language: str, *, german: bool) -> str:
        # "On" only with its profile: the mode alone closes nothing.
        if self.current_mode() == Mode.WORK.value and self.sealed():
            return "Der Arbeitsmodus ist schon an." if german else "Work mode is already on."
        try:
            profile = await self.switch(Mode.WORK)
        except ModeSwitchError as exc:
            return refusal_sentence(exc, language)
        log.info("mode_intent.work_started", profile=profile)
        if german:
            return "Arbeitsmodus ist an: nur das lokale Modell, und ich merke mir nichts."
        return "Work mode is on: the local model only, and I remember nothing."

    async def _wait_for_plugins(self) -> None:
        waited = 0.0
        while waited < self.settle_s:
            if all(s.running or s.reason for s in self.stream_plugins()):
                return
            await self.sleep(self.poll_s)
            waited += self.poll_s

    def _report(self, *, already: bool, german: bool) -> str:
        statuses = list(self.stream_plugins())
        running = [_name(s.plugin_id) for s in statuses if s.running]
        broken = [s for s in statuses if not s.running]
        if german:
            parts = ["Wir sind schon im Stream-Modus." if already else "Stream-Modus ist an."]
            if not statuses:
                parts.append(
                    "Aber kein Stream-Plugin ist eingeschaltet, schau in die Einstellungen."
                )
            if running:
                verb = "läuft" if len(running) == 1 else "laufen"
                parts.append(f"{' und '.join(running)} {verb}.")
            parts.extend(
                f"{_name(s.plugin_id)} läuft nicht: {s.reason or 'startet noch'}." for s in broken
            )
            return " ".join(parts)
        parts = ["We're already in stream mode." if already else "Stream mode is on."]
        if not statuses:
            parts.append("But no stream plugin is enabled, check the settings.")
        if running:
            verb = "is" if len(running) == 1 else "are"
            parts.append(f"{' and '.join(running)} {verb} running.")
        parts.extend(
            f"{_name(s.plugin_id)} is not running: {s.reason or 'still starting'}." for s in broken
        )
        return " ".join(parts)
