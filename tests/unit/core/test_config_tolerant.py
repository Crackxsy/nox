"""A hand-edited `user.yaml`: one wrong line costs that line, and never opens anything up."""

from __future__ import annotations

from collections.abc import MutableMapping
from pathlib import Path
from typing import Any

import pytest
import yaml

from nox.core.config import NoxConfig, load_config, migrations
from nox.core.config.migrations import migrate_layer
from nox.core.config.safety import DENY_LISTS, MISSING, SAFETY_RULES
from nox.core.config.tolerant import apply_floors, floors_for_unreadable, repair_layer

DEFAULTS = Path(__file__).resolve().parents[3] / "config" / "defaults.yaml"
RAW_DEFAULTS: dict[str, Any] = yaml.safe_load(DEFAULTS.read_text(encoding="utf-8"))


def load(tmp_path: Path, data: object) -> NoxConfig:
    user = tmp_path / "user.yaml"
    user.write_text(yaml.safe_dump(data), encoding="utf-8")
    return load_config(DEFAULTS, user)


def keys(config: NoxConfig, kind: str) -> list[str]:
    return [w.key for w in config.warnings if w.kind == kind]


# ---- the rest of the file survives ---------------------------------------------------------------


def test_one_bad_value_and_one_unknown_section_keep_everything_else(tmp_path: Path) -> None:
    config = load(
        tmp_path,
        {
            "ipc": {"port": 8123, "http_port": "not a port"},
            "identity": {"name": "Nix"},
            "privacy": {"mode": "private"},
            "something_new": {"x": 1},
        },
    )
    assert config.ipc.port == 8123
    assert config.ipc.http_port == 47801
    assert config.identity.name == "Nix"
    assert config.privacy.mode == "private"
    assert keys(config, "unknown_key") == ["something_new"]
    assert keys(config, "invalid_value") == ["ipc.http_port"]
    assert keys(config, "strict_value") == []


def test_an_empty_section_sets_nothing_and_warns_about_nothing(tmp_path: Path) -> None:
    config = load(tmp_path, {"privacy": None, "voice": {"stt": None}, "ipc": {"port": 8123}})
    assert config.ipc.port == 8123
    assert config.privacy.mode == "balanced"
    assert config.warnings == []


def test_an_optional_value_may_still_be_null(tmp_path: Path) -> None:
    config = load(tmp_path, {"logging": {"retention_days": None}, "plugins": {"dir": None}})
    assert config.warnings == []


def test_a_rule_about_two_settings_drops_only_those_two(tmp_path: Path) -> None:
    config = load(
        tmp_path,
        {"supervisor": {"missed_for_graceful": 9, "missed_for_hard": 2, "restart_limit": 7}},
    )
    assert config.supervisor.restart_limit == 7
    assert (config.supervisor.missed_for_graceful, config.supervisor.missed_for_hard) == (5, 10)


def test_one_bad_entry_of_a_mapping_goes_alone(tmp_path: Path) -> None:
    config = load(tmp_path, {"attention": {"per_mode": {"coding": 9, "companion": 2}}})
    assert config.attention.per_mode["companion"] == 2
    assert config.attention.per_mode["coding"] != 9


def test_a_broken_block_in_a_list_goes_whole_and_the_others_stay(tmp_path: Path) -> None:
    config = load(
        tmp_path,
        {
            "mcp": {
                "servers": [
                    {"id": "first", "command": ["a"]},
                    {"id": "second", "command": ["b"], "enabled": "perhaps"},
                    {"id": "third", "command": ["c"], "colour": "red"},
                    {"id": "BAD ID", "command": ["d"]},
                ]
            }
        },
    )
    # "second" is not started with a guessed `enabled`; the unknown key costs "third" nothing.
    assert [server.id for server in config.mcp.servers] == ["first", "third"]
    assert "mcp.servers.2.colour" in keys(config, "unknown_key")


def test_a_preset_with_a_broken_step_is_not_run_in_half(tmp_path: Path) -> None:
    good = {"id": "good", "name": "Good", "steps": [{"kind": "say", "text": "hi"}]}
    half = {
        "id": "half",
        "name": "Half",
        "steps": [{"kind": "say", "text": "hi"}, {"kind": "no-such-step"}],
    }
    config = load(tmp_path, {"presets": {"items": [half, good]}})
    assert [preset.id for preset in config.presets.items] == ["good"]


