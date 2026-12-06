"""Every documented way of installing Nox installs the speech extras the default voice needs."""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "path",
    [
        "scripts/setup.ps1",
        "scripts/install-linux.sh",
        "scripts/install-macos.sh",
        "README.md",
        "docs/GETTING_STARTED.md",
    ],
)
def test_voice_comes_with_the_default_voice_engine(path: str) -> None:
    text = (ROOT / path).read_text(encoding="utf-8")

    assert "voice-supertonic" in text
