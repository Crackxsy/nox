"""Foreground sensor: change-only updates/events, real PrivacyService zone wiring, never
persisting window content beyond the state fields/events themselves, kill-switch pause."""

from __future__ import annotations

import pytest

from nox.core.events import E
from nox.core.state import PrivacyMode
from nox.security.privacy import PrivacyService
from nox.sensors.foreground import ForegroundSensor
from tests.unit.fakes import FakeBus, FakeState

from .conftest import FakeWin32Probe


async def test_poll_updates_state_and_emits_only_on_change(
    probe: FakeWin32Probe, bus: FakeBus, state: FakeState, privacy: PrivacyService
) -> None:
    sensor = ForegroundSensor(probe, bus, state, privacy, poll_interval_s=1.0)

    probe.set_foreground("Notepad", "notepad.exe")
    await sensor.poll()
    assert state.get("user.application") == "notepad.exe"
    assert state.get("user.window_title") == "Notepad"
    assert E.SENSOR_FOREGROUND_CHANGED in bus.names()
    published_after_first = len(bus.published)
    app_updates = [u for u in state.updates if u[0] == "user.application"]
    assert len(app_updates) == 1

    await sensor.poll()  # same window again: no new event, no new state write
    assert len(bus.published) == published_after_first
    assert len([u for u in state.updates if u[0] == "user.application"]) == 1


async def test_zone_entry_and_exit_publish_privacy_zone_changed(
    probe: FakeWin32Probe, bus: FakeBus, state: FakeState, privacy: PrivacyService
) -> None:
    sensor = ForegroundSensor(probe, bus, state, privacy)

    probe.set_foreground("KeePass - vault.kdbx", "keepass.exe")
    await sensor.poll()
    zone_events = [e.payload for e in bus.published if e.name == E.PRIVACY_ZONE_CHANGED]
    assert zone_events[-1] == {"active": True, "zone": "password_manager"}
    assert privacy.active_zone == "password_manager"

    probe.set_foreground("Notepad", "notepad.exe")
    await sensor.poll()
    zone_events = [e.payload for e in bus.published if e.name == E.PRIVACY_ZONE_CHANGED]
    assert zone_events[-1] == {"active": False, "zone": None}
    assert privacy.active_zone is None


async def test_browser_tab_title_switches_zone_within_same_process(
    probe: FakeWin32Probe, bus: FakeBus, state: FakeState, privacy: PrivacyService
) -> None:
    """The hardest case: one process (a browser), tab title flips between zoned/non-zoned."""
    sensor = ForegroundSensor(probe, bus, state, privacy)

    probe.set_foreground("Sparkasse - Mein Konto - Chrome", "chrome.exe")
    await sensor.poll()
    assert privacy.active_zone == "banking"

    probe.set_foreground("nox/repo: pull request 20 - Chrome", "chrome.exe")
    await sensor.poll()
    assert privacy.active_zone is None

    probe.set_foreground("Discord | #general - Chrome", "chrome.exe")
    await sensor.poll()
    assert privacy.active_zone == "discord"


async def test_zone_event_never_carries_the_window_title(
    probe: FakeWin32Probe, bus: FakeBus, state: FakeState, privacy: PrivacyService
) -> None:
    sensor = ForegroundSensor(probe, bus, state, privacy)
    probe.set_foreground("Steuererklärung 2025.pdf - Acrobat", "acrobat.exe")
    await sensor.poll()
    assert privacy.active_zone == "personal_documents"
    for event in bus.published:
        if event.name == E.PRIVACY_ZONE_CHANGED:
            assert set(event.payload) == {"active", "zone"}
            assert "Steuer" not in str(event.payload)


