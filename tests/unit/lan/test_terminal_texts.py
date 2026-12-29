"""What `nox pair` says when network access is off: where to switch it on without a file."""

from __future__ import annotations

import pytest

from nox.lan.terminal import MESSAGES


@pytest.mark.parametrize(
    ("language", "setting"),
    [
        ("de", "Andere Geräte im Heimnetz dürfen Nox öffnen"),
        ("en", "Other devices in the home network may open Nox"),
    ],
)
def test_network_off_points_to_the_settings_switch(language: str, setting: str) -> None:
    assert setting in MESSAGES[language]["off"].replace("\n", " ")
