"""An expired release key stays expired when this computer's clock is set back."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from nox.release.verify import ReleaseVerificationError, verify_release
from tests.unit.node.support_update import Key, signed_release, updater
from tests.unit.release.test_release_train import _installer_manifest_check

EARLY = dt.datetime(2026, 10, 20, tzinfo=dt.UTC)
SEEN = dt.datetime(2026, 11, 10, tzinfo=dt.UTC)


def _files(key: Key, version: str, created: dt.datetime) -> tuple[bytes, bytes]:
    files = signed_release(key, version, created=created).files
    return (
        files["latest/download/release-manifest.json"],
        files["latest/download/release-manifest.json.sig"],
    )


def test_a_manifest_dated_after_its_key_expired_is_refused() -> None:
    old = Key(not_after="2026-10-31")
    manifest, signature = _files(old, "0.5.1", SEEN)
    with pytest.raises(ReleaseVerificationError) as refused:
        verify_release(manifest, signature, trusted_keys=[old.trusted], today=EARLY.date())
    assert refused.value.code == "expired_key"


def test_a_manifest_of_the_keys_last_day_is_accepted() -> None:
    key = Key(not_after="2026-10-20")
    manifest, signature = _files(key, "0.5.1", EARLY.replace(hour=23))
    verify_release(manifest, signature, trusted_keys=[key.trusted], today=EARLY.date())


@pytest.mark.parametrize("made", [EARLY, SEEN])
def test_a_node_with_its_clock_set_back_refuses_the_expired_key(
    tmp_path: Path, made: dt.datetime
) -> None:
    """The node saw newer release information: the old key can date its manifest neither before
    it (a replay) nor after it (ahead of the clock that was set back)."""
    old, new = Key(not_after="2026-10-31"), Key()
    newer = signed_release(new, "0.5.0", created=SEEN)
    assert updater(tmp_path, newer, [old, new], now=SEEN).check().status == "up_to_date"
    forged = signed_release(old, "0.5.1", created=made)
    assert updater(tmp_path, forged, [old, new], now=EARLY).check().status == "refused"


@pytest.mark.parametrize(("until", "accepted"), [("2026-11-10", True), ("2026-10-31", False)])
def test_the_linux_installer_reads_the_date_the_same_way(
    tmp_path: Path, until: str, accepted: bool
) -> None:
    """`release_check signature` leaves the key's last day for `release_check manifest`."""
    manifest, _ = _files(Key(), "0.5.1", SEEN)
    (tmp_path / ".key.until").write_text(until, encoding="ascii")
    code, output = _installer_manifest_check(tmp_path, manifest, "v0.5.1", "-")
    assert (code == 0) is accepted, output
    assert accepted or output == "expired_key"
