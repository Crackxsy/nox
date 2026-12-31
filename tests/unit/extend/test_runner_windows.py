"""A proposal's tests in the real Windows AppContainer: they can use their throwaway copy and
nothing around it.

Skipped off Windows and where no AppContainer can be created. Nothing opens a window.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

from nox.core.config.extend import ExtendConfig
from nox.extend.runner import ProposalRunner
from nox.sandbox import Sandbox
from nox.sandbox.model import SCRATCH_PREFIX, Guarantees, Limits
from nox.sandbox.netguard import NetGuard

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows sandbox")

CMD = r"C:\Windows\System32\cmd.exe"


def _appcontainer() -> Sandbox:
    from nox.sandbox.windows import WindowsSandbox, appcontainer_available

    if not appcontainer_available():
        pytest.skip("AppContainer profile cannot be created here")

    class Contained(Sandbox):
        # On a machine without enforced loopback isolation the container is reported as not
        # strong, and the runner then tests nothing. These tests are about files and variables.
        def guarantees(self) -> Guarantees:
            return Guarantees("windows-appcontainer", True, True, True, True)

    return Contained(WindowsSandbox(prefer_appcontainer=True), guard=NetGuard())


def _checkout(folder: Path, script: str) -> Path:
    place = folder / "checkout"
    place.mkdir()

    def git(*arguments: str) -> None:
        subprocess.run(["git", "-C", str(place), *arguments], check=True, capture_output=True)

    git("init", "-q", "-b", "develop")
    (place / "README.md").write_text("from the checkout\n", encoding="utf-8")
    (place / "run.cmd").write_text(script, encoding="utf-8")
    git("add", "-A")
    git("-c", "user.name=Test", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "one")
    return place


async def test_the_tests_see_the_copy_and_nothing_of_the_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MY_TEST_SECRET", "made-up-value")
    outside = tmp_path / "outside.txt"
    original = tmp_path / "checkout" / "README.md"
    script = (
        "@echo off\n"
        "type README.md\n"
        "echo secret=[%MY_TEST_SECRET%]\n"
        "echo cache> cache.txt\n"
        "type cache.txt\n"
        f'echo x> "{outside}"\n'
        f'echo y>> "{original}"\n'
        "exit /b 0\n"
    )
    checkout = _checkout(tmp_path, script)
    box = _appcontainer()
    config = ExtendConfig(test_command=[CMD, "/c", "run.cmd"], test_timeout_s=60)
    engine = ProposalRunner(
        lambda: config, call_tool=_no_call, tool_known=lambda _n: True, sandbox=lambda: box
    )

    report, passed = await engine._tests(config, checkout)

    assert passed, report
    assert "from the checkout" in report
    assert "secret=[%MY_TEST_SECRET%]" in report or "secret=[]" in report
    assert "made-up-value" not in report
    assert "cache" in report
    assert not outside.exists()
    assert original.read_text(encoding="utf-8") == "from the checkout\n"


async def _no_call(_name: str, _arguments: dict[str, Any]) -> Any:
    raise AssertionError("no coding session here")


@pytest.mark.parametrize("prefix", ["nox-other-", SCRATCH_PREFIX])
async def test_only_a_scratch_folder_is_opened_to_the_container(prefix: str) -> None:
    """A `cwd` the caller owns keeps the rights it has."""
    box = _appcontainer()
    with tempfile.TemporaryDirectory(prefix=prefix) as folder:
        (Path(folder) / "file.txt").write_text("content\n", encoding="utf-8")

        result = await box.run(
            [CMD, "/c", "type", "file.txt"], cwd=folder, limits=Limits(timeout_s=30)
        )

        assert ("content" in result.stdout) is (prefix == SCRATCH_PREFIX), (
            result.stdout,
            result.stderr,
            os.listdir(folder),
        )