# ---- settings that protect fall back to the strictest value --------------------------------------


@pytest.mark.parametrize(
    ("layer", "read", "strict"),
    [
        ({"privacy": {"mode": "ofline"}}, lambda c: c.privacy.mode, "offline"),
        (
            {"privacy": {"capture": {"microphone": "nope"}}},
            lambda c: c.privacy.capture.microphone,
            False,
        ),
        (
            {"privacy": {"capture": {"screen": "maybe"}}},
            lambda c: c.privacy.capture.screen,
            False,
        ),
        ({"security": {"profile": "ofline"}}, lambda c: c.security.profile, "offline"),
        (
            {"security": {"pin_required_for_security_changes": "sometimes"}},
            lambda c: c.security.pin_required_for_security_changes,
            True,
        ),
        ({"security": {"audit": {"enabled": "x"}}}, lambda c: c.security.audit.enabled, True),
        ({"logging": {"pii_filter": "x"}}, lambda c: c.logging.pii_filter, True),
        ({"ipc": {"host": 5}}, lambda c: c.ipc.host, "127.0.0.1"),
        ({"ipc": {"lan": {"enabled": "x"}}}, lambda c: c.ipc.lan.enabled, False),
        ({"hands": {"web_enabled": "x"}}, lambda c: c.hands.web_enabled, False),
        ({"hands": {"windows_appcontainer": "x"}}, lambda c: c.hands.windows_appcontainer, True),
        ({"mcp": {"enabled": "x"}}, lambda c: c.mcp.enabled, False),
        ({"files": {"enabled": "x"}}, lambda c: c.files.enabled, False),
        ({"remote": {"enabled": "x"}}, lambda c: c.remote.enabled, False),
        ({"memory": {"capture_enabled": "x"}}, lambda c: c.memory.capture_enabled, False),
        (
            {"voice": {"stt": {"listening_mode": "ptt"}}},
            lambda c: c.voice.stt.listening_mode,
            "ptt_only",
        ),
        (
            {"ai": {"router": {"default_reasoner": "ollma"}}},
            lambda c: c.ai.router.default_reasoner,
            "rules",
        ),
        (
            {"ai": {"providers": {"claude_code": {"safe_mode": "x"}}}},
            lambda c: c.ai.providers.claude_code.safe_mode,
            True,
        ),
    ],
)
def test_an_invalid_protective_value_becomes_the_strictest_one(
    tmp_path: Path, layer: dict[str, Any], read: Any, strict: object
) -> None:
    config = load(tmp_path, layer)
    assert read(config) == strict
    assert keys(config, "strict_value")


@pytest.mark.parametrize(
    ("layer", "read", "strict"),
    [
        ({"privacy": {"mod": "offline"}}, lambda c: c.privacy.mode, "offline"),
        (
            {"privacy": {"captur": {"camera": False}}},
            lambda c: c.privacy.capture.microphone,
            False,
        ),
        ({"privcy": {"mode": "offline"}}, lambda c: c.privacy.mode, "offline"),
        ({"hands": {"web_enable": False}}, lambda c: c.hands.web_enabled, False),
    ],
)
def test_a_misspelled_protective_key_is_not_silently_open(
    tmp_path: Path, layer: dict[str, Any], read: Any, strict: object
) -> None:
    assert read(load(tmp_path, layer)) == strict


def test_the_correctly_spelled_setting_wins_over_a_stray_look_alike(tmp_path: Path) -> None:
    config = load(tmp_path, {"privacy": {"mode": "private", "mod": "x"}})
    assert config.privacy.mode == "private"
    assert keys(config, "strict_value") == []


def test_a_misspelled_allow_list_adds_no_permission(tmp_path: Path) -> None:
    config = load(tmp_path, {"security": {"egress_allowlis": ["somewhere.example:443"]}})
    assert config.security.egress_allowlist == []


def test_a_misspelled_deny_list_still_protects(tmp_path: Path) -> None:
    config = load(tmp_path, {"privacy": {"zone": ["my_bank_app"]}})
    assert "my_bank_app" in config.privacy.zones
    assert "banking" in config.privacy.zones


def test_a_broken_zone_entry_never_shrinks_the_zones(tmp_path: Path) -> None:
    config = load(tmp_path, {"privacy": {"zones": ["my_bank_app", 5]}})
    assert "my_bank_app" in config.privacy.zones
    assert set(RAW_DEFAULTS["privacy"]["zones"]) <= set(config.privacy.zones)


