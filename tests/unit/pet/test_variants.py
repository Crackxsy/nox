"""The pet variants the configuration offers, held against the art that actually ships.

`pet.variant` is a closed list so the dashboard can offer it as a choice instead of a text box
nobody knows what to type into. A closed list in Python next to a folder of art in the UI is two
sources of truth, and the failure modes are both silent: a creature drawn, rigged and shipped that
no setting can select, or a setting that selects a creature whose art was never added. Either one
is caught here.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from nox.core.config.assistant import PET_VARIANTS, PetConfig

PUBLIC_DIR = Path(__file__).resolve().parents[3] / "ui" / "pet" / "public"
VARIANTS_DIR = PUBLIC_DIR / "variants"
MODELS_DIR = PUBLIC_DIR / "models"
#: Art that exists for development and must not be offered to a user.
NOT_FOR_USERS = {"placeholder"}


def _shipped() -> set[str]:
    return {
        path.name
        for path in VARIANTS_DIR.iterdir()
        if (path / "rig.json").exists() and path.name not in NOT_FOR_USERS
    }


def test_every_rigged_creature_can_be_selected() -> None:
    offered = {
        value.removeprefix("sprite:") for value in PET_VARIANTS if value.startswith("sprite:")
    }
    assert _shipped() - offered == set(), "rigged art that no setting can select"


def test_every_offered_creature_has_its_art() -> None:
    for value in PET_VARIANTS:
        if not value.startswith("sprite:"):
            continue
        folder = VARIANTS_DIR / value.removeprefix("sprite:")
        assert (folder / "rig.json").exists(), f"{value} is offered but has no rig"
        assert (folder / "sprites.json").exists(), f"{value} has no still-frame fallback"


def test_the_default_is_offered() -> None:
    assert PetConfig().variant in PET_VARIANTS


def test_a_new_install_gets_the_3d_figure_and_its_model_ships() -> None:
    assert PetConfig().variant == "funzel"
    folder = MODELS_DIR / "funzel"
    gltf = json.loads((folder / "funzel.gltf").read_text(encoding="utf-8"))
    (buffer,) = gltf["buffers"]
    assert (folder / buffer["uri"]).stat().st_size == buffer["byteLength"]
    # no embedded pictures: nothing in the model that a text check cannot read
    assert "images" not in gltf


@pytest.mark.parametrize("value", ["sprite:does-not-exist", "Fox", ""])
def test_an_unknown_variant_falls_back_instead_of_refusing_to_start(value: str) -> None:
    # A configuration written before the list was closed must still load.
    assert PetConfig(variant=value).variant == "neutral"
