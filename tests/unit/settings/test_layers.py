"""`user.yaml` is written round-trip (#22): a hand-edited file survives a `config.set`.

The point of these tests is what a person opening `user.yaml` afterwards sees: their comments,
their key order, their quoting and every key Nox does not know about, all still there - and only
the one value they changed in the dashboard actually changed.
"""

from __future__ import annotations

import sys
from collections.abc import MutableMapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
import yaml

from nox.core.config import NoxConfig, migrations, read_yaml_layer
from nox.settings import layers
from nox.settings.layers import (
    KEPT_COPIES,
    UserConfigError,
    load_existing_user_layer,
    write_user_config,
)

COMMENTED_USER_CONFIG = """\
# my own notes about this file
identity:
  # the name I picked
  name: "Nox"
  ui_language: de     # de, because I am German
experimental_thing:   # not a key Nox knows
  keep: me
stream:
  twitch:
    channel: mychannel
# last line of the file
"""


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_a_config_set_keeps_comments_unknown_keys_and_changes_one_value(user_config: Path) -> None:
    write(user_config, COMMENTED_USER_CONFIG)

    write_user_config(user_config, {"identity": {"name": "Luna"}})

    text = read(user_config)
    assert "# my own notes about this file" in text
    assert "# the name I picked" in text
    assert "# de, because I am German" in text
    assert "# not a key Nox knows" in text
    assert "# last line of the file" in text
    # The written value changed, the quoting style of the line it lives on did not.
    assert 'name: "Luna"' in text
    assert '"Nox"' not in text

    data = load_existing_user_layer(user_config)
    assert data["identity"] == {"name": "Luna", "ui_language": "de"}
    assert data["experimental_thing"] == {"keep": "me"}
    assert data["stream"]["twitch"]["channel"] == "mychannel"


def test_key_order_is_the_users_order_not_an_alphabetical_one(user_config: Path) -> None:
    write(user_config, COMMENTED_USER_CONFIG)

    write_user_config(user_config, {"identity": {"ui_language": "en"}})

    lines = [line for line in read(user_config).splitlines() if line and not line.startswith("#")]
    assert lines[0] == "identity:"
    assert [line for line in lines if line.startswith("experimental_thing")] == [
        "experimental_thing:   # not a key Nox knows"
    ]
    assert lines.index("stream:") > lines.index("experimental_thing:   # not a key Nox knows")


def test_the_file_stays_readable_for_the_plain_safe_load_loader(user_config: Path) -> None:
    write(user_config, COMMENTED_USER_CONFIG)

    write_user_config(user_config, {"identity": {"name": "Luna"}})

    # Every other reader in the code base uses `yaml.safe_load` (`nox.core.config`), so what the
    # round-trip writer emits has to be plain YAML, not a ruamel-only dialect.
    loaded = yaml.safe_load(read(user_config))
    assert loaded["identity"]["name"] == "Luna"
    assert read_yaml_layer(user_config)["identity"]["name"] == "Luna"


def test_a_missing_file_is_created_with_the_header(user_config: Path) -> None:
    assert not user_config.exists()

    write_user_config(user_config, {"identity": {"name": "Nox"}})

    text = read(user_config)
    assert text.startswith("# Nox user configuration")
    assert yaml.safe_load(text) == {"schema_version": 2, "identity": {"name": "Nox"}}


def test_an_empty_file_is_filled_without_losing_its_own_comments(user_config: Path) -> None:
    write(user_config, "# I emptied this file on purpose\n")

    write_user_config(user_config, {"identity": {"name": "Nox"}})

    text = read(user_config)
    assert "# I emptied this file on purpose" in text
    assert yaml.safe_load(text) == {"schema_version": 2, "identity": {"name": "Nox"}}


def test_the_header_is_written_once_no_matter_how_often_the_file_is_written(
    user_config: Path,
) -> None:
    write_user_config(user_config, {"identity": {"name": "Nox"}})
    write_user_config(user_config, {"identity": {"ui_language": "en"}})
    write_user_config(user_config, {"pet": {"variant": "neutral"}})

    assert read(user_config).count("# Nox user configuration") == 1


def test_invalid_yaml_is_a_clear_error_and_the_file_is_left_untouched(user_config: Path) -> None:
    broken = "identity:\n  name: [unclosed\n"
    write(user_config, broken)

    with pytest.raises(UserConfigError) as excinfo:
        write_user_config(user_config, {"identity": {"name": "Luna"}})

    assert str(user_config) in str(excinfo.value)
    assert read(user_config) == broken


def test_reading_an_invalid_file_raises_instead_of_reporting_an_empty_layer(
    user_config: Path,
) -> None:
    # `config.set` merges its patch into whatever this returns. Answering "{}" for a file that
    # merely failed to parse would quietly drop everything the user had in it on the next write.
    write(user_config, "identity: [unclosed\n")

    with pytest.raises(UserConfigError):
        load_existing_user_layer(user_config)