async def test_zoned_window_title_is_redacted_before_it_is_ever_written_anywhere(
    probe: FakeWin32Probe, bus: FakeBus, state: FakeState, privacy: PrivacyService
) -> None:
    """`NoxState` is checkpointed to SQLite, so the raw title must never reach
    `user.window_title` (or the `sensor.foreground_changed` payload) even for a zoned window -
    only "an app was open" (the process name) and the zone id may ever persist."""
    sensor = ForegroundSensor(probe, bus, state, privacy)
    probe.set_foreground("KeePass - vault.kdbx", "keepass.exe")

    await sensor.poll()

    assert privacy.active_zone == "password_manager"
    assert state.get("user.window_title") == ""
    assert state.get("user.application") == "keepass.exe"  # app identity still allowed
    foreground_events = [e for e in bus.published if e.name == E.SENSOR_FOREGROUND_CHANGED]
    assert foreground_events[-1].payload == {"process": "keepass.exe", "title": ""}
    for update in state.updates:
        assert "vault.kdbx" not in str(update)
    for event in bus.published:
        assert "vault.kdbx" not in str(event.payload)


async def test_kill_switch_pauses_polling(
    probe: FakeWin32Probe, bus: FakeBus, state: FakeState, privacy: PrivacyService
) -> None:
    sensor = ForegroundSensor(probe, bus, state, privacy, safe_mode=lambda: True)
    probe.set_foreground("Notepad", "notepad.exe")
    result = await sensor.poll()
    assert result is None
    assert sensor.last is None
    assert state.updates == []
    assert bus.published == []


async def test_a_failing_state_write_does_not_leave_a_zoned_window_unprotected(
    probe: FakeWin32Probe, bus: FakeBus, state: FakeState, privacy: PrivacyService
) -> None:
    sensor = ForegroundSensor(probe, bus, state, privacy)

    async def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("state store unavailable")

    working = state.update
    state.update = broken  # type: ignore[method-assign]
    probe.set_foreground("KeePass - vault.kdbx", "keepass.exe")
    with pytest.raises(RuntimeError):
        await sensor.poll()
    assert privacy.active_zone == "password_manager"

    # The same window is sampled again until it was written down.
    state.update = working  # type: ignore[method-assign]
    await sensor.poll()
    assert state.get("user.application") == "keepass.exe"


async def test_returning_to_a_zoned_window_after_a_failed_sample_zones_it_again(
    probe: FakeWin32Probe, bus: FakeBus, state: FakeState, privacy: PrivacyService
) -> None:
    sensor = ForegroundSensor(probe, bus, state, privacy)
    probe.set_foreground("KeePass - vault.kdbx", "keepass.exe")
    await sensor.poll()

    async def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("state store unavailable")

    working = state.update
    state.update = broken  # type: ignore[method-assign]
    probe.set_foreground("Notepad", "notepad.exe")
    with pytest.raises(RuntimeError):
        await sensor.poll()
    assert privacy.active_zone is None

    state.update = working  # type: ignore[method-assign]
    probe.set_foreground("KeePass - vault.kdbx", "keepass.exe")
    await sensor.poll()

    assert privacy.active_zone == "password_manager"


@pytest.mark.parametrize("mode", [PrivacyMode.PRIVATE, PrivacyMode.OFFLINE])
async def test_no_title_is_kept_in_private_or_offline_mode(
    probe: FakeWin32Probe,
    bus: FakeBus,
    state: FakeState,
    privacy: PrivacyService,
    mode: PrivacyMode,
) -> None:
    sensor = ForegroundSensor(probe, bus, state, privacy)
    probe.set_foreground("Entwurf Muster - Editor", "editor.exe")
    await sensor.poll()

    await privacy.set_mode(mode)
    await sensor.poll()  # the same window: what was written before is taken out again

    assert state.get("user.window_title") == ""
    assert state.get("user.application") == "editor.exe"
    changed = [e for e in bus.published if e.name == E.SENSOR_FOREGROUND_CHANGED]
    assert changed[-1].payload == {"process": "editor.exe", "title": ""}


