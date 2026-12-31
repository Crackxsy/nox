"""Privacy modes, capture flags and privacy zones.

A zone is a local sensor result, not a policy: `observe_foreground(window_title, process_name)`
matches the foreground window against title and process patterns, and `path_zone()` matches paths.
The window title that caused a match is never logged and never audited - only the zone id, and
only as a boolean on the bus.

Tightening privacy is always allowed. Relaxing it is not: switching to FULL needs an explicit
confirmation, and when a PIN is configured the IPC layer asks for it first.

What the user chose while Nox ran (mode, capture devices, private mode) is kept in a small file
(`store_path`) and read at the next start. The kept choice can only tighten what the configuration
says, never relax it: the stricter mode wins, and a device is open only if both allow it. A file
that cannot be read or understood counts as the strictest state, and so does the marker beside it
that says a choice could not be written.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import secrets
import stat
import tempfile
import time
import unicodedata
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from nox.core.events import CaptureChanged, E, EventBus, PrivacyModeChanged
from nox.core.globbing import value_matches
from nox.core.logging import set_private_logging
from nox.core.state import PrivacyMode, PrivacyState
from nox.security._events import publish
from nox.security._logging import get_logger
from nox.security.audit_sink import SafeAuditLog
from nox.security.model import SEALING_PROFILES, AuditLog, Profile
from nox.security.permissions import PrivacySnapshot

if TYPE_CHECKING:  # avoids a runtime cycle: the config package reads the security hard list
    from nox.core.config import PrivacyConfig

log = get_logger(__name__)

CaptureKind = Literal["microphone", "camera", "screen"]
CAPTURE_KINDS: tuple[CaptureKind, ...] = ("microphone", "camera", "screen")
Clock = Callable[[], datetime]

#: Where the core keeps the user's privacy choice, inside the data folder.
PRIVACY_STATE_FILE = "privacy.json"
_STRICTNESS = (PrivacyMode.FULL, PrivacyMode.BALANCED, PrivacyMode.PRIVATE, PrivacyMode.OFFLINE)
#: A virus scanner holding the file for a moment must not cost the user's choice.
_WRITE_ATTEMPTS = 3
#: Actors whose changes are not the owner choosing: Nox itself and the remote chat.
_NOT_THE_OWNER = frozenset({"system", "telegram"})


class _Kept(BaseModel):
    """Only what was chosen at runtime; whatever is absent follows the configuration."""

    model_config = ConfigDict(extra="forbid", strict=True)
    mode: PrivacyMode | None = None
    capture: dict[CaptureKind, bool] = Field(default_factory=dict)
    private_session: bool = False
    #: A new installation whose owner has not said yes or no to the microphone. Not their choice:
    #: their own word on the microphone ends it, and so does an answer in `user.yaml`.
    awaiting_microphone: bool = False
    #: This is the strictest state taken for an unreadable file, not yet replaced by the owner.
    unreadable: bool = False


def _strictest() -> _Kept:
    return _Kept(
        mode=PrivacyMode.OFFLINE,
        capture=dict.fromkeys(CAPTURE_KINDS, False),
        private_session=True,
        unreadable=True,
    )


class PrivacyNotSavedError(OSError):
    """The choice is in force now, but it could not be written down for the next start."""


def _marker(path: Path) -> Path:
    """Says that the newest choice is not in the file."""
    return path.with_suffix(".strict")


def _read_kept(path: Path) -> _Kept:
    try:
        if not _marker(path).exists():
            return _Kept.model_validate_json(path.read_bytes())
        log.error("privacy.state_marked_unwritten")
    except FileNotFoundError:
        return _Kept()
    except (OSError, ValidationError) as exc:
        log.error("privacy.state_unreadable", error=type(exc).__name__)
    return _strictest()


def kept_microphone(path: Path) -> tuple[bool | None, bool]:
    """For `nox onboard`: what `path` says about the microphone, and whether the question of a new
    installation is still open. An unreadable file says no."""
    kept = _read_kept(path)
    return kept.capture.get("microphone"), kept.awaiting_microphone


def _writable(path: Path) -> None:
    """Windows refuses to replace or remove a read-only file."""
    with contextlib.suppress(OSError):
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)


def _replace_file(path: Path, data: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".privacy-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        _writable(path)
        os.replace(name, path)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(name)


def _write_kept(path: Path, data: str) -> None:
    """Atomically. When that fails, the older file may be looser than what is in force now, so a
    marker says so (or, without one, the file is emptied): both read as the strictest state."""
    marker = _marker(path)
    for attempt in range(_WRITE_ATTEMPTS):
        try:
            _replace_file(path, data)
            _writable(marker)
            marker.unlink(missing_ok=True)
            return
        except OSError as exc:
            if attempt + 1 < _WRITE_ATTEMPTS:
                time.sleep(0.02)
                continue
            log.error("privacy.state_not_written", error=type(exc).__name__)
            try:
                marker.write_text("a privacy choice could not be written", encoding="ascii")
            except OSError:
                try:
                    _writable(path)
                    path.write_bytes(b"")
                except OSError as damage:
                    log.error("privacy.state_not_marked", error=type(damage).__name__)
            raise PrivacyNotSavedError("the privacy choice could not be saved") from exc


class ZoneSpec(BaseModel):
    """Patterns (case-insensitive globs) that put an app/window/path into a privacy zone."""

    model_config = ConfigDict(frozen=True)
    id: str
    window_titles: list[str] = Field(default_factory=list)
    processes: list[str] = Field(default_factory=list)
    paths: list[str] = Field(default_factory=list)


BUILTIN_ZONES: dict[str, ZoneSpec] = {
    "banking": ZoneSpec(
        id="banking",
        window_titles=[
            "*bank*",
            "*sparkasse*",
            "*volksbank*",
            "*paypal*",
            "*n26*",
            "*ing-diba*",
            "*comdirect*",
            "*trade republic*",
            "*online-banking*",
            "*onlinebanking*",
            "*finanzen*",
            "*depot*",
            "*ing.de*",
            "*dkb*",
            "*klarna*",
            "*santander*",
            "*revolut.com*",
            "*wise.com*",
            "*scalable capital*",
            "*flatex*",
            "*smartbroker*",
            "*justtrade*",
            "*bitpanda*",
            "*coinbase*",
            "*binance*",
            "*starmoney*",
            "*sfirm*",
            "*kreditkarte*",
            "*american express*",
            "*postfinance*",
            "*1822direkt*",
            "*fyrst*",
            "*bunq*",
            "*raiffeisen*",
            "*kontoauszug*",
            "*kontoauszüge*",
            "*kontoumsätze*",
            "*überweisung*",
        ],
        processes=[
            "starmoney*",
            "sfirm*",
            "banking4*",
            "hibiscus*",
            "traderepublic*",
            "revolut*",
        ],
    ),
    "password_manager": ZoneSpec(
        id="password_manager",
        window_titles=[
            "*keepass*",
            "*bitwarden*",
            "*1password*",
            "*lastpass*",
            "*dashlane*",
            "*passwort*",
            "*passwörter*",
            "*password*",
            "*kennwort*",
            "*kennwörter*",
            "*anmeldeinformation*",
            "*schlüsselbund*",
        ],
        processes=["keepass*", "bitwarden*", "1password*", "lastpass*", "dashlane*"],
    ),
    "email": ZoneSpec(
        id="email",
        window_titles=[
            "*outlook*",
            "*thunderbird*",
            "*gmail*",
            "*posteingang*",
            "*postausgang*",
            "*proton mail*",
            "*protonmail*",
            "*gmx*",
            "*web.de*",
            "*e-mail*",
        ],
        processes=["outlook*", "thunderbird*", "olk*", "hxoutlook*"],
    ),
    "private_chats": ZoneSpec(
        id="private_chats",
        window_titles=[
            "*whatsapp*",
            "*signal*",
            "*telegram*",
            "*threema*",
            "*messenger*",
            "*imessage*",
        ],
        processes=["whatsapp*", "signal*", "telegram*", "threema*"],
    ),
    "personal_documents": ZoneSpec(
        id="personal_documents",
        window_titles=[
            "*steuer*",
            "*versicherung*",
            "*lohnabrechnung*",
            "*gehaltsabrechnung*",
            "*entgeltabrechnung*",
            "*gehaltsnachweis*",
            "*lohnzettel*",
            "*krankmeldung*",
            "*krankschreibung*",
            "*arztbrief*",
            "*befund*",
            "*finanzamt*",
            "*mein elster*",
            "*elster online*",
            "*patientenportal*",
            "*praxisportal*",
            "*patientenakte*",
            "*krankenkasse*",
            "*doctolib*",
            # The word on its own: not "Netzwerkdiagnose", not "diagnose.py".
            "*arztdiagnose*",
            "diagnose",
            "diagnose *",
            "diagnose.pdf*",
            "diagnose.doc*",
            "* diagnose",
            "* diagnose *",
            "* diagnose.pdf*",
            "* diagnose.doc*",
            "diagnosen",
            "diagnosen *",
            "diagnosen.*",
            "* diagnosen",
            "* diagnosen *",
            "* diagnosen.*",
            "*psychotherap*",
        ],
        paths=[
            "*/dokumente/privat/*",
            "*/documents/private/*",
            "*/persönlich/*",
            "*/personal/*",
            "*/steuer*",
            "*/versicherung*",
            "*/gesundheit/*",
            "*/health/*",
        ],
    ),
    "discord": ZoneSpec(id="discord", window_titles=["*discord*"], processes=["discord*"]),
}


class PrivacyModeChange(BaseModel):
    model_config = ConfigDict(frozen=True)
    previous: PrivacyMode
    current: PrivacyMode
    applied: bool
    requires_confirmation: bool = False
    by: str = "user"


def _build_zone(item: str | Mapping[str, Any] | ZoneSpec) -> ZoneSpec:
    if isinstance(item, ZoneSpec):
        return item
    if isinstance(item, str):
        spec = BUILTIN_ZONES.get(item.strip().lower())
        if spec is None:
            raise ValueError(f"unknown built-in privacy zone {item!r}; use a mapping with patterns")
        return spec
    data = dict(item)
    zone_id = str(data.get("id", "")).strip().lower()
    base = BUILTIN_ZONES.get(zone_id)
    if base is not None:
        merged = base.model_dump()
        for key in ("window_titles", "processes", "paths"):
            merged[key] = list(merged[key]) + [str(p) for p in data.get(key, [])]
        return ZoneSpec.model_validate(merged)
    return ZoneSpec.model_validate(data)


#: The zone id of every entry the user wrote themselves. One id for all of them: an entry can
#: name something private, and zone ids are audited and put on the bus.
OWN_ZONE = "own"


_WRITTEN_OUT = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


def zone_matches(value: str, patterns: Iterable[str]) -> bool:
    """`value_matches` for the titles, program names and paths of a zone. Composed and decomposed
    letters are the same, and so is an umlaut written out (`Ueberweisung`). Only umlauts are
    written out, never `ue` read as one, so "Aktuelles" stays what it is."""
    value = unicodedata.normalize("NFC", value)
    written_out = value.lower().translate(_WRITTEN_OUT)
    for pattern in patterns:
        pattern = unicodedata.normalize("NFC", pattern)
        # As written first: a `?` of a pattern stands for one umlaut, not for two letters.
        if value_matches(value, pattern) or value_matches(
            written_out, pattern.lower().translate(_WRITTEN_OUT)
        ):
            return True
    return False


def _literal(text: str) -> str:
    """`text` as a glob that means exactly itself."""
    return "".join(f"[{char}]" if char in "*?[" else char for char in text)


def _is_path(text: str) -> bool:
    """A full or relative path, not a word with a slash in it ("TCP/IP")."""
    return "\\" in text or bool(re.match(r"(?:[A-Za-z]:|~|\.{1,2})?/.", text))


def configured_zones(entries: Sequence[str]) -> tuple[ZoneSpec, ...]:
    """The zones of `privacy.zones`. An entry is the id of a shipped zone; anything else is a
    program name or a word of a window title, and protects every window and path that holds it.
    Of a full path, windows and programs are matched by its last part, files by all of it."""
    zones: list[ZoneSpec] = []
    for entry in entries:
        text = entry.strip()
        shipped = BUILTIN_ZONES.get(text.lower())
        if shipped is not None:
            zones.append(shipped)
        elif text:
            path = text.strip('"').replace("\\", "/")
            name = text
            if _is_path(text.strip('"')):
                name = path.rstrip("/").rsplit("/", 1)[-1] or text
            pattern = f"*{_literal(name)}*"
            zones.append(
                ZoneSpec(
                    id=OWN_ZONE,
                    window_titles=[pattern],
                    processes=[pattern],
                    paths=[f"*{_literal(path)}*"],
                )
            )
    return tuple(zones)


class PrivacyService:
    """Owns the live PrivacyState; implements `PrivacyStateProvider` for the permission engine."""

    def __init__(
        self,
        *,
        mode: PrivacyMode = PrivacyMode.BALANCED,
        capture: Mapping[str, bool] | None = None,
        zones: Sequence[str | Mapping[str, Any] | ZoneSpec] = (),
        bus: EventBus | None = None,
        audit: AuditLog | None = None,
        safe_mode: Callable[[], bool] | None = None,
        clock: Clock | None = None,
        store_path: Path | None = None,
    ) -> None:
        self._bus = bus
        self._audit = SafeAuditLog(audit, tool="privacy")
        self._safe_mode: Callable[[], bool] = safe_mode or (lambda: False)
        self._clock: Clock = clock or (lambda: datetime.now(UTC))
        self._mode = mode
        flags = {"microphone": True, "camera": False, "screen": True}
        flags.update({k: bool(v) for k, v in (capture or {}).items() if k in flags})
        self._capture: dict[str, bool] = flags
        self._zones: tuple[ZoneSpec, ...] = tuple(_build_zone(z) for z in zones)
        self._active_zone: str | None = None
        #: The window in front as last observed, so that changed zones apply to it at once.
        #: Held in memory only, never logged or published.
        self._foreground: tuple[str, str] = ("", "")
        self._panic = False
        self._private_session = False
        #: The profile in force, set by the security context; None = no profile to ask.
        self._profile: Callable[[], Profile] | None = None
        #: None: nobody has been told yet, and a restored mode may already have closed the cloud.
        self._cloud_sealed_announced: bool | None = None
        self._store_path = store_path
        self._kept = _Kept()
        self._writes: set[asyncio.Task[None]] = set()
        self._write_lock = asyncio.Lock()
        self._unsaved: PrivacyNotSavedError | None = None
        #: True while the strictest state taken for an unreadable choice has not been replaced by
        #: one the owner made and that is on disk.
        self.kept_choice_unreadable = False
        #: Told once when that ends.
        self.on_unreadable_resolved: Callable[[], Awaitable[object]] | None = None
        if store_path is not None:
            self._restore(_read_kept(store_path))
        # Stamps every privacy state handed out (capture and mode events, registration replies):
        # the epoch names this instance, the number rises, so a worker can tell a state that was
        # overtaken by a newer one from one that is newer itself.
        self._epoch = secrets.token_hex(8)
        self._seq = 0

    @classmethod
    def from_config(cls, privacy_config: PrivacyConfig, **kwargs: Any) -> PrivacyService:
        """Build from the typed `privacy` section of `NoxConfig`."""
        return cls(
            mode=PrivacyMode(privacy_config.mode),
            capture=privacy_config.capture.model_dump(),
            zones=configured_zones(privacy_config.zones),
            **kwargs,
        )

    # ---- read side -------------------------------------------------------------------------------

    def _restore(self, kept: _Kept) -> None:
        self._kept = kept
        self.kept_choice_unreadable = kept.unreadable
        if kept.mode is not None:
            self._mode = max(self._mode, kept.mode, key=_STRICTNESS.index)
        for kind, allowed in kept.capture.items():
            self._capture[kind] = self._capture[kind] and allowed
        if kept.awaiting_microphone:
            self._capture["microphone"] = False
        if kept.private_session:
            self._private_session = True
            set_private_logging(True)

    def _chosen_by(self, actor: str) -> None:
        """A change the owner makes at this machine replaces the state taken for an unreadable
        file; one Nox or a remote chat makes does not."""
        if actor not in _NOT_THE_OWNER:
            self._kept.unreadable = False

    def _keep(self) -> None:
        """Write the choice down, without making the change wait for the disk: a stop forces
        OFFLINE through here, and what follows it must not queue behind a slow write."""
        if self._store_path is None:
            return
        task = asyncio.get_running_loop().create_task(self._write(self._store_path))
        self._writes.add(task)
        task.add_done_callback(self._writes.discard)

    async def _write(self, path: Path) -> None:
        async with self._write_lock:  # one at a time, each with the newest choice
            unreadable = self._kept.unreadable
            # Left out once answered: an older Nox reads an unknown field as a damaged file.
            unused = None if self._kept.awaiting_microphone else {"awaiting_microphone"}
            try:
                await asyncio.to_thread(
                    _write_kept, path, self._kept.model_dump_json(exclude=unused)
                )
            except PrivacyNotSavedError as exc:
                self._unsaved = exc  # for whoever asks in `flush`; already logged
            else:
                self._unsaved = None  # each write carries the whole choice
                if self.kept_choice_unreadable and not unreadable:
                    self.kept_choice_unreadable = False
                    if self.on_unreadable_resolved is not None:
                        await self.on_unreadable_resolved()

    async def flush(self) -> None:
        """Wait until every change made so far is on disk. Raises `PrivacyNotSavedError` when
        the choice still cannot be written, after trying once more."""
        if self._writes:
            await asyncio.wait(set(self._writes))
        if self._unsaved is None:
            return
        self._keep()
        await asyncio.wait(set(self._writes))
        if self._unsaved is not None:
            raise self._unsaved

    def set_safe_mode_source(self, is_engaged: Callable[[], bool]) -> None:
        """Tell the privacy service how to see the kill switch.

        Called once, right after the kill switch is built. The two services genuinely need each
        other, and naming the dependency here is clearer than handing the privacy service a
        mutable cell that is filled in later.
        """
        self._safe_mode = is_engaged

    @property
    def mode(self) -> PrivacyMode:
        """The privacy mode in force. While private mode is on, FULL and BALANCED act as PRIVATE
        (local only, nothing stored); OFFLINE stays OFFLINE. Every cloud, network and storage
        decision reads this, so private mode needs no rule of its own anywhere."""
        if self._private_session and self._mode in (PrivacyMode.FULL, PrivacyMode.BALANCED):
            return PrivacyMode.PRIVATE
        return self._mode

    @property
    def configured_mode(self) -> PrivacyMode:
        """The mode the user chose, which comes back when private mode ends. Changing it is
        relaxing or tightening measured against this, not against what private mode enforces."""
        return self._mode

    @property
    def zones(self) -> tuple[ZoneSpec, ...]:
        return self._zones

    @property
    def active_zone(self) -> str | None:
        return self._active_zone

    @property
    def panic(self) -> bool:
        return self._panic

    @property
    def private_session(self) -> bool:
        """Private mode: the user switched it on. Until it ends Nox uses local providers only
        (`mode` reads PRIVATE) and persists nothing said."""
        return self._private_session

    @property
    def capture_flags(self) -> dict[str, bool]:
        return dict(self._capture)

    @property
    def state(self) -> PrivacyState:
        return PrivacyState(
            mode=self.mode,
            microphone=self.allows_capture("microphone"),
            camera=self.allows_capture("camera"),
            screen=self.allows_capture("screen"),
            panic=self._panic,
            private_session=self._private_session,
            kept_choice_unreadable=self.kept_choice_unreadable,
        )

    def snapshot(self) -> PrivacySnapshot:
        return PrivacySnapshot(
            mode=self.mode,
            zone_active=self._active_zone is not None,
            safe_mode=self._safe_mode(),
            panic=self._panic,
            private_session=self._private_session,
            capture_disabled=frozenset(
                kind for kind in CAPTURE_KINDS if not self._capture.get(kind, False)
            ),
        )

    def bind_profile(self, active: Callable[[], Profile]) -> None:
        """Ask `active` what the profile in force closes (`SEALING_PROFILES`)."""
        self._profile = active

    def _sealed(self, permission: Literal["cloud_allowed", "memory_writes_allowed"]) -> bool:
        if self._profile is None:
            return False
        profile = self._profile()
        return profile.id in SEALING_PROFILES and not getattr(profile, permission)

    async def announce_profile(self) -> None:
        """Tell the indicators when a profile switch closed or reopened the cloud."""
        sealed = self._sealed("cloud_allowed")
        if sealed == self._cloud_sealed_announced:
            return
        self._cloud_sealed_announced = sealed
        await publish(self._bus, E.PRIVACY_CAPTURE_CHANGED, self.effective_capture())

    def allows_cloud(self) -> bool:
        return (
            self.mode in (PrivacyMode.FULL, PrivacyMode.BALANCED)
            and not self._panic
            and not self._safe_mode()
            and not self._sealed("cloud_allowed")
        )

    def allows_capture(self, kind: CaptureKind) -> bool:
        return (
            self._capture.get(kind, False)
            and not self._panic
            and not self._safe_mode()
            and self._active_zone is None
        )

    def allows_memory_write(self) -> bool:
        return (
            self.mode is not PrivacyMode.PRIVATE
            and not self._private_session
            and self._active_zone is None
            and not self._safe_mode()
            and not self._sealed("memory_writes_allowed")
        )

    def allows_screenshot_to_cloud(self) -> bool:
        return self.mode is PrivacyMode.FULL and self.allows_cloud() and self._active_zone is None

    def effective_capture(self) -> CaptureChanged:
        """The capture state in force, stamped: each call gets a higher `seq` than the last (shared
        with mode events) under this instance's `epoch`, so the later of two states is always
        recognisable as the later one."""
        return CaptureChanged(
            microphone=self.allows_capture("microphone"),
            camera=self.allows_capture("camera"),
            screen=self.allows_capture("screen"),
            cloud=self.allows_cloud(),
            seq=self._next_seq(),
            epoch=self._epoch,
        )

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _mode_changed(self, previous: PrivacyMode, by: str) -> PrivacyModeChanged:
        return PrivacyModeChanged(
            previous=previous.value,
            current=self.mode.value,
            by=by,
            seq=self._next_seq(),
            epoch=self._epoch,
        )

    # ---- zones -----------------------------------------------------------------------------------

    def match_zone(self, window_title: str = "", process_name: str = "") -> str | None:
        title = window_title.strip()
        process = process_name.strip()
        for zone in self._zones:
            if title and zone_matches(title, zone.window_titles):
                return zone.id
            if process and zone_matches(process, zone.processes):
                return zone.id
        return None

    def path_zone(self, path: str) -> str | None:
        text = path.replace("\\", "/").strip()
        if not text:
            return None
        for zone in self._zones:
            if zone_matches(text, zone.paths):
                return zone.id
        return None

    def zone_active(self, window_title: str = "", process_name: str = "") -> bool:
        return self.match_zone(window_title, process_name) is not None

    async def observe_foreground(self, window_title: str, process_name: str = "") -> str | None:
        """Update the active zone from the foreground window; emits capture_changed on change."""
        self._foreground = (window_title, process_name)
        zone = self.match_zone(window_title, process_name)
        if zone == self._active_zone:
            return zone
        previous = self._active_zone
        self._active_zone = zone
        self._audit.append(
            actor="sensor",
            action="zone.enter" if zone else "zone.leave",
            target=zone or previous or "",
            decision="allow",
            result="ok",
        )
        # Formalizes the event `PetService._on_zone` already subscribes to by this literal name
        # Only the boolean and the zone id ever go on the bus, never the
        # window title/process that triggered the match. Published before CAPTURE_CHANGED so
        # existing callers that assert "the last published event is capture_changed" still hold.
        await publish(self._bus, E.PRIVACY_ZONE_CHANGED, {"active": zone is not None, "zone": zone})
        await publish(self._bus, E.PRIVACY_CAPTURE_CHANGED, self.effective_capture())
        log.info("privacy.zone_changed", zone=zone)
        return zone

    # ---- write side ------------------------------------------------------------------------------

    async def set_zones(self, entries: Sequence[str], *, by: str) -> None:
        """Replace the zones with those of `privacy.zones`. Whether the caller may take one away
        is decided before (`nox.settings.editor`)."""
        self._zones = configured_zones(entries)
        self._audit.append(
            actor=by,
            action="zones.set",
            target="",
            decision="allow",
            result="ok",
            details={"count": str(len(self._zones))},
        )
        await self.observe_foreground(*self._foreground)

    async def set_mode(
        self, mode: PrivacyMode, *, by: str = "user", confirmed: bool = False
    ) -> PrivacyModeChange:
        mode = PrivacyMode(mode)
        previous = self._mode
        if mode is PrivacyMode.FULL and previous is not PrivacyMode.FULL and not confirmed:
            self._audit.append(
                actor=by,
                action="mode.set",
                target=mode.value,
                decision="confirm",
                result="pending",
            )
            return PrivacyModeChange(
                previous=previous,
                current=previous,
                applied=False,
                requires_confirmation=True,
                by=by,
            )
        if mode is previous:
            return PrivacyModeChange(previous=previous, current=previous, applied=False, by=by)
        in_force = self.mode
        self._mode = mode
        self._kept.mode = mode
        self._chosen_by(by)
        self._keep()
        self._audit.append(
            actor=by,
            action="mode.set",
            target=mode.value,
            decision="allow",
            result="ok",
            details={"previous": previous.value},
        )
        await publish(
            self._bus,
            E.PRIVACY_MODE_CHANGED,
            self._mode_changed(in_force, by),
        )
        await publish(self._bus, E.PRIVACY_CAPTURE_CHANGED, self.effective_capture())
        log.info("privacy.mode_changed", previous=previous.value, current=mode.value, by=by)
        return PrivacyModeChange(previous=previous, current=mode, applied=True, by=by)

    async def set_capture(
        self,
        *,
        microphone: bool | None = None,
        camera: bool | None = None,
        screen: bool | None = None,
        by: str = "user",
    ) -> CaptureChanged:
        changes = {"microphone": microphone, "camera": camera, "screen": screen}
        for kind, value in changes.items():
            if value is not None:
                self._capture[kind] = bool(value)
        self._kept.capture.update(
            {kind: bool(changes[kind]) for kind in CAPTURE_KINDS if changes[kind] is not None}
        )
        self._chosen_by(by)
        if microphone is not None and by not in _NOT_THE_OWNER:
            self._kept.awaiting_microphone = False
        self._keep()
        self._audit.append(
            actor=by,
            action="capture.set",
            target="",
            decision="allow",
            result="ok",
            details={k: str(v) for k, v in changes.items() if v is not None},
        )
        current = self.effective_capture()
        await publish(self._bus, E.PRIVACY_CAPTURE_CHANGED, current)
        return current

    @property
    def microphone_choice(self) -> bool | None:
        """What was chosen for the microphone while Nox ran; None when nothing was."""
        return self._kept.capture.get("microphone")

    @property
    def awaiting_microphone(self) -> bool:
        return self._kept.awaiting_microphone

    async def await_microphone_answer(self) -> None:
        """Keep the microphone closed until the owner answers; on disk when this returns.
        Raises `PrivacyNotSavedError`."""
        self._capture["microphone"] = False
        self._kept.awaiting_microphone = True
        self._keep()
        await self.flush()

    async def microphone_answered(self, allowed: bool) -> None:
        """`user.yaml` says yes to the open question; an off chosen in Nox itself stays."""
        self._kept.awaiting_microphone = False
        self._capture["microphone"] = allowed and self._kept.capture.get("microphone", True)
        self._keep()
        await publish(self._bus, E.PRIVACY_CAPTURE_CHANGED, self.effective_capture())

    async def set_private_session(self, active: bool, *, by: str) -> bool:
        """Switch private mode; True when it changed.

        Only `nox.private.PrivateSession` calls this, for a spoken command at this machine or a
        local UI. No tool, no model output and no remote or stream source leads here.

        The mode in force changes with it (`mode` reads PRIVATE while it is on), so it is
        announced like any privacy change: a cloud model that is running stops, the router and
        the network policy follow, and nothing has to know about private mode itself.
        """
        active = bool(active)
        if active == self._private_session:
            return False
        in_force = self.mode
        self._private_session = active
        self._kept.private_session = active
        self._chosen_by(by)
        self._keep()
        set_private_logging(active)
        self._audit.append(
            actor=by,
            action="private_session.set",
            target="on" if active else "off",
            decision="allow",
            result="ok",
        )
        log.info("privacy.private_session_changed", active=active)
        await publish(
            self._bus,
            E.PRIVACY_MODE_CHANGED,
            self._mode_changed(in_force, by),
        )
        await publish(self._bus, E.PRIVACY_CAPTURE_CHANGED, self.effective_capture())
        return True

    async def set_panic(self, active: bool, *, by: str = "user") -> None:
        if active == self._panic:
            return
        self._panic = active
        self._audit.append(
            actor=by,
            action="panic.set",
            target=str(active).lower(),
            decision="allow",
            result="ok",
        )
        await publish(self._bus, E.PRIVACY_CAPTURE_CHANGED, self.effective_capture())


def privacy_state_for_workers(privacy: PrivacyService | None) -> dict[str, Any]:
    """What a registering worker or plugin is told: the privacy mode and every capture kind in
    force right now (`seq` included). `privacy.*` events only announce changes, so a process that
    connects later learns the state it starts under from this alone.

    Without the privacy service the answer is the strictest one, OFFLINE with nothing allowed, so a
    missing service is never taken for permission. Callers read it after their last `await`, right
    before the reply is queued, so no change slips in between; the capture state's stamp (epoch,
    seq) also stamps the mode, which was read at the same moment."""
    if privacy is None:
        nothing = CaptureChanged(microphone=False, camera=False, screen=False, cloud=False)
        return {"mode": PrivacyMode.OFFLINE.value, "capture": nothing.model_dump()}
    return {"mode": privacy.mode.value, "capture": privacy.effective_capture().model_dump()}
