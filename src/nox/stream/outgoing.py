"""Where the stream guard stands: between Nox's own words and whoever may be watching.

`OutgoingGuard` puts `nox.stream.guard` in front of the three ways text leaves the core:

- **speech** - the core's speaker (`nox.core.boot.workers.WorkerSpeaker`) and a voice satellite's
  answer, while a stream is live. A private place is replaced; what cannot be pointed at is not
  said. Headphone speech counts too: OBS may capture that device, and Nox cannot tell.
- **chat** - a model's `twitch.chat.send`: while a stream is live like everything else, otherwise
  only real secrets are held. The Twitch plugin screens every line a second time
  (`nox_plugin_twitch.plugin`).
- **screen** - text a model's `obs.request` would put into a source, a caption or an event, while
  a stream is live.

Captions under the desktop pet are off on air altogether (`nox.pet.subtitles`), and the stream
overlay gets no words at all (`nox.ipc.pet_view`).

Whether a stream is live: in doubt, yes. The person is told by a silent note that names the kind
of thing held back, never the thing itself.
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote, unquote_plus

from nox.core.logging import get_logger
from nox.stream.guard import StreamGuard, as_read, full_names, names_in_facts, screen
from nox.voice.base import TtsRequest

log = get_logger(__name__)

__all__ = [
    "NOTICE_GAP_S",
    "OutgoingGuard",
    "build_outgoing_guard",
    "core_on_air",
    "notice_text",
    "private_names",
]

#: At most one note to the person in this time.
NOTICE_GAP_S = 30.0
_MARK = {"de": "ausgeblendet", "en": "hidden"}
#: What is held back from chat while no stream is live: real secrets, nothing else.
_SECRETS_ONLY = frozenset({"secret", "too_long"})
#: What a note calls each kind of finding: (German, English).
_KIND_NAMES = {
    "secret": ("ein Passwort oder Schlüssel", "a password or key"),
    "email": ("eine E-Mail-Adresse", "an e-mail address"),
    "iban": ("eine IBAN", "an IBAN"),
    "phone": ("eine Telefonnummer", "a phone number"),
    "number": ("eine lange Zahl", "a long number"),
    "ip": ("eine IP-Adresse", "an IP address"),
    "address": ("eine Anschrift", "a street address"),
    "path": ("ein Benutzername in einem Pfad", "a user name in a path"),
    "name": ("ein voller Name", "a full name"),
    "spelled": ("etwas Buchstabiertes", "something spelled out"),
    "too_long": ("ein zu langer Text", "a text too long to check"),
    "script_url": (
        "eine Adresse, die selbst Inhalt mitbringt",
        "an address that carries content itself",
    ),
    "unreadable": ("etwas, das nicht geprüft werden konnte", "something that could not be read"),
}
#: The blocks of a request that hold OBS's own settings.
_SETTINGS = frozenset({"inputSettings", "filterSettings", "transitionSettings"})
#: Settings that name a file on this computer (opened, never shown), lists of such files, and the
#: request fields that do. Only there, and only an absolute path, is a string not read.
_FILE_SETTINGS = frozenset({"file", "local_file", "text_file"})
_FILE_LISTS = frozenset({"playlist", "files"})
_FILE_FIELDS = frozenset({"imageFilePath", "recordDirectory"})
_ABSOLUTE_PATH = re.compile(r"(?:[A-Za-z]:[\\/]|\\\\|/)[^\r\n\t]{0,1024}")
#: Settings that pick a device by its id. Never shown; skipped when the value looks like one.
_DEVICE_SETTINGS = frozenset(
    {"device_id", "video_device_id", "last_video_device_id", "audio_device_id", "monitor_id"}
)
_DEVICE_ID = re.compile(
    r"default|disabled|\{[0-9a-fA-F.\-]{8,64}\}(?:\.\{[0-9a-fA-F\-]{36}\})?"
    r"|[^\r\n]{0,200}\\\\\?\\[^\r\n]{1,400}"
    r"|(?:alsa_|bluez_|v4l2|pulse|/dev/)[\w.\-:/]{0,200}"
)
#: Settings whose long numbers are points in time.
_TIME_KEY = re.compile(r"(?i:time|date|^ts$|expires|created|updated|since|until|_at$)|[a-z]At$")
#: Seconds from the year 2000 to 2100.
_UNIX_TIME = (946_684_800, 4_102_444_800)
#: Request fields that name a thing in OBS. Read on their own, never as part of what is shown.
_LABEL = re.compile(r"\w*(?:Name|Uuid|Kind|Type|Action)")
_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)
#: Settings a browser or player opens as an address.
_ADDRESS_KEYS = frozenset({"url", "input"})
_SCRIPT_URL = re.compile(r"(?:data|javascript|vbscript):", re.IGNORECASE)
#: An address that brings its own page or program along, anywhere in markup, CSS or text; and CSS
#: that pulls in more CSS.
_EMBEDDED = re.compile(
    r"(?<![A-Za-z])(?:data:[\w.+/\-]{0,100}[;,]|(?:javascript|vbscript):(?=\S))"
    r"|[(='\"][ ]{0,8}(?:data|javascript|vbscript):"
    r"|@import(?![ \t]{0,8}(?:url\([ \t]{0,8})?['\"]?https://fonts\.googleapis\.com/)",
    re.IGNORECASE,
)
#: A hex escape takes one white space with it, a backslash in front of a line break is nothing.
_CSS_ESCAPE = re.compile(
    r"\\(?:([0-9a-fA-F]{1,6})(?:\r\n|[ \t\r\n\f])?|(\r\n|[\r\n\f])|([^\r\n\f0-9a-fA-F]))"
)
_MARKUP = re.compile(r"[<{]|url\(", re.IGNORECASE)
#: What a browser ignores in front of an address, and anywhere inside it.
_LEADING = "".join(map(chr, range(33)))
_IGNORED = {9: None, 10: None, 13: None}
#: A number this long can be a phone or account number.
_LONG_NUMBER = 100_000_000
_MAX_COLOUR = 0xFFFFFFFF
_MAX_STRINGS = 100
_MAX_NAMES = 200
_MAX_SLOTS = 64
_MAX_DEPTH = 8
_MAX_DECODES = 4


def notice_text(kinds: Iterable[str], language: str) -> str:
    german = language.startswith("de")
    found = [_KIND_NAMES.get(kind, _KIND_NAMES["unreadable"])[0 if german else 1] for kind in kinds]
    what = ", ".join(dict.fromkeys(found))
    if german:
        return f"Stream-Schutz: Ich habe etwas zurückgehalten ({what})."
    return f"Stream guard: I held something back ({what})."


class _UnshowableError(ValueError):
    """An OBS request that is refused without screening; `kind` says why."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


