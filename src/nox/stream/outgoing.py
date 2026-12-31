"""Where the stream guard stands: between Nox's own words and whoever may be watching.

`OutgoingGuard` puts `nox.stream.guard` in front of the three ways text leaves the core:

- **speech** - the core's speaker (`nox.core.boot.workers.WorkerSpeaker`) and a voice satellite's
  answer, while a stream is live. A private place is replaced; what cannot be pointed at is not
  said. Headphone speech counts too: OBS may capture that device, and Nox cannot tell.
- **chat** - a model's `twitch.chat.send`, on air or not: chat is public either way. The Twitch
  plugin screens every line a second time (`nox_plugin_twitch.plugin`).
- **screen** - text a model's `obs.request` would put into a source, a caption or an event, while
  a stream is live.

Captions under the desktop pet are off on air altogether (`nox.pet.subtitles`), and the stream
overlay gets no words at all (`nox.ipc.pet_view`).

Whether a stream is live: in doubt, yes. The person is told by a silent note that names the kind
of thing held back, never the thing itself.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any

from nox.core.logging import get_logger
from nox.stream.guard import StreamGuard, full_names, names_in_facts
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
    "unreadable": ("etwas, das nicht geprüft werden konnte", "something that could not be read"),
}
#: Settings of an OBS request that name a file, a place or a window: opened, never shown.
_NOT_SHOWN = frozenset({"file", "local_file", "text_file", "url", "input", "window", "playlist"})
#: Where an OBS request carries text that viewers (or their tools) read.
_SHOWN_BLOCKS = ("inputSettings", "filterSettings", "transitionSettings", "eventData")
_MAX_STRINGS = 100
_MAX_DEPTH = 8


def notice_text(kinds: Iterable[str], language: str) -> str:
    german = language.startswith("de")
    found = [_KIND_NAMES.get(kind, _KIND_NAMES["unreadable"])[0 if german else 1] for kind in kinds]
    what = ", ".join(dict.fromkeys(found))
    if german:
        return f"Stream-Schutz: Ich habe etwas zurückgehalten ({what})."
    return f"Stream guard: I held something back ({what})."


class _TooMuchError(ValueError):
    pass


def _strings(value: Any, depth: int = 0) -> Iterator[str]:
    if depth > _MAX_DEPTH:
        raise _TooMuchError
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for key, item in value.items():
            if str(key) not in _NOT_SHOWN:
                yield from _strings(item, depth + 1)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _strings(item, depth + 1)


def _shown_text(arguments: Mapping[str, Any]) -> str:
    """Every text of an `obs.request` call that would be seen, one per line."""
    data = arguments.get("request_data")
    if not isinstance(data, Mapping):
        return ""
    found: list[str] = []
    for key in ("captionText", *_SHOWN_BLOCKS):
        for text in _strings(data.get(key)):
            found.append(text)
            if len(found) > _MAX_STRINGS:
                raise _TooMuchError
    return "\n".join(found)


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
        # Each way out has its own memory of what went out last.
        self._speech = StreamGuard(names, clock=clock)
        self._chat = StreamGuard(names, clock=clock)
        self._screen = StreamGuard(names, clock=clock)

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
        mark = _MARK.get((language or self._language())[:2], _MARK["en"])
        result = self._speech.check(text, mark=mark)
        if result.kinds:
            self._held("speech", result.kinds)
        return result.text

    def speech(self, request: TtsRequest) -> TtsRequest | None:
        text = self.spoken(request.text, request.language)
        if text is None:
            return None
        if text == request.text:
            return request
        # A ready-made clip would still say the old words.
        return request.model_copy(update={"text": text, "prepared_clip": None})

    def tool_refusal(self, name: str, arguments: Mapping[str, Any]) -> str | None:
        """Why this call of a model may not run, or None."""
        if name.endswith("twitch.chat.send"):
            guard, surface = self._chat, "chat"
            text = str(arguments.get("text", ""))
        elif name.endswith("obs.request") and self.live():
            guard, surface = self._screen, "screen"
            try:
                text = _shown_text(arguments)
            except _TooMuchError:
                return self._refuse("screen", ("unreadable",))
        else:
            return None
        kinds = guard.check(text).kinds if text else ()
        return self._refuse(surface, kinds) if kinds else None

    def _refuse(self, surface: str, kinds: tuple[str, ...]) -> str:
        self._held(surface, kinds)
        return (
            f"stream_guard: held back, the text holds private data ({', '.join(kinds)}). "
            "Others can see it. Do not try to say it another way."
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