async def test_a_stop_does_not_leave_the_last_title_standing(
    probe: FakeWin32Probe, bus: FakeBus, state: FakeState, privacy: PrivacyService
) -> None:
    stopped = False
    sensor = ForegroundSensor(probe, bus, state, privacy, safe_mode=lambda: stopped)
    probe.set_foreground("Entwurf Muster - Editor", "editor.exe")
    await sensor.poll()

    stopped = True
    await sensor.poll()

    assert state.get("user.window_title") == ""
    assert sensor.last is None  # the title is not held in memory either
    writes = len(state.updates)
    await sensor.poll()  # nothing is sampled, nothing more is written
    assert len(state.updates) == writes

    stopped = False
    await sensor.poll()
    assert state.get("user.window_title") == "Entwurf Muster - Editor"


async def test_a_title_that_could_not_be_removed_at_a_stop_is_removed_at_the_next_poll(
    probe: FakeWin32Probe, bus: FakeBus, state: FakeState, privacy: PrivacyService
) -> None:
    stopped = False
    sensor = ForegroundSensor(probe, bus, state, privacy, safe_mode=lambda: stopped)
    probe.set_foreground("Entwurf Muster - Editor", "editor.exe")
    await sensor.poll()

    async def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("state store unavailable")

    working = state.update
    state.update = broken  # type: ignore[method-assign]
    stopped = True
    with pytest.raises(RuntimeError):
        await sensor.poll()

    state.update = working  # type: ignore[method-assign]
    await sensor.poll()

    assert state.get("user.window_title") == ""


async def test_a_switch_to_private_while_a_sample_is_taken_keeps_the_title_out(
    probe: FakeWin32Probe, bus: FakeBus, state: FakeState, privacy: PrivacyService
) -> None:
    sensor = ForegroundSensor(probe, bus, state, privacy)
    observe = privacy.observe_foreground

    async def switched_meanwhile(title: str, process_name: str = "") -> str | None:
        await privacy.set_mode(PrivacyMode.PRIVATE)
        return await observe(title, process_name)

    privacy.observe_foreground = switched_meanwhile  # type: ignore[method-assign]
    probe.set_foreground("Entwurf Muster - Editor", "editor.exe")
    await sensor.poll()

    assert state.get("user.window_title") == ""
    assert all("Entwurf" not in str(event.payload) for event in bus.published)


async def test_a_switch_to_private_while_the_title_is_written_keeps_it_off_the_event(
    probe: FakeWin32Probe, bus: FakeBus, state: FakeState, privacy: PrivacyService
) -> None:
    sensor = ForegroundSensor(probe, bus, state, privacy)
    update = state.update

    async def switched_meanwhile(path: str, value: object, *, reason: str = "") -> int:
        version = await update(path, value, reason=reason)
        if path == "user.window_title" and value:
            await privacy.set_mode(PrivacyMode.PRIVATE)
        return version

    state.update = switched_meanwhile  # type: ignore[method-assign]
    probe.set_foreground("Entwurf Muster - Editor", "editor.exe")
    await sensor.poll()

    changed = [e for e in bus.published if e.name == E.SENSOR_FOREGROUND_CHANGED]
    assert [e.payload for e in changed] == [{"process": "editor.exe", "title": ""}]
    assert state.get("user.window_title") == ""

    state.update = update  # type: ignore[method-assign]
    await privacy.set_mode(PrivacyMode.BALANCED)
    await sensor.poll()  # the same window: the title is taken again
    assert state.get("user.window_title") == "Entwurf Muster - Editor"


async def test_a_zone_added_while_a_sample_is_taken_keeps_the_title_out(
    probe: FakeWin32Probe, bus: FakeBus, privacy: PrivacyService
) -> None:
    class Added(FakeState):
        async def update(self, path: str, value: object, *, reason: str = "") -> int:
            if path == "user.application":
                await privacy.set_zones(["Quastenflosser"], by="settings")
            return await super().update(path, value, reason=reason)

    state = Added()
    sensor = ForegroundSensor(probe, bus, state, privacy)
    probe.set_foreground("Beispielbrief Quastenflosser", "editor.exe")

    await sensor.poll()

    assert not [u for u in state.updates if "Quastenflosser" in str(u[1])]
