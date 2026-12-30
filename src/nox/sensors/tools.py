"""`sensors.status.read` tool (Tool Model `system_info` surface): a read-only snapshot of the latest
sample from each running sensor, and what Nox can perceive right now (privacy mode, zone,
microphone, camera, screen, window titles). `risk=READ`, `local=True`, no side effects - stays
available in PRIVATE/OFFLINE and safe mode like `state.read`/`health.read`.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from nox.core.state import PrivacyMode
from nox.security.model import Risk
from nox.security.privacy import PrivacyService
from nox.sensors.history import SensorHistoryStore
from nox.tools.registry import ToolSpec


class SensorsStatusReadInput(BaseModel):
    sensor: str = ""  # empty = every sensor's latest sample


def _perceiving(privacy: PrivacyService) -> dict[str, Any]:
    zone = privacy.active_zone
    mode = privacy.mode
    return {
        "privacy_mode": mode.value,
        "privacy_zone": zone,
        "microphone": privacy.allows_capture("microphone"),
        "camera": privacy.allows_capture("camera"),
        "screen": privacy.allows_capture("screen"),
        "window_titles_kept": zone is None
        and mode not in (PrivacyMode.PRIVATE, PrivacyMode.OFFLINE),
    }


def make_sensors_status_read_tool(
    history: SensorHistoryStore, privacy: PrivacyService | None = None
) -> ToolSpec:
    async def handler(arguments: dict[str, Any]) -> dict[str, Any]:
        sensor = str(arguments.get("sensor") or "")
        result: dict[str, Any] = {
            "sensors": {sensor: history.latest(sensor)} if sensor else history.snapshot()
        }
        if privacy is not None:
            result["perceiving"] = _perceiving(privacy)
        return result

    return ToolSpec(
        name="sensors.status.read",
        description="Latest sample from one PC-awareness sensor (or all of them): rates/levels/"
        "presence only, never window content. Also says what Nox perceives right now: privacy mode "
        "and zone, microphone, camera, screen.",
        input_model=SensorsStatusReadInput,
        risk=Risk.READ,
        side_effects=False,
        local=True,
        handler=handler,
        targets=lambda payload: str(payload.get("sensor") or ""),
    )
