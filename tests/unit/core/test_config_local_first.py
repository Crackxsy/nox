"""The old onboarding wrote Claude first without asking about the order: exactly that is moved to
the local model first. An order the person set themself stays."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from nox.core.config.loader import load_config
from nox.settings.layers import write_user_config

DEFAULTS = Path(__file__).resolve().parents[3] / "config" / "defaults.yaml"
CLAUDE_FIRST = ["claude_code", "ollama", "rules"]
LOCAL_FIRST = ["ollama", "claude_code", "rules"]


def wizard_wrote(chain: list[str] = CLAUDE_FIRST) -> dict[str, Any]:
    return {
        "ai": {
            "router": {"default_reasoner": "claude_code", "fallback_chain": list(chain)},
            "providers": {"claude_code": {"enabled": True}},
        }
    }


def chain_of(user: Path) -> list[str]:
    return list(load_config(DEFAULTS, user).ai.router.fallback_chain)


def user_file(tmp_path: Path, data: dict[str, Any]) -> Path:
    user = tmp_path / "user.yaml"
    user.write_text(yaml.safe_dump(data), encoding="utf-8")
    return user


def test_the_wizards_order_becomes_local_first(tmp_path: Path) -> None:
    user = user_file(tmp_path, wizard_wrote())
    before = user.read_text("utf-8")

    assert chain_of(user) == LOCAL_FIRST
    assert user.read_text("utf-8") == before  # loading rewrites nothing


@pytest.mark.parametrize(
    ("data", "kept"),
    [
        # Set on the settings page or by hand: only the order, not the wizard's three together.
        ({"ai": {"router": {"fallback_chain": CLAUDE_FIRST}}}, CLAUDE_FIRST),
        (wizard_wrote(["claude_code", "rules", "ollama"]), ["claude_code", "rules", "ollama"]),
        (wizard_wrote(["claude_code", "rules"]), ["claude_code", "rules"]),
    ],
    ids=["own choice", "another order", "another chain"],
)
def test_an_order_of_ones_own_stays(tmp_path: Path, data: dict[str, Any], kept: list[str]) -> None:
    assert chain_of(user_file(tmp_path, data)) == kept


def test_saving_a_setting_keeps_the_move_and_a_later_choice(tmp_path: Path) -> None:
    user = user_file(tmp_path, wizard_wrote())

    write_user_config(user, {"identity": {"name": "Nox"}})
    assert yaml.safe_load(user.read_text("utf-8"))["ai"]["router"]["fallback_chain"] == LOCAL_FIRST

    write_user_config(user, {"ai": {"router": {"fallback_chain": CLAUDE_FIRST}}})
    assert chain_of(user) == CLAUDE_FIRST  # chosen after the move: it stays
