"""The CLI's error output is drained all the way and its end is what is kept."""

from __future__ import annotations

import os

import pytest
from nox_plugin_coding import create

from .conftest import FakeClient, make_api

pytestmark = pytest.mark.timeout(60)


async def test_a_mebibyte_of_stderr_neither_blocks_nor_hides_the_end(
    fake_client: FakeClient, fake_cli_command: list[str], tmp_path
) -> None:
    api = make_api(fake_client, filesystem_roots=[str(tmp_path)], session_timeout_s=30)
    plugin = create(api)
    plugin.runner._command_override = fake_cli_command
    plugin.runner._env = {**os.environ, "FAKE_CLI_MODE": "noisy"}
    await plugin.start()
    try:
        result = await api.tools.call(
            "coding.session.start", {"target": str(tmp_path), "prompt": "add a line"}
        )
        assert result["outcome"] == "ended"
        record = plugin.runner.sessions[result["session_id"]]
        assert record.stderr_tail.endswith("LAST LINE OF STDERR")
        assert len(record.stderr_tail) <= 16 * 1024
    finally:
        await plugin.stop()
