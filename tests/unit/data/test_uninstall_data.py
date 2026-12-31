"""What the uninstaller's "remove everything" removes: what Nox made, and nothing else."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from nox.core.config import NoxConfig
from nox.data import backup_cli
from nox.data.db import Database


class FakeCredentials:
    def __init__(self) -> None:
        self.stored = {
            ("nox", "nox/security/pin"),
            ("nox/remote/token@nox", "nox/remote/token"),
            ("git:https://example.org", "someone"),
            ("noxious", "nox/looks/alike"),
            ("nox", "somebody"),
        }
        self.deleted: list[str] = []

    def entries(self) -> list[tuple[str, str]]:
        return sorted(self.stored)

    def delete(self, target: str) -> None:
        self.deleted.append(target)


def put(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def files_below(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


class Machine:
    def __init__(self, root: Path, **paths: object) -> None:
        self.root = root
        self.home = root / "Roaming" / "Nox"
        self.local = root / "Local" / "Nox"
        self.config = NoxConfig.model_validate(
            {"paths": {"data_dir": str(self.home), **paths, "vault_dir": str(self._vault(paths))}}
        )
        self.credentials = FakeCredentials()
        self.lines: list[str] = []

    def _vault(self, paths: dict[str, object]) -> object:
        return paths.get("vault_dir", self.home / "vault")

    def fill(self) -> None:
        database = Path(self.config.paths.database_dir) / "nox.db"
        db = Database(database)
        db.migrate()
        db.close()
        stamp = "20300101T000000000000Z"
        for path in (
            self.home / "user.yaml",
            self.home / "secrets.json",
            self.home / "logs" / "nox.log",
            self.home / "cache" / "deep" / "er" / "blob",
            self.home / "browser" / "profile" / "cookies",
            Path(self.config.paths.database_dir) / "recovery.json",
            Path(self.config.paths.database_dir) / "deletions.json",
            Path(self.config.paths.database_dir) / f"deletions.json.unreadable-{stamp}",
            Path(self.config.paths.database_dir) / "damaged" / stamp / "nox.db",
            Path(self.config.paths.backups_dir) / f"nox-{stamp}-auto.db",
            Path(self.config.paths.backups_dir) / f"nox-{stamp}-auto.files.zip",
            self.local / "node" / "node.json",
            self.local / "startup-error.log",
        ):
            put(path)

    def remove(self, **kw: object) -> int:
        return backup_cli.remove_data(
            self.config,
            home=self.home,
            default_home=self.home,
            local_dir=self.local,
            credentials=self.credentials,
            say=self.lines.append,
            **kw,  # type: ignore[arg-type]
        )


def test_everything_nox_made_goes_and_the_vault_and_clips_stay(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    machine.fill()
    kept = [
        put(machine.home / "vault" / "notes" / "diary.md"),
        put(machine.home / "data" / "clips" / "library" / "goal.mp4"),
        put(machine.home / "my own file.txt"),
        put(Path(machine.config.paths.backups_dir) / "holiday.jpg"),
        put(machine.local / "something-else.txt"),
    ]

    assert machine.remove() == 0, machine.lines

    assert files_below(tmp_path) == {p.relative_to(tmp_path).as_posix() for p in kept}
    assert sorted(machine.credentials.deleted) == ["nox", "nox/remote/token@nox"]


def test_a_vault_inside_one_of_noxs_folders_survives(tmp_path: Path) -> None:
    home = tmp_path / "Roaming" / "Nox"
    machine = Machine(tmp_path, vault_dir=home / "cache" / "vault")
    machine.fill()
    note = put(home / "cache" / "vault" / "note.md")

    assert machine.remove() == 0

    assert note.is_file()
    assert not (home / "cache" / "deep").exists()


def test_folders_moved_elsewhere_lose_only_the_files_nox_names(tmp_path: Path) -> None:
    other = tmp_path / "other drive"
    machine = Machine(
        tmp_path,
        database_dir=str(other / "db"),
        backups_dir=str(other / "copies"),
        logs_dir=str(other / "logs"),
    )
    machine.fill()
    kept = [
        put(other / "db" / "budget.db"),
        put(other / "copies" / "thesis.docx"),
        put(other / "logs" / "nox.log"),
    ]

    assert machine.remove() == 0

    assert files_below(other) == {p.relative_to(other).as_posix() for p in kept}
    assert any(str(other / "logs") in line for line in machine.lines)  # said, not silently left


def test_a_home_the_user_chose_is_never_removed_as_a_whole(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    machine.fill()
    theirs = put(machine.home / "logs" / "not-ours.txt")

    result = backup_cli.remove_data(
        machine.config,
        home=machine.home,
        default_home=tmp_path / "Roaming" / "elsewhere",
        local_dir=None,
        credentials=machine.credentials,
        say=machine.lines.append,
    )

    assert result == 0
    assert theirs.is_file()
    assert not (machine.home / "user.yaml").exists()
    assert not (machine.home / "database" / "nox.db").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="junctions")
def test_a_junction_is_never_followed(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    machine.fill()
    precious = put(tmp_path / "precious" / "keep.txt")
    for link in (machine.home / "cache" / "link", machine.home / "models"):
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(precious.parent)],
            check=True,
            capture_output=True,
        )

    assert machine.remove() == 0

    assert precious.read_text(encoding="utf-8") == "x"


def test_nothing_is_removed_while_nox_runs(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    machine.fill()
    before = files_below(tmp_path)
    running = sqlite3.connect(Path(machine.config.paths.database_dir) / "nox.db")
    running.execute("BEGIN IMMEDIATE")
    try:
        assert machine.remove() == 2
    finally:
        running.close()
    assert files_below(tmp_path) >= before - {"Roaming/Nox/database/nox.db-journal"}
    assert machine.credentials.deleted == []


def test_a_file_that_cannot_be_deleted_is_reported_and_the_rest_goes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine = Machine(tmp_path)
    machine.fill()
    locked = machine.home / "logs" / "nox.log"
    unlink = Path.unlink

    def refuse(self: Path, missing_ok: bool = False) -> None:
        if self == locked:
            raise PermissionError("in use")
        unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", refuse)

    assert machine.remove() == 1

    assert locked.is_file()
    assert not (machine.home / "user.yaml").exists()
    assert any("nox.log" in line for line in machine.lines)


def test_the_report_names_size_and_place_and_removes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _isolated_nox_home: Path
) -> None:
    put(_isolated_nox_home / "logs" / "nox.log", "x" * 3_000_000)
    put(_isolated_nox_home / "vault" / "big.md", "y" * 5_000_000)
    report = tmp_path / "report.txt"
    monkeypatch.setattr(backup_cli, "_default_home", lambda: _isolated_nox_home)
    monkeypatch.setattr(backup_cli, "_local_dir", lambda: None)

    assert backup_cli.main(["uninstall-data", "--report", str(report)]) == 0

    text = report.read_text(encoding="utf-8-sig")
    assert text.splitlines() == ["3.0 MB", str(_isolated_nox_home)]
    assert (_isolated_nox_home / "logs" / "nox.log").is_file()


def test_settings_that_cannot_be_read_stop_the_removal(
    monkeypatch: pytest.MonkeyPatch, _isolated_nox_home: Path
) -> None:
    put(_isolated_nox_home / "user.yaml", "paths: [broken")
    log = put(_isolated_nox_home / "logs" / "nox.log")
    credentials = FakeCredentials()
    monkeypatch.setattr(backup_cli, "_default_home", lambda: _isolated_nox_home)
    monkeypatch.setattr(backup_cli, "_local_dir", lambda: None)
    monkeypatch.setattr(backup_cli, "_credential_store", lambda: credentials)

    assert backup_cli.main(["uninstall-data", "--remove"]) == 2

    assert log.is_file()
    assert credentials.deleted == []


def test_half_written_copies_go_too(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    machine.fill()
    stamp = "20300102T000000000000Z"
    backups = Path(machine.config.paths.backups_dir)
    database = Path(machine.config.paths.database_dir)
    left = [
        put(backups / f"nox-{stamp}-auto.db{suffix}")
        for suffix in (".partial", ".partial.raw", ".partial-journal", ".partial.raw-wal")
    ]
    left.append(put(backups / f"nox-{stamp}-auto.files.zip.partial"))
    left += [put(database / f"nox.db.restoring{s}") for s in ("", "-wal", "-shm", "-journal")]

    assert machine.remove() == 0, machine.lines

    assert [str(p) for p in left if p.exists()] == []


@pytest.mark.skipif(sys.platform != "win32", reason="junctions")
def test_a_linked_set_aside_folder_is_left_alone(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    machine.fill()
    database = Path(machine.config.paths.database_dir)
    theirs = [
        put(tmp_path / "archive" / "20300101" / "nox.db"),
        put(tmp_path / "single" / "nox.db"),
    ]
    links = [
        (database / "replaced", tmp_path / "archive"),
        (database / "damaged" / "linked", tmp_path / "single"),
    ]
    for link, target in links:
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True
        )
    foreign = put(database / "damaged" / "20300101T000000000000Z" / "nox.db.my-copy")

    assert machine.remove() == 0, machine.lines

    assert [str(p) for p in (*theirs, foreign) if not p.exists()] == []


def _node_entries(credentials: FakeCredentials) -> set[str]:
    mine = {
        ("nox-node", "nox/node/manifest_key"),
        ("nox/node/key_passphrase@nox-node", "nox/node/key_passphrase"),
        ("obs/websocket_password@nox-node", "obs/websocket_password"),
    }
    others = {("nox-node", "somebody"), ("obs", "obs/websocket_password")}
    credentials.stored |= mine | others
    return {target for target, _ in mine}


def test_the_nodes_saved_entries_go_with_its_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NOX_NODE_HOME", raising=False)
    machine = Machine(tmp_path)
    machine.fill()
    node = _node_entries(machine.credentials)

    assert machine.remove() == 0

    assert set(machine.credentials.deleted) == node | {"nox", "nox/remote/token@nox"}


def test_a_node_kept_elsewhere_keeps_its_saved_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOX_NODE_HOME", str(tmp_path / "node elsewhere"))
    machine = Machine(tmp_path)
    machine.fill()
    _node_entries(machine.credentials)

    assert machine.remove() == 0

    assert sorted(machine.credentials.deleted) == ["nox", "nox/remote/token@nox"]
