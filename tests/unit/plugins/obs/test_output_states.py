"""`output_running`: which OBS output states mean running, over, or nothing new. Every state is a
literal row: OBS sends `outputActive: false` with STARTING, STOPPING, RECONNECTING and PAUSED too,
so reading that flag alone ends a broadcast that is only reconnecting."""

from __future__ import annotations

from typing import Any

import pytest
from nox_plugin_obs.plugin import output_running


@pytest.mark.parametrize(
    ("state", "active", "expected"),
    [
        ("OBS_WEBSOCKET_OUTPUT_STARTED", True, True),
        ("OBS_WEBSOCKET_OUTPUT_RECONNECTED", True, True),
        ("OBS_WEBSOCKET_OUTPUT_RESUMED", True, True),
        ("OBS_WEBSOCKET_OUTPUT_STOPPED", False, False),
        ("OBS_WEBSOCKET_OUTPUT_STARTING", False, None),
        ("OBS_WEBSOCKET_OUTPUT_STOPPING", False, None),
        ("OBS_WEBSOCKET_OUTPUT_RECONNECTING", False, None),
        ("OBS_WEBSOCKET_OUTPUT_PAUSED", False, None),
        ("OBS_WEBSOCKET_OUTPUT_UNKNOWN", False, None),
    ],
)
def test_each_output_state_says_running_over_or_nothing(
    state: str, active: bool, expected: bool | None
) -> None:
    assert output_running({"outputState": state, "outputActive": active}) is expected


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({"outputActive": True}, True),
        ({"outputActive": False}, False),
        ({"outputActive": True, "outputState": ""}, True),
        ({"outputActive": True, "outputState": None}, True),
        ({}, False),
    ],
)
def test_an_event_without_a_state_is_read_by_its_flag(data: dict[str, Any], expected: bool) -> None:
    assert output_running(data) is expected