def _values(value: Any, keys: tuple[str, ...]) -> Iterator[tuple[tuple[str, ...], Any]]:
    """Every value and every key (as a value of its own, under the empty path) with the names of
    the settings it sits under."""
    if len(keys) > _MAX_DEPTH:
        raise _UnshowableError("unreadable")
    if isinstance(value, Mapping):
        for key, item in value.items():
            yield (), str(key)
            yield from _values(item, (*keys, str(key)))
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _values(item, (*keys, ""))
    else:
        yield keys, value


def _picks_a_device(keys: tuple[str, ...], text: str) -> bool:
    return (
        len(keys) == 3
        and keys[0] == "request_data"
        and keys[1] in _SETTINGS
        and keys[2] in _DEVICE_SETTINGS
        and _DEVICE_ID.fullmatch(text) is not None
    )


def _names_a_file(keys: tuple[str, ...], text: str) -> bool:
    if len(keys) == 2:
        known = keys[0] == "request_data" and keys[1] in _FILE_FIELDS
    else:
        in_settings = len(keys) > 2 and keys[0] == "request_data" and keys[1] in _SETTINGS
        known = in_settings and (
            (len(keys) == 3 and keys[2] in _FILE_SETTINGS)
            or (len(keys) == 5 and keys[2] in _FILE_LISTS and keys[3:] == ("", "value"))
        )
    return known and _ABSOLUTE_PATH.fullmatch(text) is not None