def test_lists_and_nested_maps_survive_a_write(user_config: Path) -> None:
    write(
        user_config,
        "plugins:\n"
        "  enabled:\n"
        "    - twitch     # the stream bot\n"
        "    - obs\n"
        "ai:\n"
        "  router:\n"
        "    fallback_chain: [claude_code, ollama, rules]\n",
    )

    write_user_config(user_config, {"plugins": {"enabled": ["twitch"]}})

    text = read(user_config)
    assert "fallback_chain: [claude_code, ollama, rules]" in text  # flow style kept
    data = load_existing_user_layer(user_config)
    assert data["plugins"]["enabled"] == ["twitch"]
    assert data["ai"]["router"]["fallback_chain"] == ["claude_code", "ollama", "rules"]


def test_what_was_written_still_validates_as_a_user_layer(
    user_config: Path, defaults_path: Path
) -> None:
    write(user_config, COMMENTED_USER_CONFIG)

    write_user_config(user_config, {"stream": {"twitch": {"channel": "otherchannel"}}})

    merged = {**read_yaml_layer(defaults_path)}
    user = load_existing_user_layer(user_config)
    merged["identity"] = {**merged["identity"], **user["identity"]}
    merged["stream"]["twitch"] = {**merged["stream"]["twitch"], **user["stream"]["twitch"]}
    config = NoxConfig.model_validate(merged)
    assert config.stream.twitch.channel == "otherchannel"


# ---- the copy before every change ----------------------------------------------------------------


def copies(user_config: Path) -> list[Path]:
    folder = user_config.parent / "config-backups"
    return sorted(folder.iterdir()) if folder.is_dir() else []


def test_the_file_is_copied_before_it_is_changed(user_config: Path) -> None:
    write(user_config, COMMENTED_USER_CONFIG)

    write_user_config(user_config, {"identity": {"name": "Luna"}})

    [copy] = copies(user_config)
    assert read(copy) == COMMENTED_USER_CONFIG


def test_a_new_file_and_an_unchanged_file_need_no_copy(user_config: Path) -> None:
    write_user_config(user_config, {"identity": {"name": "Nox"}})
    write_user_config(user_config, {"identity": {"name": "Nox"}})
    assert copies(user_config) == []


def test_only_the_newest_copies_are_kept_and_foreign_files_are_left(user_config: Path) -> None:
    write_user_config(user_config, {"identity": {"name": "n0"}})
    folder = user_config.parent / "config-backups"
    folder.mkdir()
    (folder / "my-own-notes.yaml").write_text("mine", encoding="utf-8")
    for number in range(1, KEPT_COPIES + 4):
        write_user_config(user_config, {"identity": {"name": f"n{number}"}})
    names = [path.name for path in copies(user_config)]
    assert "my-own-notes.yaml" in names
    assert len(names) == KEPT_COPIES + 1
    # The newest copy holds what the file said just before the last write.
    newest = max(p for p in copies(user_config) if p.name.startswith("user-"))
    assert f"name: n{KEPT_COPIES + 2}\n" in read(newest)


def test_without_a_copy_nothing_is_written(
    user_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(user_config, COMMENTED_USER_CONFIG)

    def full(*_args: object, **_kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(layers.shutil, "copy2", full)
    with pytest.raises(OSError):
        write_user_config(user_config, {"identity": {"name": "Luna"}})
    assert read(user_config) == COMMENTED_USER_CONFIG


def test_an_interrupted_write_leaves_the_old_file(
    user_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(user_config, COMMENTED_USER_CONFIG)

    def cut(*_args: object, **_kwargs: object) -> None:
        raise OSError("power cut")

    monkeypatch.setattr(layers.os, "replace", cut)
    with pytest.raises(OSError):
        write_user_config(user_config, {"identity": {"name": "Luna"}})
    assert read(user_config) == COMMENTED_USER_CONFIG
    assert [p.name for p in user_config.parent.iterdir() if ".tmp-" in p.name] == []


@pytest.mark.skipif(sys.platform == "win32", reason="no POSIX file modes")
def test_an_owner_only_file_stays_owner_only(user_config: Path) -> None:
    write(user_config, COMMENTED_USER_CONFIG)
    user_config.chmod(0o600)
    write_user_config(user_config, {"identity": {"name": "Luna"}})
    assert user_config.stat().st_mode & 0o777 == 0o600
    assert copies(user_config)[0].stat().st_mode & 0o777 == 0o600


def test_an_older_file_is_migrated_when_it_is_saved(
    user_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def rename(data: MutableMapping[str, Any]) -> None:
        if "network" in data:
            data["ipc"] = data.pop("network")

    monkeypatch.setattr(migrations, "CONFIG_MIGRATIONS", {1: rename})
    monkeypatch.setattr(migrations, "CONFIG_SCHEMA_VERSION", 2)
    write(user_config, "# mine\nnetwork:\n  port: 8123\n")

    write_user_config(user_config, {"identity": {"name": "Luna"}})

    data = load_existing_user_layer(user_config)
    assert data == {"ipc": {"port": 8123}, "identity": {"name": "Luna"}, "schema_version": 2}
    assert "network:" in read(copies(user_config)[0])


def test_writes_from_several_threads_all_survive(tmp_path: Path) -> None:
    """`write_user_config` reads, merges and replaces; two of them at once must not lose one."""
    path = tmp_path / "user.yaml"
    keys = [f"key{index}" for index in range(24)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda key: write_user_config(path, {key: 1}), keys))

    assert set(keys) <= set(load_existing_user_layer(path))
    assert not list(tmp_path.glob("*.tmp*"))
