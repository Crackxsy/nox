"""A boot that fails half way is taken down completely."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from nox.app import PROFILES_DIR, NoxCore
from tests.integration.test_walking_skeleton import _config


async def _port_is_free(port: int) -> bool:
    try:
        server = await asyncio.start_server(lambda _r, w: w.close(), "127.0.0.1", port)
    except OSError:
        return False
    server.close()
    await server.wait_closed()
    return True


@pytest.mark.parametrize(
    "step", ["_build_security", "_build_stream_services", "_install_extensions", "_start_plugins"]
)
async def test_stop_releases_what_a_failed_start_built(
    step: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _config(tmp_path)

    def explode(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(NoxCore, step, explode)
    core = NoxCore(cfg, voice=False, profiles_dir=PROFILES_DIR)
    with pytest.raises(RuntimeError, match="boom"):
        await asyncio.wait_for(core.start(), timeout=60)

    await asyncio.wait_for(core.stop(), timeout=30)

    assert core.stopped.is_set()
    assert core.db is not None
    with pytest.raises(Exception, match="closed"):
        core.db.fetch_all("SELECT 1")
    assert await _port_is_free(cfg.ipc.port)
    assert not [task for task in core._tasks if not task.done()]
    await core.stop()  # a second call does nothing


async def test_stopping_a_core_that_never_started_does_nothing(tmp_path: Path) -> None:
    core = NoxCore(_config(tmp_path), voice=False, profiles_dir=PROFILES_DIR)
    await core.stop()
    assert not core.stopped.is_set()
