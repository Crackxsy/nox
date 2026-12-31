"""A new zone takes the window title out at once: live state and checkpoint history, even while
the window in front stays the same."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from nox.core.bus import AsyncEventBus
from nox.core.config import NoxConfig
from nox.core.events import E, Event
from nox.core.statemgr import NoxStateManager
from nox.data.db import Database
from nox.data.repos import StateCheckpointRepository
from nox.security.privacy import PrivacyService
from nox.sensors.foreground import ForegroundSensor
from nox.settings.install import build_appliers
from tests.unit.sensors.conftest import FakeWin32Probe

TITLE = "Entwurf Beispielbrief Quastenflosser"
OLDER = "Notizen Beispielgarten Zwergmispel"


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "nox.db")
    database.migrate()
    yield database
    database.close()


class Running:
    """The core's parts that take part, a sensor over a fake window, and what it published."""

    def __init__(self, config: NoxConfig, db: Database) -> None:
        self.bus = AsyncEventBus()
        self.db = db
        self.state = NoxStateManager(
            self.bus, StateCheckpointRepository(db), checkpoint_interval_s=10
        )
        self.privacy = PrivacyService(zones=config.privacy.zones, bus=self.bus)
        self.probe = FakeWin32Probe()
        self.sensor = ForegroundSensor(self.probe, self.bus, self.state, self.privacy)
        self.published: list[str] = []
        self.bus.subscribe(E.SENSOR_FOREGROUND_CHANGED, self._seen)
        core = SimpleNamespace(
            config=config,
            bus=self.bus,
            security=SimpleNamespace(privacy=self.privacy),
            registry=None,
            orchestrator=None,
            state=self.state,
            db=db,
        )
        self.set_zones = build_appliers(core)["privacy.zones"]
        self.zones = list(config.privacy.zones)

    async def _seen(self, event: Event) -> None:
        self.published.append(str(event.payload.get("title")))

    async def look_at(self, title: str) -> None:
        self.probe.set_foreground(title, "editor.exe")
        await self.sensor.poll()
        await self.state.checkpoint(immediate=True)

    def titled_rows(self) -> int:
        rows = self.db.fetch_all("SELECT json FROM state_checkpoints")
        return sum(TITLE in str(row["json"]) or OLDER in str(row["json"]) for row in rows)


@pytest.fixture
async def running(config: NoxConfig, db: Database) -> Running:
    core = Running(config, db)
    await core.look_at(OLDER)
    await core.look_at(TITLE)
    assert core.state.state.user.window_title == TITLE
    assert core.titled_rows() >= 2
    return core


async def test_the_window_in_front_loses_its_title_when_a_zone_now_covers_it(
    running: Running,
) -> None:
    await running.set_zones([*running.zones, "Quastenflosser"])

    assert running.privacy.active_zone is not None
    assert running.state.state.user.window_title == ""
    assert running.titled_rows() == 0

    await running.sensor.poll()  # the same window: taken in again, as a zoned one
    assert running.published[-1] == ""
    assert running.state.state.user.window_title == ""
    await running.state.checkpoint(immediate=True)
    assert running.titled_rows() == 0


async def test_an_older_window_of_a_new_zone_leaves_the_history_too(running: Running) -> None:
    await running.set_zones([*running.zones, "Zwergmispel"])

    assert running.titled_rows() == 0
    await running.sensor.poll()  # the window in front is not covered: its title is back
    assert running.state.state.user.window_title == TITLE


async def test_a_busy_history_is_logged_and_does_not_undo_the_change(
    running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    def busy(_self: StateCheckpointRepository) -> int:
        raise sqlite3.OperationalError("the write-ahead log is busy")

    monkeypatch.setattr(StateCheckpointRepository, "forget_window_titles", busy)

    await running.set_zones([*running.zones, "Quastenflosser"])

    assert running.privacy.active_zone is not None
    assert running.state.state.user.window_title == ""
