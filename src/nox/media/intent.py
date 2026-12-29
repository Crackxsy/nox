"""Spoken and typed playback commands, German and English, in front of the model.

"Pause" is a command, not a topic. Like the mode switches (`nox.core.mode_intents`) a pattern has
to match the whole sentence: a sentence that negates, asks whether, names a room or says anything
else goes to the model, which has the same tools. Words that are also ordinary talk ("Pause",
"lauter", "was läuft") are marked `bare`: when there is nothing to play or to name, the model
answers instead. A bare "lauter", "leiser" or "stumm" acts only while something is playing, and a
bare "stumm" pauses it rather than muting the system, which would swallow Nox's answer. "stopp"
alone is never a playback command - it belongs to stopping Nox.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from nox.core.logging import get_logger
from nox.security.taint import CONVERSATION
from nox.tools.executor import ERR_PERMISSION_DENIED, ToolResult

log = get_logger(__name__)

__all__ = ["MusicCommand", "MusicGate", "match_music_intent"]


@dataclass(frozen=True, slots=True)
class MusicCommand:
    """`action` is an action of `media.control`, or "now" for `media.now_playing`."""

    action: str
    level: int | None = None
    #: A single word or small talk: left to the model when there is no player.
    bare: bool = field(default=False, compare=False)


_APOSTROPHE = re.compile(r"['`´’]")
_PUNCTUATION = re.compile(r"[!?.…,;:\"„“”-]+")
_FILLER = re.compile(r"\b(nox|bitte|mal|doch|please|hey)\b")

_ART = r"(?:(?:das|den|die|der|dieses|diesen) )?"
_SOUND = r"(?:musik|wiedergabe|lied|song|video|podcast)"
_TRACK = r"(?:lied|song|titel|track|stück)"
_BIT = r"(?:(?:etwas|ein bisschen|ein wenig|noch) )?"
_EN = r"(?: (?:the |my )?(?:music|song|playback|video|podcast))"
_PERCENT = r"(\d{1,3})(?: ?(?:%|prozent|percent))?"

#: (action, pattern for the whole normalised sentence)
_PATTERNS: Final[tuple[tuple[str, str], ...]] = (
    ("play", rf"(?:spiel|spiele) {_ART}(?:musik|wiedergabe)(?: ab| weiter)?"),
    ("play", r"(?:die )?(?:musik|wiedergabe) (?:an|weiter|abspielen|starten|fortsetzen)"),
    ("play", r"(?:starte|mach) (?:die )?(?:musik|wiedergabe)(?: wieder)?(?: an| weiter)?"),
    ("play", rf"(?:mach )?{_ART}{_SOUND} wieder an"),
    ("play", rf"(?:play|resume|unpause){_EN}|(?:start|continue){_EN}"),
    ("pause", rf"(?:pause|pausiere|pausier|stoppe|stopp|stop|halte|halt) {_ART}{_SOUND}(?: an)?"),
    ("pause", rf"{_ART}{_SOUND} (?:pause|pausieren|anhalten|stoppen|stopp|aus)"),
    ("pause", rf"mach {_ART}{_SOUND} aus"),
    ("pause", rf"(?:pause|stop){_EN}"),
    ("next", rf"(?:(?:spiel|spiele) )?{_ART}nächste[snr]? {_TRACK}"),
    ("next", rf"{_ART}{_TRACK} (?:überspringen|skippen)"),
    ("next", rf"(?:überspring|überspringe|skip|skippe) {_ART}{_TRACK}"),
    ("next", r"(?:next|skip)(?: (?:this |the )?(?:song|track))|skip this(?: one)?"),
    (
        "previous",
        rf"(?:(?:spiel|spiele) )?{_ART}(?:vorige|vorherige|letzte)[snr]? {_TRACK}"
        r"(?: nochmal| noch einmal)?",
    ),
    ("previous", rf"(?:ein |einen )?{_TRACK} zurück"),
    ("previous", rf"zurück zum (?:vorigen|vorherigen|letzten) {_TRACK}"),
    ("previous", r"(?:play )?(?:the )?previous (?:song|track)|go back (?:a|one) (?:song|track)"),
    ("louder", rf"(?:(?:mach|dreh) )?(?:die )?(?:musik|lautstärke) {_BIT}(?:lauter|hoch|rauf)"),
    ("louder", rf"(?:mach|dreh) {_BIT}lauter|(?:etwas|ein bisschen|noch) lauter"),
    ("louder", r"volume up|turn (?:it|the music|the volume) up|turn up the (?:music|volume)"),
    ("quieter", rf"(?:(?:mach|dreh) )?(?:die )?(?:musik|lautstärke) {_BIT}(?:leiser|runter)"),
    ("quieter", rf"(?:mach|dreh) {_BIT}leiser|(?:etwas|ein bisschen|noch) leiser"),
    (
        "quieter",
        r"volume down|turn (?:it|the music|the volume) down|turn down the (?:music|volume)",
    ),
    (
        "volume",
        rf"(?:(?:setz|setze|stell|stelle|mach|dreh) )?(?:die )?(?:lautstärke|musik) auf {_PERCENT}",
    ),
    ("volume", rf"(?:die )?lautstärke {_PERCENT}"),
    ("volume", rf"(?:set )?(?:the )?volume (?:to )?{_PERCENT}"),
    (
        "mute",
        r"(?:(?:schalt|schalte|stell) )?(?:den ton|ton|die musik|musik|den pc) stumm(?: schalten)?",
    ),
    ("mute", r"mute (?:the )?(?:music|sound|volume|pc)"),
    ("unmute", r"(?:den )?ton wieder an|stummschaltung aufheben"),
    ("unmute", r"unmute(?: (?:the )?(?:music|sound|volume|pc))?"),
    ("now", r"was läuft (?:(?:denn|da|hier) )?(?:gerade|jetzt)(?: für (?:ein lied|musik))?"),
    ("now", rf"(?:welches|welcher) {_TRACK} (?:ist das|läuft)(?: da| hier)?(?: gerade| jetzt)?"),
    ("now", rf"wie heißt (?:das|dieses|der|dieser) {_TRACK}(?: da| hier)?(?: gerade)?"),
    ("now", r"wer singt (?:das|da|hier)(?: da| hier)?(?: gerade)?"),
    ("now", r"(?:whats|what is) playing(?: right)?(?: now)?"),
    ("now", r"what song is (?:this|that|playing)(?: right)?(?: now)?|(?:whats|what is) this song"),
    ("now", r"who (?:is singing|sings) (?:this|that)"),
)
#: The single words and the small talk among the commands.
_BARE: Final[tuple[tuple[str, str], ...]] = (
    ("play", r"abspielen|weiterspielen|spiel weiter|play|resume|unpause"),
    ("pause", r"pause|pausieren|pausiere"),
    ("next", r"skip"),
    ("louder", r"lauter|louder"),
    ("quieter", r"leiser|quieter"),
    ("mute", r"stumm|mute"),
    ("now", r"was läuft(?: denn| da| hier)?"),
)
_COMPILED = tuple((action, re.compile(pattern), False) for action, pattern in _PATTERNS) + tuple(
    (action, re.compile(pattern), True) for action, pattern in _BARE
)


def _normalise(text: str) -> str:
    folded = _APOSTROPHE.sub("", text.lower())
    folded = _PUNCTUATION.sub(" ", folded)
    return " ".join(_FILLER.sub(" ", folded).split())


def match_music_intent(text: str) -> MusicCommand | None:
    """The playback command `text` is as a whole, or None."""
    normalised = _normalise(text)
    for action, pattern, bare in _COMPILED:
        found = pattern.fullmatch(normalised)
        if found is None:
            continue
        if action != "now" and "?" in text:
            return None  # a question changes nothing
        level: int | None = None
        if action == "volume":
            level = int(next(group for group in found.groups() if group is not None))
            if level > 100:
                return None
        return MusicCommand(action, level, bare)
    return None


_Texts = tuple[str, str]  # German, English

#: Bare words about loudness are as often meant for something else: they need music to act on.
_LOUDNESS: Final = ("louder", "quieter", "mute")

_DONE: Final[Mapping[str, _Texts]] = {
    "play": ("Läuft.", "Playing."),
    "pause": ("Pausiert.", "Paused."),
    "next": ("Nächster Titel.", "Next track."),
    "previous": ("Einen Titel zurück.", "Previous track."),
    "volume": ("Okay.", "Okay."),
    "louder": ("Lauter.", "Louder."),
    "quieter": ("Leiser.", "Quieter."),
    "mute": ("Ton ist aus.", "Muted."),
    "unmute": ("Ton ist wieder an.", "Unmuted."),
}
_VOLUME: _Texts = ("Lautstärke {} Prozent.", "Volume {} percent.")
_ERRORS: Final[Mapping[str, _Texts]] = {
    "no_player": (
        "Ich finde keinen Player, den ich steuern kann.",
        "I can't find a player to control.",
    ),
    "nothing_playing": (
        "Gerade läuft nichts, was ich pausieren könnte.",
        "Nothing is playing that I could pause.",
    ),
    "player_refused": (
        "Der Player nimmt das gerade nicht an.",
        "The player didn't accept that.",
    ),
}
_FAILED: _Texts = ("Das hat nicht geklappt.", "That didn't work.")
_DENIED: _Texts = ("Das darf ich gerade nicht.", "I'm not allowed to do that.")
_NOTHING: _Texts = ("Gerade läuft nichts.", "Nothing is playing right now.")
_HIDDEN: _Texts = ("Titel nenne ich gerade nicht.", "I don't name titles right now.")
_UNTITLED: _Texts = (
    "Es läuft etwas, aber der Player nennt keinen Titel.",
    "Something is playing, but the player names no title.",
)
_PLAYING: _Texts = ("Gerade läuft „{}“", "Now playing: “{}”")
_PAUSED: _Texts = ("Pausiert ist „{}“", "Paused: “{}”")
_BY: _Texts = (" von {}", " by {}")


#: Runs one tool as the companion, in the conversation that is current while it is awaited.
Execute = Callable[[str, dict[str, Any]], Awaitable[ToolResult]]


class MusicGate:
    """The orchestrator's music gate: run the command through the tools and say what happened.

    `routed` says whether `media.control` takes a `device` (node routes are installed); `mark`
    records foreign text a reply carries, because the reply is replayed to later model turns.
    """

    def __init__(
        self,
        *,
        execute: Execute,
        routed: Callable[[], bool],
        mark: Callable[[str, str], None],
    ) -> None:
        self._execute = execute
        self._routed = routed
        self._mark = mark

    def claims(self, text: str) -> bool:
        """Whether `text` is a playback command; runs nothing."""
        return match_music_intent(text) is not None

    async def handle(self, text: str, language: str, conversation: str) -> str | None:
        command = match_music_intent(text)
        if command is None:
            return None
        pick = 0 if language.lower().startswith("de") else 1
        token = CONVERSATION.set(conversation)
        try:
            if command.action == "now":
                return await self._now(command, pick, conversation)
            return await self._control(command, pick, conversation)
        finally:
            CONVERSATION.reset(token)

    async def _control(self, command: MusicCommand, pick: int, conversation: str) -> str | None:
        routed = self._routed()
        # From a paired browser the router picks the PC the user is at; words at this computer
        # (and a paired phone's chat) mean this computer.
        from_device = conversation.startswith("chat:device:")
        action = command.action
        if command.bare and action in _LOUDNESS:
            # What plays on another device is not known here: the model can look and ask.
            if (routed and from_device) or not await self._playing():
                return None
            if action == "mute":
                action = "pause"  # the system mute would take Nox's answer with it
        arguments: dict[str, Any] = {"action": action}
        if command.level is not None:
            arguments["level"] = command.level
        if routed and not from_device:
            arguments["device"] = "core"
        result = await self._execute("media.control", arguments)
        data = result.data or {}
        if data.get("error") == "needs_device" and data.get("candidates") == ["core"]:
            result = await self._execute("media.control", {**arguments, "device": "core"})
            data = result.data or {}
        if not result.ok and result.data is None:
            return _failure(result, pick)
        if "ok" not in data:
            return None  # the routing has a question (which device?): the model can ask it
        if data["ok"] is not True:
            error = str(data.get("error"))
            if command.bare and error in ("no_player", "nothing_playing"):
                return None
            return _ERRORS.get(error, _FAILED)[pick]
        log.info("music_intent.done", action=action)
        volume = data.get("volume")
        if type(volume) is int and 0 <= volume <= 100:
            return _VOLUME[pick].format(volume)
        return _DONE[action][pick]

    async def _playing(self) -> bool:
        """Whether something is playing on this computer; unknown counts as not."""
        result = await self._execute("media.now_playing", {})
        data = result.data or {}
        return result.ok and data.get("ok") is True and data.get("status") == "playing"

    async def _now(self, command: MusicCommand, pick: int, conversation: str) -> str | None:
        result = await self._execute("media.now_playing", {})
        if not result.ok and result.data is None:
            return _failure(result, pick)
        data = result.data or {}
        if data.get("ok") is not True:
            return None if command.bare else _FAILED[pick]
        status = data.get("status")
        if command.bare and status != "playing":
            return None
        if status in (None, "none", "stopped"):
            return _NOTHING[pick]
        if data.get("hidden"):
            return _HIDDEN[pick]
        title, artist = str(data.get("title") or ""), str(data.get("artist") or "")
        if not title:
            return _UNTITLED[pick]
        self._mark(conversation, f"{title} {artist}".strip())
        said = (_PAUSED if status == "paused" else _PLAYING)[pick].format(title)
        return said + (_BY[pick].format(artist) if artist else "") + "."


def _failure(result: ToolResult, pick: int) -> str:
    return (_DENIED if result.error == ERR_PERMISSION_DENIED else _FAILED)[pick]
