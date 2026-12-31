"""`config.get` shows the capture switches as they are in force: the kept privacy choice (or the
strictest state for an unreadable one) overrides the configuration file."""

from __future__ import annotations

from pathlib import Path

from nox.core.config import NoxConfig
from nox.settings.editor import ConfigEditor


def test_the_switches_show_the_value_in_force(tmp_path: Path) -> None:
    config = NoxConfig()
    assert config.privacy.capture.microphone is True
    editor = ConfigEditor(
        config=config,
        defaults_path=tmp_path / "defaults.yaml",
        user_config_path=tmp_path / "user.yaml",
        capture_in_force=lambda: {"microphone": False, "camera": False, "screen": False},
    )

    values = editor.snapshot()["values"]

    assert values["privacy.capture.microphone"] is False
    assert values["privacy.capture.screen"] is False
