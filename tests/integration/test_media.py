"""A spoken playback command through a real core: tool, permission engine, fast path.

The player is the dry run every test gets (`NOX_MEDIA_DRY_RUN`, tests/conftest.py).
"""

from __future__ import annotations

import sys
from typing import Any

import pytest

from tests.integration.test_capabilities import core

__all__ = ["core"]


@pytest.mark.skipif(sys.platform != "win32", reason="the core's media tools exist on Windows only")
async def test_next_track_and_now_playing_need_no_model(core: Any) -> None:
    turn = await core.orchestrator.handle_text("Nächstes Lied", language="de", speak=False)
    assert (turn.fast_path, turn.response) == ("music", "Nächster Titel.")

    turn = await core.orchestrator.handle_text("What's playing?", language="en", speak=False)
    assert (turn.fast_path, turn.response) == ("music", "Nothing is playing right now.")
