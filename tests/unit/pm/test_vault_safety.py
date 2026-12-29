"""Writing notes stays inside the stories folder, hits the right story, and survives bad notes."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nox.core.events import HealthStatus
from nox.pm import vault_repo as vault_module
from nox.pm.index import PmIndex
from nox.pm.install import PmRuntime, install
from nox.pm.tools import make_story_create_tool
from nox.pm.vault_repo import PmVaultRepo, VaultNoteError
from nox.pm.watcher import PmWatcher
from tests.unit.fakes import FakeBus
from tests.unit.pm.test_install import make_core


@pytest.mark.parametrize("title", ["..\\..\\evil", "a/../../evil", "x\\y"])
def test_a_title_with_a_path_in_it_is_refused(
    repo: PmVaultRepo, index: PmIndex, title: str
) -> None:
    with pytest.raises(ValueError):
        repo.create_story(story_id="ST-13-03", epic_id="EPIC-13", title=title)
    model = make_story_create_tool(repo, index, FakeBus(), None).input_model
    with pytest.raises(ValueError):
        model.model_validate({"id": "ST-13-03", "epic_id": "EPIC-13", "title": title})


def test_characters_a_filename_cannot_hold_stay_in_the_title_only(repo: PmVaultRepo) -> None:
    item = repo.create_story(story_id="ST-13-03", epic_id="EPIC-13", title='Voice: "wake"?')

    path = repo.find_story_path("ST-13-03")
    assert path is not None
    assert path.name == "ST-13-03 Voice wake.md"
    assert path.stat().st_size > 0
    assert item.title == 'ST-13-03 Voice: "wake"?'


def test_a_status_change_needs_the_exact_id(repo: PmVaultRepo, vault_dir: Path) -> None:
    stories = vault_dir / "Stories"
    (stories / "ST-13-01 Todo Story.md").rename(stories / "ST-13-10 Todo Story.md")

    with pytest.raises(KeyError):
        repo.update_story_status("ST-13-1", "done")


def test_one_broken_note_leaves_the_rest_indexed(repo: PmVaultRepo, vault_dir: Path) -> None:
    stories = vault_dir / "Stories"
    (stories / "ST-13-07 No frontmatter.md").write_text("just text", encoding="utf-8")
    (stories / "ST-13-08 Bad yaml.md").write_text("---\n: [\n---\n", encoding="utf-8")
    (stories / "ST-13-01 Copy.md").write_bytes((stories / "ST-13-01 Todo Story.md").read_bytes())

    ids = [item.id for item in repo.all_items()]

    assert sorted(ids) == ["EPIC-13", "PRJ-NOX", "ST-13-01", "ST-13-02"]
    assert len(repo.skipped) == 3


async def test_health_says_that_notes_were_skipped(db: Any, vault_dir: Path) -> None:
    (vault_dir / "Stories" / "ST-13-07 Broken.md").write_text("just text", encoding="utf-8")
    core = make_core(db, vault_dir)
    runtime: PmRuntime = install(core)
    try:
        assert await runtime.ready(timeout=10.0)
        probe = next(c for c in core.health._checks.values() if c.name == "pm").probe
        status, reason = await probe()
    finally:
        runtime.stop()

    assert (status, reason) == (HealthStatus.LIMITED, "vault_scan_failed")


async def test_a_failing_reindex_is_kept_and_cleared_again(
    repo: PmVaultRepo, index: PmIndex, monkeypatch: pytest.MonkeyPatch
) -> None:
    watcher = PmWatcher(repo, index, FakeBus(), debounce_s=0.01)

    def boom(_items: object) -> None:
        raise RuntimeError("database is locked")

    with monkeypatch.context() as patched:
        patched.setattr(index, "rebuild", boom)
        watcher._fire()
        await _settle(watcher)
        assert "database is locked" in watcher.last_error

    watcher._fire()
    await _settle(watcher)
    assert watcher.last_error == ""


async def _settle(watcher: PmWatcher) -> None:
    await asyncio.gather(*watcher._tasks, return_exceptions=True)
    await asyncio.sleep(0)  # let the done callback run


def test_a_note_saved_by_renaming_a_temp_file_is_noticed() -> None:
    from nox.pm.watcher import _Handler  # noqa: PLC0415

    seen: list[int] = []
    _Handler(lambda: seen.append(1)).on_moved(
        SimpleNamespace(is_directory=False, src_path="a.tmp", dest_path="a.md")  # type: ignore[arg-type]
    )

    assert seen == [1]


def test_an_interrupted_write_leaves_the_note_whole(
    repo: PmVaultRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = repo.find_story_path("ST-13-01")
    assert path is not None
    before = path.read_bytes()

    def fail(*_args: object) -> None:
        raise OSError("disk gone")

    monkeypatch.setattr(vault_module.os, "replace", fail)
    with pytest.raises(OSError, match="disk gone"):
        repo.update_story_status("ST-13-01", "done")

    assert path.read_bytes() == before
    assert list(path.parent.glob("*.tmp")) == []


def test_an_edit_made_meanwhile_is_not_overwritten(
    repo: PmVaultRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = repo.find_story_path("ST-13-01")
    assert path is not None
    original = vault_module.write_note_fields

    def edit_then_render(note: Any, updates: dict[str, str]) -> str:
        path.write_text(path.read_text(encoding="utf-8") + "typed meanwhile\n", encoding="utf-8")
        return original(note, updates)

    monkeypatch.setattr(vault_module, "write_note_fields", edit_then_render)
    with pytest.raises(VaultNoteError):
        repo.update_story_status("ST-13-01", "done")

    assert "typed meanwhile" in path.read_text(encoding="utf-8")
