"""A coding session runs on the subscription only, and reports how much it sent and got back."""

from __future__ import annotations

from pathlib import Path

import pytest
from nox_plugin_coding.session import SessionRunner, SessionUnavailableError


async def test_a_session_counts_what_it_sent_and_got(
    tmp_path: Path, fake_cli_command: list[str]
) -> None:
    runner = SessionRunner(command_override=fake_cli_command)

    record = await runner.start(workspace=str(tmp_path), prompt="Tu etwas")

    assert record.chars_in == len("Tu etwas") and record.model == "fake-model"


async def test_no_session_starts_on_a_paid_login(
    tmp_path: Path, fake_cli_command: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CLI_AUTH_METHOD", "console")
    runner = SessionRunner(command_override=fake_cli_command)
    started: list[str] = []

    with pytest.raises(SessionUnavailableError, match="paid login blocked"):
        await runner.start(
            workspace=str(tmp_path), prompt="x", on_started=lambda r: started.append(r.session_id)
        )
    assert started == []
