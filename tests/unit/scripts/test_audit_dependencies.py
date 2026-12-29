"""scripts/audit_dependencies.py: nothing pinned is left out of the audit (no network here)."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]


def audit() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "audit_dependencies", ROOT / "scripts" / "audit_dependencies.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_requirement_for_another_platform_is_audited_too() -> None:
    text = (
        "# header\n-e .\n"
        "alpha==1.0 ; sys_platform == 'never' \\\n    --hash=sha256:00\n    # via nox\n"
        "beta[extra]==2.0\n"
    )
    assert audit().requirement_pins(text) == {("alpha", "1.0"), ("beta", "2.0")}


@pytest.mark.parametrize("line", ["alpha>=1.0", "-r other.txt", "https://example.invalid/a.whl"])
def test_an_unpinned_requirement_fails(line: str) -> None:
    with pytest.raises(ValueError, match="not a pinned requirement"):
        audit().requirement_pins(line)


def test_a_package_from_outside_a_registry_fails() -> None:
    lock = '[[package]]\nname = "alpha"\nversion = "1"\nsource = { git = "x" }\n'
    with pytest.raises(ValueError, match="cannot be audited"):
        audit().lock_pins(lock)


def test_two_versions_of_one_package_are_both_audited() -> None:
    batches = audit().split_versions({("alpha", "1"), ("alpha", "2"), ("beta", "1")})
    assert batches == [["alpha==1", "beta==1"], ["alpha==2"]]


def test_a_finding_fails_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    module = audit()

    def fake_run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 1)

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    assert module.main() == 1
