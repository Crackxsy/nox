"""A failed or damaged credential file never changes more than what was written."""

from __future__ import annotations

from pathlib import Path

import pytest

from nox.ipc import overlay_tokens
from nox.ipc.overlay_tokens import OverlayTokenStore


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