def _check_number(keys: tuple[str, ...], value: float) -> None:
    if not math.isfinite(value):
        raise _UnshowableError("unreadable")
    if abs(value) < _LONG_NUMBER:
        return
    colour = (
        len(keys) == 3
        and keys[1] in _SETTINGS
        and "color" in keys[2].lower()
        and 0 <= value <= _MAX_COLOUR
    )
    name = next((key for key in reversed(keys) if key), "")
    first, last = _UNIX_TIME
    time_of = _TIME_KEY.search(name) and (
        first <= value < last or first * 1000 <= value < last * 1000
    )
    if not (colour or time_of):
        raise _UnshowableError("number")


def _css_plain(text: str) -> str:
    """CSS with its escapes read."""

    def _char(match: re.Match[str]) -> str:
        if match.group(1) is None:
            return match.group(3) or ""
        code = int(match.group(1), 16)
        return chr(code) if code < 0x110000 and not 0xD800 <= code <= 0xDFFF else ""

    return _CSS_ESCAPE.sub(_char, text)


def _readings(keys: tuple[str, ...], text: str) -> Iterator[str]:
    """`text` as it can be seen; an address also decoded."""
    name = next((key for key in reversed(keys) if key), "")
    address = text.translate(_IGNORED).lstrip(_LEADING)
    opened = name in _ADDRESS_KEYS
    if opened and text != text.translate(_IGNORED):
        # The browser loads the address without them: what is read here would not be it.
        raise _UnshowableError("unreadable")
    if opened and _SCRIPT_URL.match(address):
        raise _UnshowableError("script_url")
    decode = unquote_plus if opened or "://" in text else unquote
    for _ in range(_MAX_DECODES + 1):
        cleaned = text.translate(_IGNORED)
        if _EMBEDDED.search(cleaned):
            raise _UnshowableError("script_url")
        yield text
        # A backslash in CSS or markup can spell any letter: read what it spells as well.
        if "\\" in text and (name == "css" or _MARKUP.search(text)):
            # From the text as written: a line break ends an escape, so it is read before any
            # of them is taken out.
            spelled = _css_plain(text).translate(_IGNORED)
            if _EMBEDDED.search(spelled):
                raise _UnshowableError("script_url")
            yield spelled
        plain = decode(text)
        if plain == text:
            return
        text = plain
    raise _UnshowableError("unreadable")


@dataclass
class _Request:
    """What of one `obs.request` others could see, sorted by how it is read."""

    #: Setting names, each also read on its own.
    keys: list[str] = field(default_factory=list)
    #: Names of things in OBS: not shown, read one by one.
    labels: list[str] = field(default_factory=list)
    #: What is shown, by source and setting.
    content: dict[tuple[str, str], list[str]] = field(default_factory=dict)

    def shown(self) -> str:
        return "\n".join(text for texts in self.content.values() for text in texts)


