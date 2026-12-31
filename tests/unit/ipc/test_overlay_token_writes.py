"""A failed or damaged credential file never changes more than what was written."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from nox.ipc import overlay_tokens
from nox.ipc.overlay_tokens import OverlayTokenStore
from nox.stream.overlay import OverlayService


def _fail(*_: object) -> None:
    raise OSError("disk full")


@pytest.mark.parametrize("change", ["adopt", "revoke", "revoke_label"])
def test_a_failed_write_leaves_the_access_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    store = OverlayTokenStore(tmp_path / "overlay_tokens.json")
    old, old_token = store.issue("obs")
    new, new_token = store.issue("obs-next")
    monkeypatch.setattr(overlay_tokens, "write_secret_file", _fail)
    calls = {
        "adopt": lambda: store.adopt(new.credential_id, "obs"),
        "revoke": lambda: store.revoke(old.credential_id),
        "revoke_label": lambda: store.revoke_label("obs"),
    }

    with pytest.raises(OSError, match="disk full"):
        calls[change]()

    assert store.verify(old_token) == old
    assert store.verify(new_token) == new


@pytest.mark.parametrize(
    "damaged",
    [
        "{not json",
        "[]",
        '{"credentials": 3}',
        '{"credentials": [{"id": "a", "label": "obs"}]}',
    ],
)
def test_an_unreadable_file_is_set_aside_before_it_is_written_over(
    tmp_path: Path, damaged: str
) -> None:
    path = tmp_path / "overlay_tokens.json"
    path.write_text(damaged, encoding="utf-8")
    store = OverlayTokenStore(path)

    _, token = store.issue("obs")
    store.issue("other")

    kept = list(tmp_path.glob("overlay_tokens.json.unreadable-*"))
    assert [p.read_text(encoding="utf-8") for p in kept] == [damaged]
    assert OverlayTokenStore(path).verify(token) is not None


def test_nothing_is_written_over_a_file_that_cannot_be_set_aside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "overlay_tokens.json"
    path.write_text("{not json", encoding="utf-8")
    store = OverlayTokenStore(path)
    monkeypatch.setattr(overlay_tokens.os, "replace", _fail, raising=False)

    with pytest.raises(OSError, match="disk full"):
        store.issue("obs")

    assert path.read_text(encoding="utf-8") == "{not json"


def test_a_failed_write_keeps_the_unreadable_file_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "overlay_tokens.json"
    path.write_text("{not json", encoding="utf-8")
    store = OverlayTokenStore(path)
    monkeypatch.setattr(overlay_tokens, "write_secret_file", _fail)

    with pytest.raises(OSError, match="disk full"):
        store.issue("obs")

    assert path.read_text(encoding="utf-8") == "{not json"
    assert list(tmp_path.glob("overlay_tokens.json.unreadable-*")) == []


def _clocked(path: Path, now: list[datetime]) -> OverlayTokenStore:
    return OverlayTokenStore(path, clock=lambda: now[0])


def test_an_unused_credential_runs_out(tmp_path: Path) -> None:
    now = [datetime(2026, 1, 1, tzinfo=UTC)]
    store = _clocked(tmp_path / "overlay_tokens.json", now)
    _, token = store.issue("obs")

    now[0] += overlay_tokens.MAX_IDLE + timedelta(seconds=1)

    assert store.verify(token) is None
    assert store.usable() == []  # shown as not set up, so it can be set up again
    assert [c.label for c in store.credentials()] == ["obs"]  # still there to close and revoke
    assert _clocked(store.path, now).verify(token) is None


def test_the_status_shows_an_expired_overlay_as_not_set_up(tmp_path: Path) -> None:
    now = [datetime(2026, 1, 1, tzinfo=UTC)]
    store = _clocked(tmp_path / "overlay_tokens.json", now)
    store.issue("obs")
    service = OverlayService(
        store,
        None,  # type: ignore[arg-type]  # status asks no tool
        http_port=lambda: 1,
        variant=lambda: "",
        mode=lambda: "",
    )
    assert service.status()["configured"]

    now[0] += overlay_tokens.MAX_IDLE + timedelta(seconds=1)

    assert not service.status()["configured"]


def test_a_credential_noted_as_in_use_stays_good(tmp_path: Path) -> None:
    now = [datetime(2026, 1, 1, tzinfo=UTC)]
    store = _clocked(tmp_path / "overlay_tokens.json", now)
    credential, token = store.issue("obs")

    for _ in range(6):
        now[0] += overlay_tokens.MAX_IDLE - timedelta(days=2)
        store.note_in_use([credential.credential_id])

    assert _clocked(store.path, now).verify(token) is not None


def test_a_credential_in_use_does_not_run_out(tmp_path: Path) -> None:
    now = [datetime(2026, 1, 1, tzinfo=UTC)]
    store = _clocked(tmp_path / "overlay_tokens.json", now)
    _, token = store.issue("obs")

    for _ in range(6):  # far longer than the limit, but never idle for it
        now[0] += overlay_tokens.MAX_IDLE - timedelta(days=2)
        assert store.verify(token) is not None
        store = _clocked(store.path, now)  # the use is remembered across restarts


def test_an_old_file_without_a_last_use_starts_counting_now(tmp_path: Path) -> None:
    """A credential from before this field may be in daily use: it is not thrown out at once."""
    path = tmp_path / "overlay_tokens.json"
    now = [datetime(2026, 1, 1, tzinfo=UTC)]
    _, token = _clocked(path, now).issue("obs")
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["credentials"][0]["last_used_at"]
    path.write_text(json.dumps(data), encoding="utf-8")
    now[0] += timedelta(days=900)

    assert _clocked(path, now).verify(token) is not None
    now[0] += overlay_tokens.MAX_IDLE + timedelta(seconds=1)
    assert _clocked(path, now).verify(token) is None


@pytest.mark.parametrize("stamp", ["not a date", 7, "2026-01-01T00:00:00"])
def test_a_damaged_last_use_does_not_keep_a_credential_alive_for_ever(
    tmp_path: Path, stamp: object
) -> None:
    path = tmp_path / "overlay_tokens.json"
    now = [datetime(2026, 1, 1, tzinfo=UTC)]
    _, token = _clocked(path, now).issue("obs")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["credentials"][0]["last_used_at"] = stamp
    path.write_text(json.dumps(data), encoding="utf-8")

    store = _clocked(path, now)

    assert store.verify(token) is None


def test_a_use_that_cannot_be_noted_still_counts_as_authenticated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [datetime(2026, 1, 1, tzinfo=UTC)]
    store = _clocked(tmp_path / "overlay_tokens.json", now)
    _, token = store.issue("obs")
    monkeypatch.setattr(overlay_tokens, "write_secret_file", _fail)
    now[0] += timedelta(days=3)

    assert store.verify(token) is not None
