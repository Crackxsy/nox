"""A hand-edited mistake in what guards the home never opens it up."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from nox.core.config import NoxConfig, load_config

DEFAULTS = Path(__file__).resolve().parents[3] / "config" / "defaults.yaml"
STRICT = "(setting unreadable: all)"


def _load(tmp_path: Path, data: dict[str, Any]) -> NoxConfig:
    user = tmp_path / "user.yaml"
    user.write_text(yaml.safe_dump(data), encoding="utf-8")
    return load_config(DEFAULTS, user)


@pytest.mark.parametrize("key", ["never_bulk", "relays"])
def test_a_single_text_stays_on_the_list(tmp_path: Path, key: str) -> None:
    config = _load(tmp_path, {"home": {key: "switch.vorrat"}})
    assert getattr(config.home, key) == ["switch.vorrat"]


@pytest.mark.parametrize("key", ["never_bulk", "relays"])
@pytest.mark.parametrize(
    "value",
    [5, {"switch.vorrat": True}, ["switch.vorrat", 5], "switch.vorrat, switch.kaffee", ""],
)
def test_entries_that_cannot_be_saved_make_the_home_strict(
    tmp_path: Path, key: str, value: object
) -> None:
    config = _load(tmp_path, {"home": {key: value}})
    assert STRICT in getattr(config.home, key)
    if isinstance(value, list):
        assert "switch.vorrat" in getattr(config.home, key)


@pytest.mark.parametrize("key", ["never_bulk", "relays"])
def test_an_empty_line_is_no_entry(tmp_path: Path, key: str) -> None:
    assert getattr(_load(tmp_path, {"home": {key: None}}).home, key) == []


@pytest.mark.parametrize(("typed", "key"), [("never_bluk", "never_bulk"), ("relay", "relays")])
def test_a_misspelled_list_still_protects(tmp_path: Path, typed: str, key: str) -> None:
    config = _load(tmp_path, {"home": {typed: ["switch.vorrat"]}})
    assert getattr(config.home, key) == ["switch.vorrat"]


def test_a_home_section_of_the_wrong_type_is_strict(tmp_path: Path) -> None:
    config = _load(tmp_path, {"home": "on"})
    assert STRICT in config.home.never_bulk and STRICT in config.home.relays


@pytest.mark.parametrize("key", ["blind_covers", "roomless_allowed"])
def test_a_broken_release_list_keeps_only_what_is_valid(tmp_path: Path, key: str) -> None:
    config = _load(tmp_path, {"home": {key: ["cover.markise", 5]}})
    assert getattr(config.home, key) == ["cover.markise"]
    assert getattr(_load(tmp_path, {"home": {key: "cover.markise"}}).home, key) == []


def test_a_broken_date_accepts_no_weak_sandbox(tmp_path: Path) -> None:
    user = tmp_path / "user.yaml"
    user.write_text(
        "hands: {accept_weak_sandbox: true, accept_weak_sandbox_until: soon}\n", encoding="utf-8"
    )
    config = load_config(DEFAULTS, user, overrides=None)
    assert config.hands.accept_weak_sandbox_until == ""
    assert config.hands.accept_weak_sandbox is False
    assert "hands.accept_weak_sandbox_until" in [
        w.key for w in config.warnings if w.kind == "strict_value"
    ]


@pytest.mark.parametrize("key", ["never_bulk", "relays"])
@pytest.mark.parametrize(
    "entry", ["switch.vorrat, switch.kaffee", "Vorrat", "switch.", "", "switch.a switch.b"]
)
def test_an_entry_that_is_no_entity_id_makes_the_home_strict(
    tmp_path: Path, key: str, entry: str
) -> None:
    config = _load(tmp_path, {"home": {key: ["light.decke", entry]}})
    assert getattr(config.home, key) == ["light.decke", STRICT]
    assert f"home.{key}" in [w.key for w in config.warnings if w.kind == "strict_value"]


@pytest.mark.parametrize("key", ["never_bulk", "relays"])
def test_ids_typed_with_capitals_or_spaces_are_still_ids(tmp_path: Path, key: str) -> None:
    config = _load(tmp_path, {"home": {key: [" Switch.Vorrat "]}})
    assert getattr(config.home, key) == ["switch.vorrat"]
    assert config.warnings == []