def _read_request(arguments: Mapping[str, Any]) -> _Request:
    request = _Request()
    data = arguments.get("request_data")
    data = data if isinstance(data, Mapping) else {}
    source = "|".join(
        str(data.get(key, ""))
        for key in ("inputName", "inputUuid", "sourceName", "sceneName", "vendorName", "filterName")
    )
    strings = 0
    for top, value in arguments.items():
        if top == "request_type":
            continue
        for keys, item in _values(value, (str(top),)):
            if not keys:
                request.keys.append(item)
            elif isinstance(item, int | float) and not isinstance(item, bool):
                _check_number(keys, item)
            elif isinstance(item, str):
                if _names_a_file(keys, item) or _picks_a_device(keys, item):
                    continue
                label = len(keys) == 2 and keys[0] == "request_data" and _LABEL.fullmatch(keys[1])
                if label and keys[1].endswith("Uuid") and _UUID.fullmatch(item):
                    continue
                readings = list(_readings(keys, item))
                strings += len(readings)
                if label:
                    request.labels.extend(readings)
                else:
                    slot = (source, ".".join(keys))
                    request.content.setdefault(slot, []).extend(readings)
            elif item is not None and not isinstance(item, bool):
                raise _UnshowableError("unreadable")
            if strings > _MAX_STRINGS or len(request.keys) > _MAX_NAMES:
                raise _UnshowableError("unreadable")
    return request


