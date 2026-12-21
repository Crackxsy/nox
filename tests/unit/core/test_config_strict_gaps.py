"""A broken `user.yaml` loosens nothing: not by falling back to a default, not over a
stricter profile, and not by crashing on a file that is not UTF-8."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from nox.core.boot.persistence import DbTurnStore
from nox.core.config import NoxConfig, load_config
from nox.data.db import Database
from nox.data.repos import TurnRepository

DEFAULTS = Path(__file__).resolve().parents[3] / "config" / "defaults.yaml"

STRICT: dict[str, Any] = {
    "sensors.enabled": False,
    "watch.enabled": False,
    "day.enabled": False,
    "proactive.enabled": False,
    "stream.auto_session.enabled": False,
    "privacy.retention.raw_transcripts_days": 0,
    "stream.chat.retain_raw_text_days": 0,
}


def value(config: NoxConfig, dotted: str) -> Any:
    node: Any = config
    for part in dotted.split("."):
        node = getattr(node, part)
    return node


def nested(dotted: str, leaf: Any) -> dict[str, Any]:
    for part in reversed(dotted.split(".")):
        leaf = {part: leaf}
    return leaf


def load(tmp_path: Path, content: bytes, profile: dict[str, Any] | None = None) -> NoxConfig:
    user = tmp_path / "user.yaml"
    user.write_bytes(content)
    if profile is None:
        return load_config(DEFAULTS, user)
    (tmp_path / "profiles").mkdir()
    (tmp_path / "profiles" / "p.yaml").write_text(yaml.safe_dump(profile), encoding="utf-8")
    return load_config(DEFAULTS, user, profile_id="p")


@pytest.mark.parametrize("key", STRICT)
def test_an_invalid_value_becomes_the_strict_one(key: str, tmp_path: Path) -> None:
    config = load(tmp_path, yaml.safe_dump(nested(key, "-x")).encode())
    assert value(config, key) == STRICT[key]


@pytest.mark.parametrize(
    "content",
    [
        b"watch: [",
        "identity: {name: Zo\u00eb}".encode("cp1252"),
        "watch: {enabled: false}".encode("utf-16"),
        b"since: 2026-13-45",
    ],
    ids=["syntax", "cp1252", "utf-16", "impossible date"],
)
def test_a_file_that_cannot_be_read_is_strict_and_does_not_crash(
    content: bytes, tmp_path: Path
) -> None:
    config = load(tmp_path, content)
    assert {key: value(config, key) for key in STRICT} == STRICT
    assert [w.kind for w in config.warnings] == ["unreadable"]


@pytest.mark.parametrize(
    ("key", "user", "profile", "expected"),
    [
        ("privacy.zones", ["alpha", 5], ["beta"], ["alpha", "beta"]),
        ("plugins.enabled", ["obs", "twitch", 5], ["obs"], ["obs"]),
        ("plugins.enabled", ["obs", 5], [], []),
        ("home.areas_allowed", ["kitchen", 5], [], ["kitchen"]),
    ],
)
def test_a_stricter_profile_is_not_undone_by_a_floor(
    key: str, user: list[Any], profile: list[Any], expected: list[str], tmp_path: Path
) -> None:
    config = load(tmp_path, yaml.safe_dump(nested(key, user)).encode(), nested(key, profile))
    got = value(config, key)
    assert [item for item in got if item in expected] == expected
    if key != "privacy.zones":  # the shipped zones stay on top
        assert got == expected


async def test_zero_days_write_no_text_instead_of_keeping_it_forever(tmp_path: Path) -> None:
    db = Database(tmp_path / "nox.db")
    db.migrate()
    columns = "id, started_at, mode, privacy_mode"
    db.execute(f"INSERT INTO sessions ({columns}) VALUES ('s', 'x', 'm', 'p')")
    turns = TurnRepository(db)

    await DbTurnStore(turns, 0).record("s", "user", "hello")

    assert db.fetch_all("SELECT id FROM turns") == []
    assert turns.purge_expired(datetime.now(UTC)) == 0
    db.close()
