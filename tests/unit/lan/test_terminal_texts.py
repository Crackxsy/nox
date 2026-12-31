"""What `nox pair` says when network access is off: where to switch it on without a file."""

from __future__ import annotations

import pytest

from nox.ipc.errors import ERR_UNAVAILABLE, IpcError
from nox.lan.terminal import MESSAGES, _explain


@pytest.mark.parametrize(
    ("language", "setting"),
    [
        ("de", "Andere Geräte im Heimnetz dürfen Nox öffnen"),
        ("en", "Other devices in the home network may open Nox"),
    ],
)
def test_network_off_points_to_the_settings_switch(language: str, setting: str) -> None:
    assert setting in MESSAGES[language]["off"].replace("\n", " ")


@pytest.mark.parametrize("language", ["de", "en"])
@pytest.mark.parametrize(
    ("reason", "named"),
    [("paused", "nox pair"), ("home_network", "Router"), ("router_unknown", "PPPoE")],
)
def test_a_home_network_refusal_is_said_in_the_persons_language(
    language: str, reason: str, named: str
) -> None:
    error = IpcError(ERR_UNAVAILABLE, "words of the core", details={"reason": reason})
    said = _explain(error, MESSAGES[language])
    assert "words of the core" not in said
    assert named.lower() in said.lower()
