"""Which points of the pet window are solid. Pure: the page reports the painted boxes
(`ui/pet/src/hitRegions.ts`), `nox.shell.pet_window` asks here where the pointer is."""

from __future__ import annotations

import json
import math
from collections.abc import Sequence

__all__ = ["HIT_SCRIPT", "Region", "parse_regions", "solid_at"]

#: As JSON text: PySide6 hands a JavaScript array back as an empty string.
HIT_SCRIPT = "JSON.stringify(window.__noxPetHit ? window.__noxPetHit() : null)"

Region = tuple[float, float, float, float]  # x, y, width, height in page pixels


def parse_regions(answer: object) -> list[Region] | None:
    """The page's answer as boxes, or None when it says nothing usable - the window is then
    solid everywhere, as it always was."""
    if isinstance(answer, str):
        try:
            answer = json.loads(answer)
        except ValueError:
            return None
    if not isinstance(answer, list) or not answer:
        return None
    regions: list[Region] = []
    for box in answer:
        if not (
            isinstance(box, list)
            and len(box) == 4
            and all(isinstance(v, int | float) and math.isfinite(v) for v in box)
        ):
            return None
        regions.append((float(box[0]), float(box[1]), float(box[2]), float(box[3])))
    return regions


def solid_at(x: float, y: float, regions: Sequence[Region], zoom: float) -> bool:
    """Whether the window point (x, y) lies on a painted box; `zoom` is the page's scale."""
    px, py = x / zoom, y / zoom
    return any(left <= px <= left + w and top <= py <= top + h for left, top, w, h in regions)