def test_a_broken_local_only_chain_does_not_bring_the_cloud_back(tmp_path: Path) -> None:
    config = load(tmp_path, {"ai": {"router": {"fallback_chain": ["ollma", "rules"]}}})
    assert config.ai.router.fallback_chain == ["rules"]


def test_a_broken_allow_list_keeps_only_what_is_valid(tmp_path: Path) -> None:
    config = load(tmp_path, {"plugins": {"enabled": ["obs", 5]}})
    assert config.plugins.enabled == ["obs"]


def test_unreadable_areas_mean_no_room_not_every_room(tmp_path: Path) -> None:
    config = load(tmp_path, {"home": {"areas_allowed": "kitchen"}})
    assert config.home.areas_allowed  # empty would mean every room


def test_a_section_of_the_wrong_type_makes_all_its_guards_strict(tmp_path: Path) -> None:
    config = load(tmp_path, {"privacy": "offline", "identity": {"name": "Nix"}})
    assert config.identity.name == "Nix"
    assert config.privacy.mode == "offline"
    capture = config.privacy.capture
    assert (capture.microphone, capture.camera, capture.screen) == (False, False, False)


@pytest.mark.parametrize("text", ["ipc: [unclosed", "- just\n- a list\n"])
def test_an_unreadable_file_makes_every_guard_strict(tmp_path: Path, text: str) -> None:
    user = tmp_path / "user.yaml"
    user.write_text(text, encoding="utf-8")
    config = load_config(DEFAULTS, user)
    assert config.privacy.mode == "offline"
    assert config.privacy.capture.microphone is False
    assert config.hands.web_enabled is False
    assert config.ipc.lan.enabled is False
    assert config.ai.router.fallback_chain == ["rules"]
    assert set(RAW_DEFAULTS["privacy"]["zones"]) <= set(config.privacy.zones)
    # The local model stays reachable: that reaches nothing outside this computer.
    assert config.security.loopback_allowlist == ["127.0.0.1:11434"]
    assert [w.kind for w in config.warnings] == ["unreadable"]
    assert user.read_text(encoding="utf-8") == text


def test_a_profile_cannot_undo_a_strict_value(tmp_path: Path) -> None:
    defaults = tmp_path / "cfg" / "defaults.yaml"
    defaults.parent.mkdir()
    defaults.write_text(DEFAULTS.read_text(encoding="utf-8"), encoding="utf-8")
    profile = tmp_path / "cfg" / "profiles" / "open.yaml"
    profile.parent.mkdir()
    profile.write_text("privacy: {mode: full}\nipc: {port: 8123}\n", encoding="utf-8")
    user = tmp_path / "user.yaml"
    user.write_text("privacy: {mode: ofline}\n", encoding="utf-8")
    config = load_config(defaults, user, "open")
    assert config.ipc.port == 8123
    assert config.privacy.mode == "offline"


def test_a_broken_calendar_host_list_reads_no_further_hosts(tmp_path: Path) -> None:
    """Calendar hosts may be read in privacy mode full or balanced: a list with one broken entry
    keeps the valid ones, and a profile cannot add hosts the user's list did not name."""
    defaults = tmp_path / "cfg" / "defaults.yaml"
    defaults.parent.mkdir()
    defaults.write_text(DEFAULTS.read_text(encoding="utf-8"), encoding="utf-8")
    profile = tmp_path / "cfg" / "profiles" / "wide.yaml"
    profile.parent.mkdir()
    profile.write_text(
        "security: {calendar_feed_hosts: ['calendar.example.org', '*.example.net']}\n",
        encoding="utf-8",
    )
    user = tmp_path / "user.yaml"
    user.write_text(
        "security: {calendar_feed_hosts: ['calendar.example.org', 'https://example.com/feed']}\n",
        encoding="utf-8",
    )
    config = load_config(defaults, user, "wide")
    assert config.security.calendar_feed_hosts == ["calendar.example.org"]
    assert "security.calendar_feed_hosts" in keys(config, "strict_value")
    user.write_text("security: [unclosed\n", encoding="utf-8")
    assert load_config(defaults, user, "wide").security.calendar_feed_hosts == []


