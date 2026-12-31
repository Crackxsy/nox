"""What `nox pair` says when network access is off: where to switch it on without a file."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from nox.ipc.errors import ERR_PERMISSION, ERR_UNAVAILABLE, IpcError
from nox.lan import terminal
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


@pytest.mark.parametrize(("language", "home"), [("de", "Zuhause"), ("en", "home")])
def test_nox_pair_says_that_several_networks_become_home_before_they_do(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, language: str, home: str
) -> None:
    events: list[str] = []
    answers: list[Any] = [
        IpcError(ERR_PERMISSION, "pin", details={}),
        IpcError(ERR_UNAVAILABLE, "core words", details={"reason": "several_networks"}),
        {
            "url": "https://192.0.2.10:47843/dashboard/#pair=ABCDEFGH",
            "expires_at": "2026-01-01T12:00:00+00:00",
            "code": "ABCDEFGH",
            "fingerprint": "AA:BB",
        },
    ]

    async def request(
        _runtime: Path, _name: str, pin: str | None, _text: Any, *_a: Any, **kw: Any
    ) -> Any:
        events.append(f"ask pin={pin} all={kw.get('all_networks', False)}")
        answer = answers.pop(0)
        if isinstance(answer, IpcError):
            raise answer
        return answer

    monkeypatch.setattr(terminal, "_request", request)
    pins: list[str] = []

    def ask_pin(_prompt: str) -> str:
        pins.append("asked")
        return "246810"

    terminal.pair_in_terminal(tmp_path, ask_pin=ask_pin, language=language, say=events.append)

    assert events[:2] == ["ask pin=None all=False", "ask pin=246810 all=False"]
    assert home.lower() in events[2].lower() and "core words" not in events[2]
    assert events[3] == "ask pin=246810 all=True"
    assert "ABCD EFGH" in events[4] and pins == ["asked"]
