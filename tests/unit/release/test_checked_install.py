"""The checked first install of the manuals, run for real with a throw-away key.

The very first download cannot vouch for itself: the manuals therefore carry one command that
checks the release signature against a key printed in the manual - not one that came with the
download - and starts the installer only when everything matches.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from nox.release.trusted_keys import TRUSTED_KEYS

ROOT = Path(__file__).parents[3]
MANUALS = ("docs/RASPBERRY_PI.md", "docs/RASPBERRY_PI.de.md", "docs/RELEASES.md")
MARKER = "<!-- checked-install -->"


def _block(manual: str) -> str:
    text = (ROOT / manual).read_text(encoding="utf-8")
    assert text.count(MARKER) == 1, f"{manual} has no checked install command"
    match = re.match(r"\s*```bash\n(.*?)^```$", text.split(MARKER, 1)[1], re.M | re.S)
    assert match is not None
    return match.group(1)


@pytest.mark.parametrize("manual", MANUALS)
def test_the_manual_checks_against_the_trusted_signing_key(manual: str) -> None:
    block = _block(manual)

    assert TRUSTED_KEYS[0].public_key in block
    assert TRUSTED_KEYS[0].key_id in (ROOT / manual).read_text(encoding="utf-8")
    # One command: a subshell that stops at the first failed check.
    assert block.startswith("(\n  set -eu\n") and block.endswith("\n)\n")
    assert block == _block(MANUALS[0]), "the manuals must carry the same command"


def _openssl_can_verify() -> bool:
    bash = shutil.which("bash")
    if bash is None:
        return False
    version = subprocess.run(  # noqa: S603 - fixed argv
        [bash, "-c", "openssl version"], capture_output=True, text=True, timeout=30, check=False
    ).stdout
    return version.startswith("OpenSSL 3")


def _raw_public(key: Ed25519PrivateKey) -> str:
    der = key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return base64.b64encode(der).decode("ascii")


def _release(folder: Path, key: Ed25519PrivateKey, script: bytes) -> None:
    folder.mkdir()
    (folder / "install-linux.sh").write_bytes(script)
    asset = {"name": "install-linux.sh", "sha256": hashlib.sha256(script).hexdigest()}
    manifest = json.dumps({"assets": [asset]}, indent=2).encode()
    (folder / "release-manifest.json").write_bytes(manifest)
    signature = base64.b64encode(key.sign(manifest)).decode("ascii")
    (folder / "release-manifest.json.sig").write_text(json.dumps({"signature": signature}))


def _run(tmp_path: Path, served: Path, public_key: str) -> subprocess.CompletedProcess[str]:
    """The documented command with `curl` copying from `served` and `sudo` only reporting."""
    block = _block(MANUALS[0]).replace(TRUSTED_KEYS[0].public_key, public_key)
    stand_ins = (
        f"curl() {{ cp '{served.as_posix()}'/* .; }}\n"
        'sudo() { echo "INSTALLER STARTED: $*"; }\n'
        f"python3() {{ '{Path(sys.executable).as_posix()}' \"$@\"; }}\n"
        f"mktemp() {{ mkdir '{(tmp_path / 'work').as_posix()}'; "
        f"echo '{(tmp_path / 'work').as_posix()}'; }}\n"
    )
    script = tmp_path / "run.sh"
    script.write_text(stand_ins + block, encoding="utf-8", newline="\n")
    return subprocess.run(  # noqa: S603 - fixed argv
        [str(shutil.which("bash")), script.as_posix()],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=60,
        check=False,
    )


needs_openssl = pytest.mark.skipif(not _openssl_can_verify(), reason="needs bash and openssl 3")


@needs_openssl
def test_a_genuine_release_starts_the_installer(tmp_path: Path) -> None:
    key = Ed25519PrivateKey.generate()
    _release(tmp_path / "served", key, b"echo genuine\n")

    result = _run(tmp_path, tmp_path / "served", _raw_public(key))

    assert result.returncode == 0, result.stderr
    assert "INSTALLER STARTED: bash install-linux.sh" in result.stdout


@needs_openssl
@pytest.mark.parametrize(
    "attack", ["changed_script", "changed_manifest", "foreign_key", "unsigned"]
)
def test_anything_else_never_starts_the_installer(tmp_path: Path, attack: str) -> None:
    key = Ed25519PrivateKey.generate()
    served = tmp_path / "served"
    _release(served, key, b"echo genuine\n")
    if attack == "changed_script":
        (served / "install-linux.sh").write_bytes(b"echo evil\n")
    elif attack == "changed_manifest":
        manifest = served / "release-manifest.json"
        manifest.write_bytes(manifest.read_bytes() + b"\n")
    elif attack == "unsigned":
        (served / "release-manifest.json.sig").unlink()
    trusted = Ed25519PrivateKey.generate() if attack == "foreign_key" else key

    result = _run(tmp_path, served, _raw_public(trusted))

    assert result.returncode != 0
    assert "INSTALLER STARTED" not in result.stdout