def test_a_runtime_override_is_the_users_choice_and_still_applies(tmp_path: Path) -> None:
    user = tmp_path / "user.yaml"
    user.write_text("privacy: {mode: ofline}\n", encoding="utf-8")
    config = load_config(DEFAULTS, user, overrides={"privacy": {"mode": "private"}})
    assert config.privacy.mode == "private"


# ---- the rule table ------------------------------------------------------------------------------


def _read_attribute(config: NoxConfig, dotted: str) -> object:
    current: Any = config
    for part in dotted.split("."):
        current = getattr(current, "json_output" if part == "json" else part)
    return current


@pytest.mark.parametrize("rule", sorted(SAFETY_RULES))
def test_every_rule_names_a_real_setting(rule: str) -> None:
    _read_attribute(NoxConfig.model_validate(RAW_DEFAULTS), rule)


def test_every_strict_value_validates() -> None:
    floors = floors_for_unreadable(RAW_DEFAULTS)
    NoxConfig.model_validate(apply_floors(RAW_DEFAULTS, floors))
    # Also with nothing from the layers below to build on.
    for rule, apply in SAFETY_RULES.items():
        single = {rule: apply(MISSING, MISSING)}
        NoxConfig.model_validate(apply_floors(RAW_DEFAULTS, single))
    assert set(DENY_LISTS) <= set(SAFETY_RULES)


def test_a_layer_nothing_can_be_attributed_to_is_left_out_whole_and_strictly() -> None:
    def refuse_any_layer(candidate: dict[str, Any]) -> None:
        if "marker" in candidate:
            NoxConfig.model_validate({"no_such_section": 1})

    repair = repair_layer(
        RAW_DEFAULTS, {"marker": 1, "privacy": {"mode": "private"}}, refuse_any_layer
    )
    assert repair.dropped
    assert repair.data == {}
    assert repair.floors["privacy.mode"] == "offline"


# ---- versions and migrations ---------------------------------------------------------------------


def test_a_file_from_a_newer_nox_still_applies(tmp_path: Path) -> None:
    config = load(tmp_path, {"schema_version": 7, "ipc": {"port": 8123}, "brand_new": 1})
    assert config.ipc.port == 8123
    assert "version 7" in config.warnings[0].message


@pytest.mark.parametrize("bad", ["two", 0, True, 1.5])
def test_a_nonsense_version_costs_only_itself(tmp_path: Path, bad: object) -> None:
    config = load(tmp_path, {"schema_version": bad, "ipc": {"port": 8123}})
    assert config.ipc.port == 8123


def test_migrations_run_in_order_from_the_files_version() -> None:
    def rename(data: MutableMapping[str, Any]) -> None:
        if "old_name" in data:
            data["new_name"] = data.pop("old_name")

    def double(data: MutableMapping[str, Any]) -> None:
        data["new_name"] *= 2

    data: dict[str, Any] = {"old_name": 21}
    result = migrate_layer(data, migrations={1: rename, 2: double}, current=3)
    assert data == {"new_name": 42, "schema_version": 3}
    assert (result.found, result.migrated, result.problem) == (1, True, "")

    data = {"schema_version": 2, "old_name": 5, "new_name": 4}
    migrate_layer(data, migrations={1: rename, 2: double}, current=3)
    assert data == {"schema_version": 3, "old_name": 5, "new_name": 8}


def test_there_is_a_step_for_every_older_version() -> None:
    assert sorted(migrations.CONFIG_MIGRATIONS) == list(range(1, migrations.CONFIG_SCHEMA_VERSION))
    assert RAW_DEFAULTS["schema_version"] == migrations.CONFIG_SCHEMA_VERSION


def test_the_loader_migrates_in_memory_and_leaves_the_file_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def rename(data: MutableMapping[str, Any]) -> None:
        if "network" in data:
            data["ipc"] = data.pop("network")

    monkeypatch.setattr(migrations, "CONFIG_MIGRATIONS", {1: rename})
    monkeypatch.setattr(migrations, "CONFIG_SCHEMA_VERSION", 2)
    user = tmp_path / "user.yaml"
    user.write_text("network: {port: 8123}\n", encoding="utf-8")
    before = user.read_text(encoding="utf-8")
    config = load_config(DEFAULTS, user)
    assert config.ipc.port == 8123
    assert config.warnings == []
    assert user.read_text(encoding="utf-8") == before
