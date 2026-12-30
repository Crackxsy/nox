"""What the person has to know when a safety step did not do what was asked.

* A mode switch could not apply its security profile (`security.profile_switch_failed`).
* OBS has no privacy scene for the panic button, or a panic could not switch to it
  (`obs.privacy_scene_checked`). The stop that comes with a panic ends the OBS plugin, so a panic
  is also answered from what the plugin reported before.

Each becomes a security notice: always shown, never spoken (Nox's voice may be on stream), and
only the person dismisses it.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from nox.core.events import E, Event, EventBus
from nox.proactive.service import ProactiveService

__all__ = ["SafetyNoticeRelay"]

#: The plugin reports the scene on every connect: the same gap is not announced more often.
REPEAT_AFTER_S = 30 * 60.0


class SafetyNoticeRelay:
    def __init__(
        self,
        service: ProactiveService,
        *,
        language: Callable[[], str],
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._service = service
        self._language = language
        self._monotonic = monotonic
        #: The privacy scene OBS was last found without; None while it has it, or nothing is known.
        self._missing: str | None = None
        self._said_at: float | None = None
        self._unsubs: list[Callable[[], None]] = []

    def attach(self, bus: EventBus) -> None:
        self._unsubs = [
            bus.subscribe(E.SECURITY_PROFILE_SWITCH_FAILED, self._on_switch_failed),
            bus.subscribe(E.OBS_PRIVACY_SCENE_CHECKED, self._on_scene_checked),
            bus.subscribe(E.SECURITY_PANIC, self._on_panic),
        ]

    def detach(self) -> None:
        for unsubscribe in self._unsubs:
            unsubscribe()
        self._unsubs.clear()

    def _text(self, de: str, en: str) -> str:
        return de if self._language().lower().startswith("de") else en

    async def _say(self, de: str, en: str) -> None:
        await self._service.notify("urgent", "security", self._text(de, en), speak=False)

    async def _on_switch_failed(self, event: Event) -> None:
        target = str(event.payload.get("target", ""))
        active = str(event.payload.get("active", ""))
        if event.payload.get("closed"):
            now_de = f"Vorsorglich gilt jetzt das Profil „{active}“."
            now_en = f"To be safe, the profile '{active}' is now in force."
        else:
            now_de = f"Es gilt weiter das Profil „{active}“; der Not-Aus beendet alles sofort."
            now_en = f"The profile '{active}' stays in force; the emergency stop ends everything."
        await self._say(
            f"Das Sicherheitsprofil „{target}“ lässt sich nicht anwenden. {now_de} "
            "Prüfe die Profildateien und starte Nox neu.",
            f"The security profile '{target}' could not be applied. {now_en} "
            "Check the profile files and restart Nox.",
        )

    async def _on_scene_checked(self, event: Event) -> None:
        scene = str(event.payload.get("scene", ""))
        if event.payload.get("panic_failed"):
            self._missing = scene if event.payload.get("missing") else None
            await self._panic_failed(scene)
            return
        if not event.payload.get("missing"):
            self._missing, self._said_at = None, None
            return
        self._missing = scene
        now = self._monotonic()
        if self._said_at is not None and now - self._said_at < REPEAT_AFTER_S:
            return
        self._said_at = now
        await self._say(
            f"OBS hat die Privacy-Szene „{scene}“ nicht: die Panik-Taste kann das Bild nicht "
            "umschalten. Lege die Szene in OBS an oder trage in Nox ihren Namen ein.",
            f"OBS has no privacy scene '{scene}': the panic button cannot switch the picture. "
            "Create the scene in OBS or enter its name in Nox.",
        )

    async def _on_panic(self, _event: Event) -> None:
        if self._missing is not None:
            await self._panic_failed(self._missing)

    async def _panic_failed(self, scene: str) -> None:
        await self._say(
            f"Panik: OBS wurde NICHT auf die Privacy-Szene „{scene}“ umgeschaltet. "
            "Schalte in OBS selbst um oder beende die Übertragung.",
            f"Panic: OBS was NOT switched to the privacy scene '{scene}'. "
            "Switch the scene in OBS yourself or end the stream.",
        )