class OutgoingGuard:
    """Every method is synchronous: nothing comes between the check and its answer."""

    def __init__(
        self,
        *,
        names: Callable[[], Iterable[str]],
        on_air: Callable[[], bool],
        notify: Callable[[str], None],
        language: Callable[[], str],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._on_air = on_air
        self._notify = notify
        self._language = language
        self._clock = clock
        self._noticed = -NOTICE_GAP_S
        self._names = names
        # Each way out has its own memory of what went out last.
        self._speech = StreamGuard(names, clock=clock)
        self._chat = StreamGuard(names, clock=clock)
        self._screen = StreamGuard(names, clock=clock)
        #: One memory per source and setting on screen, and one per setting for all sources; the
        #: least recently used first.
        self._slots: dict[str, StreamGuard] = {}

    def live(self) -> bool:
        try:
            return bool(self._on_air())
        except Exception as exc:  # noqa: BLE001 - cannot tell: as if others watched
            log.warning("stream.guard_state_unreadable", error=type(exc).__name__)
            return True

    def spoken(self, text: str, language: str = "") -> str | None:
        """`text` as it may be said now; None: not at all."""
        if not self.live():
            return text
        short = (language or self._language())[:2]
        mark = _MARK.get(short, _MARK["en"])
        # The voice drops markup after this check, so it is read without it here.
        result = self._speech.check(as_read(text, short), mark=mark)
        if result.kinds:
            self._held("speech", result.kinds)
        return result.text

    def speech(self, request: TtsRequest) -> TtsRequest | None:
        text = self.spoken(request.text, request.language)
        if text is None or (request.text.strip() and not text.strip()):
            return None
        if text == request.text:
            return request
        # A ready-made clip would still say the old words.
        return request.model_copy(update={"text": text, "prepared_clip": None})

    def tool_refusal(self, name: str, arguments: Mapping[str, Any]) -> str | None:
        """Why this call of a model may not run, or None."""
        if name.endswith("twitch.chat.send"):
            text = str(arguments.get("text", ""))
            only = None if self.live() else _SECRETS_ONLY
            kinds = self._chat.check_line(text, only=only) if text else ()
            return self._refuse("chat", kinds) if kinds else None
        if not name.endswith("obs.request") or not self.live():
            return None
        try:
            request = _read_request(arguments)
        except _UnshowableError as exc:
            return self._refuse("screen", (exc.kind,))
        kinds = self._on_screen(request)
        return self._refuse("screen", kinds) if kinds else None

    def _on_screen(self, request: _Request) -> tuple[str, ...]:
        """What is private in `request`. Only a request without a find enters the memories."""
        try:
            names = tuple(self._names())
        except Exception as exc:  # noqa: BLE001 - cannot tell: nothing is put on screen
            log.warning("stream.guard_names_unreadable", error=type(exc).__name__)
            return ("unreadable",)
        for text in ("\n".join(request.keys), *request.keys, *request.labels):
            found = screen(text, names=names).kinds
            if found:
                return found
        for (_source, setting), texts in request.content.items():
            # A caption with signs between the letters is still read by those who watch.
            joined = "\n".join(texts)
            if setting.lower().endswith("text") and (plain := as_read(joined)) != joined:
                found = screen(plain, names=names).kinds
                if found:
                    return found
        # A request has one source, so no two settings of it fall on the same memory.
        slots: dict[str, str] = {}
        for (source, setting), texts in request.content.items():
            slots[f"{source}>{setting}"] = slots[f"*{setting}"] = "\n".join(texts)
        memories = [(self._screen, request.shown())]
        for slot, text in slots.items():
            guard = self._slots.get(slot) or StreamGuard(self._names, clock=self._clock)
            memories.append((guard, text))
        for guard, text in memories:
            found = guard.check(text, whole=True, keep=False).kinds
            if found:
                return found
        for guard, text in memories:
            guard.check(text, whole=True)
        for slot, (guard, _text) in zip(slots, memories[1:], strict=True):
            self._slots.pop(slot, None)
            self._slots[slot] = guard
        while len(self._slots) > _MAX_SLOTS:
            del self._slots[next(iter(self._slots))]
        return ()

    def _refuse(self, surface: str, kinds: tuple[str, ...]) -> str:
        self._held(surface, kinds)
        return (
            f"stream_guard: held back ({', '.join(kinds)}). Others could see private data this "
            "way. Do not try to say it another way."
        )

    def _held(self, surface: str, kinds: tuple[str, ...]) -> None:
        log.info("stream.guard_held", surface=surface, kinds=list(kinds))
        now = self._clock()
        if now - self._noticed < NOTICE_GAP_S:
            return
        self._noticed = now
        try:
            self._notify(notice_text(kinds, self._language()))
        except Exception as exc:  # noqa: BLE001 - a missing note must not release the words
            log.warning("stream.guard_notice_failed", error=type(exc).__name__)


# -- the core's own ----------------------------------------------------------------------------

#: How long the names read from memory are reused.
NAMES_CACHE_S = 30.0


def core_on_air(core: Any) -> bool:
    """Whether others may be watching: the orchestrator's answer (OBS, Twitch, stream mode) or an
    open stream session; true while either is not there to ask."""
    if core.orchestrator is None or core.stream_sessions is None:
        return True
    return bool(core.orchestrator.on_air() or core.stream_sessions.is_active())


def private_names(core: Any) -> tuple[str, ...]:
    """The names to hide: those listed in `stream.guard.private_names`, the display name when it
    is a full one, and full names in what Nox has stored about the person."""
    listed = [name.strip() for name in core.config.stream.guard.private_names]
    found = [name for name in listed if len(name) >= 3]
    found += full_names((core.config.identity.user_display_name,))
    memory = core.extensions.get("memory")
    profile = getattr(memory, "profile", None)
    if profile is not None:
        found += names_in_facts(row.text for row in profile.items())
    return tuple(dict.fromkeys(found))


def build_outgoing_guard(core: Any) -> OutgoingGuard:
    """The guard over `core`'s parts, each asked at the time it is needed."""
    cached: list[tuple[float, tuple[str, ...]]] = []

    def names() -> tuple[str, ...]:
        now = time.monotonic()
        if not cached or now - cached[0][0] >= NAMES_CACHE_S:
            cached[:] = [(now, private_names(core))]
        return cached[0][1]

    def notify(text: str) -> None:
        proactive = core.extensions.get("proactive")
        if proactive is None:
            log.warning("stream.guard_notice_unshown", reason="proactive not installed")
            return
        # A note on the screen only: Nox's voice may be on the stream.
        core.spawn_task(
            proactive.service.notify(
                "urgent", "resources", text, context_key="stream.guard", speak=False
            )
        )

    return OutgoingGuard(
        names=names,
        on_air=lambda: core_on_air(core),
        notify=notify,
        language=lambda: str(core.config.identity.ui_language or "de"),
    )
