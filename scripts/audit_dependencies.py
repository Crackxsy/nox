"""Check every pinned Python dependency for known vulnerabilities with pip-audit (needs network).

    python scripts/audit_dependencies.py

Audited are `uv.lock` (every package, of every extra and platform), `installer/requirements.lock`,
`scripts/signing-requirements.txt` and `scripts/uv-requirements.txt`. pip-audit on its own would
skip the packages whose environment marker does not match the machine it runs on, so the pins are
handed to it without
markers. Any known vulnerability fails the run, whatever its severity, and so does anything that
cannot be audited: a package from outside a registry or a requirement line that is not a pin.
The UI packages are checked with `npm audit` (.github/workflows/dependency-audit.yml).
"""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PIP_AUDIT = "pip-audit==2.10.1"
LOCK = "uv.lock"
REQUIREMENTS = (
    "installer/requirements.lock",
    "scripts/signing-requirements.txt",
    "scripts/uv-requirements.txt",
)

# Accepted advisories, one entry each: advisory id -> why it does not apply to Nox and what would
# end the exception. Nothing else is ignored.
EXCEPTIONS: dict[str, str] = {}

_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==([^\s;\\]+)")


def lock_pins(text: str) -> set[tuple[str, str]]:
    pins: set[tuple[str, str]] = set()
    for package in tomllib.loads(text)["package"]:
        source = package["source"]
        if "registry" in source:
            pins.add((package["name"], package["version"]))
        elif source not in ({"editable": "."}, {"virtual": "."}):
            raise ValueError(f"{package['name']}: not from a registry, cannot be audited")
    return pins


def requirement_pins(text: str) -> set[tuple[str, str]]:
    pins: set[tuple[str, str]] = set()
    for raw in text.splitlines():
        line = raw.strip()
        # "-e ." is the project itself; comments and hash lines are no requirement of their own.
        if not line or line.startswith(("#", "--hash=")) or line == "-e .":
            continue
        match = _PIN.match(line)
        if match is None:
            raise ValueError(f"not a pinned requirement: {line}")
        pins.add((match.group(1), match.group(2)))
    return pins


def split_versions(pins: set[tuple[str, str]]) -> list[list[str]]:
    """Requirement lists in which no name repeats (a lock may pin one package per platform)."""
    batches: list[dict[str, str]] = []
    for name, version in sorted(pins):
        batch = next((b for b in batches if name not in b), None)
        if batch is None:
            batch = {}
            batches.append(batch)
        batch[name] = version
    return [[f"{name}=={version}" for name, version in batch.items()] for batch in batches]


def main() -> int:
    pins = lock_pins((REPO / LOCK).read_text("utf-8"))
    for path in REQUIREMENTS:
        pins |= requirement_pins((REPO / path).read_text("utf-8"))
    if not pins:
        print("no pinned packages found", file=sys.stderr)
        return 1
    print(f"auditing {len(pins)} pinned packages", flush=True)
    ignored = [arg for advisory in EXCEPTIONS for arg in ("--ignore-vuln", advisory)]
    status = 0
    with tempfile.TemporaryDirectory() as folder:
        for index, lines in enumerate(split_versions(pins)):
            requirements = Path(folder) / f"pins-{index}.txt"
            requirements.write_text("\n".join(lines) + "\n", "utf-8")
            command = ["uvx", PIP_AUDIT, "--strict", "--no-deps", "--disable-pip"]
            command += ["-r", str(requirements), *ignored]
            status |= subprocess.run(command, check=False).returncode != 0
    return status


if __name__ == "__main__":
    raise SystemExit(main())
