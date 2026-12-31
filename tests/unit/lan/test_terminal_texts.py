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


_ISSUED = {
    "url": "https://192.0.2.10:47843/dashboard/#pair=ABCDEFGH",
    "expires_at": "2026-01-01T12:00:00+00:00",
    "code": "ABCDEFGH",
    "fingerprint": "AA:BB",
}


def _several(monkeypatch: pytest.MonkeyPatch, events: list[str]) -> None:
    """A core that wants the PIN, then a yes for two networks, then issues the code."""
    answers: list[Any] = [
        IpcError(ERR_PERMISSION, "pin", details={}),
        IpcError(
            ERR_UNAVAILABLE,
            "core words",
            details={"reason": "several_networks", "networks": "set-1"},
        ),
        _ISSUED,
    ]

    async def request(
        _runtime: Path, _name: str, pin: str | None, _text: Any, *_a: Any, **kw: Any
    ) -> Any:
        events.append(f"ask pin={pin} confirmed={kw.get('confirmed_networks', '')}")
        answer = answers.pop(0)
        if isinstance(answer, IpcError):
            raise answer
        return answer

    monkeypatch.setattr(terminal, "_request", request)


@pytest.mark.parametrize(
    ("language", "home", "yes"), [("de", "Zuhause", "J"), ("en", "home", " yes ")]
)
def test_nox_pair_saves_several_networks_only_after_a_yes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, language: str, home: str, yes: str
) -> None:
    events: list[str] = []
    _several(monkeypatch, events)

    def ask(question: str) -> str:
        events.append(question)
        return yes

    terminal.pair_in_terminal(
        tmp_path, ask_pin=lambda _p: "246810", ask=ask, language=language, say=events.append
    )

    assert events[:2] == ["ask pin=None confirmed=", "ask pin=246810 confirmed="]
    assert home.lower() in events[2].lower() and "core words" not in events[2]
    assert "N]" in events[3]  # the question, with no as the default
    assert events[4] == "ask pin=246810 confirmed=set-1"
    assert "ABCD EFGH" in events[5]


def _closed_stdin(_question: str) -> str:
    raise EOFError


@pytest.mark.parametrize("answer", ["", "n", "nein", "maybe", None])
def test_nox_pair_saves_nothing_without_a_yes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answer: str | None
) -> None:
    events: list[str] = []
    _several(monkeypatch, events)
    ask = _closed_stdin if answer is None else (lambda _q: answer)

    with pytest.raises(terminal.PairingError, match="trennen"):
        terminal.pair_in_terminal(tmp_path, ask_pin=lambda _p: "246810", ask=ask, say=events.append)

    assert not any("confirmed=set-1" in e for e in events)


def test_nox_pair_without_a_terminal_refuses_several_networks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    events: list[str] = []
    _several(monkeypatch, events)
    monkeypatch.setattr(terminal, "interactive_terminal", lambda: False)
    monkeypatch.setattr("builtins.input", lambda _q="": pytest.fail("nobody is there to ask"))

    with pytest.raises(terminal.PairingError, match="(?i)disconnect"):
        terminal.pair_in_terminal(
            tmp_path, ask_pin=lambda _p: "246810", language="en", say=events.append
        )
    assert not any("confirmed=set-1" in e for e in events)
