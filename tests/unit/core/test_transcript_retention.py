"""`privacy.retention.raw_transcripts_days`: 0 keeps nothing, `null` keeps everything, and the
change of meaning of 0 never removes a turn the user did not explicitly give up."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from nox.core.boot import transcripts
from nox.core.boot.persistence import DbTurnStore
from nox.core.boot.retention import purge_expired_text
from nox.core.config import load_config
from nox.core.events import HealthStatus
from nox.data.db import Database
from nox.data.repos import SessionRepository, TurnRepository
from nox.settings.schema import describe

DEFAULTS = Path(__file__).resolve().parents[3] / "config" / "defaults.yaml"
NOW = datetime(2030, 5, 1, 10, 0, tzinfo=UTC)


class _Audit:
    def append(self, **_entry: Any) -> int:
        return 1


class _Decision:
    def __init__(self, allowed: bool) -> None:
        self.allowed = allowed


class _Proactive:
    def __init__(self, allowed: bool = True) -> None:
        self.said: list[tuple[str, str, str]] = []
        self.allowed = allowed

    @property
    def service(self) -> _Proactive:
        return self

    async def notify(self, kind: str, priority: str, text: str) -> _Decision:
        self.said.append((kind, priority, text))
        return _Decision(self.allowed)


@pytest.fixture
def db(tmp_path: Path) -> Any:
    database = Database(tmp_path / "database" / "nox.db")
    database.migrate()
    yield database
    database.close()


def session(db: Database) -> str:
    return SessionRepository(db).create("companion", "balanced").id


def texts(db: Database) -> list[str]:
    return [str(r["text"]) for r in db.fetch_all("SELECT text FROM turns ORDER BY id")]


def stored_before_the_update(db: Database, session_id: str, *words: str) -> None:
    """Turns as the old meaning of 0 (or "forever") stored them: without an expiry."""
    for word in words:
        TurnRepository(db).add(session_id, "user", word, retain_until=None)


# ---- the setting ---------------------------------------------------------------------------------


def test_null_means_forever_and_is_offered_as_its_own_choice(tmp_path: Path) -> None:
    user = tmp_path / "user.yaml"
    user.write_text(
        yaml.safe_dump({"privacy": {"retention": {"raw_transcripts_days": None}}}),
        encoding="utf-8",
    )
    config = load_config(DEFAULTS, user)
    assert config.privacy.retention.raw_transcripts_days is None
    assert config.warnings == []
    spec = describe("privacy.retention.raw_transcripts_days")
    assert spec.type == "int" and spec.nullable is True


# ---- 0: nothing is written -----------------------------------------------------------------------


async def test_zero_days_write_no_text_but_the_conversation_still_follows(db: Database) -> None:
    store = DbTurnStore(TurnRepository(db), 0)
    sid = session(db)
    await store.record(sid, "user", "what is the example plan", conversation="c1")
    await store.record(sid, "assistant", "the example plan is ready", conversation="c1")
    await store.record(sid, "user", "another talk", conversation="c2")

    assert texts(db) == []
    turns = await store.recent_turns(sid, 8, conversation="c1")
    assert [(t.role, t.text) for t in turns] == [
        ("user", "what is the example plan"),
        ("assistant", "the example plan is ready"),
    ]
    assert await store.recent(sid, 1) == [("user", "another talk")]
    # A fresh store - Nox started again - remembers nothing.
    assert await DbTurnStore(TurnRepository(db), 0).recent_turns(sid, 8, conversation="c1") == []


async def test_forever_writes_turns_without_expiry_and_removes_nothing(db: Database) -> None:
    store = DbTurnStore(TurnRepository(db), None)
    sid = session(db)
    await store.record(sid, "user", "keep this")
    TurnRepository(db).add(sid, "user", "stamped earlier", retain_until=NOW - timedelta(days=3))
    assert db.fetch_one("SELECT retain_until FROM turns WHERE text = 'keep this'")[0] is None  # type: ignore[index]
    assert await store.purge_expired() == 0
    assert texts(db) == ["keep this", "stamped earlier"]


async def test_older_turns_are_never_removed_by_the_retention_job_at_zero(db: Database) -> None:
    sid = session(db)
    stored_before_the_update(db, sid, "old talk one", "old talk two")
    counts = await purge_expired_text(DbTurnStore(TurnRepository(db), 0), db, _Audit())
    assert counts["turns"] == 0
    assert texts(db) == ["old talk one", "old talk two"]


async def test_at_zero_the_job_keeps_even_expired_turns_until_the_user_decided(
    db: Database,
) -> None:
    """Someone who set 0 when it meant "forever" had turns stamped with the old 7 days. The first
    hourly job after the update must not take them before the notice is heard and answered."""
    folder = db.path.parent
    sid = session(db)
    now = datetime.now(UTC)
    TurnRepository(db).add(sid, "user", "a week ago", retain_until=now - timedelta(hours=1))
    TurnRepository(db).add(sid, "user", "yesterday", retain_until=now + timedelta(days=6))
    stored_before_the_update(db, sid, "kept forever")
    store = DbTurnStore(
        TurnRepository(db), 0, older_released=lambda: transcripts.older_released(folder)
    )

    counts = await purge_expired_text(store, db, _Audit())
    assert counts["turns"] == 0
    assert texts(db) == ["a week ago", "yesterday", "kept forever"]
    assert transcripts.older_turns(db) == 3
    assert transcripts.status(0, db, folder) == (HealthStatus.LIMITED, "transcripts_older_waiting")

    # Once the user has decided, the job works as before.
    transcripts.save_notice(
        folder, transcripts.TranscriptNotice(announced=True, acknowledged_at=NOW)
    )
    TurnRepository(db).add(sid, "user", "expired later", retain_until=now - timedelta(hours=1))
    assert (await purge_expired_text(store, db, _Audit()))["turns"] == 2
    assert texts(db) == ["yesterday", "kept forever"]


# ---- telling the user, and their decision --------------------------------------------------------


def test_older_turns_wait_for_a_decision_on_the_health_page(db: Database) -> None:
    folder = db.path.parent
    stored_before_the_update(db, session(db), "old talk")
    assert transcripts.status(0, db, folder) == (HealthStatus.LIMITED, "transcripts_older_waiting")
    assert transcripts.status(7, db, folder) == (HealthStatus.AVAILABLE, "ok")
    assert transcripts.status(None, db, folder) == (HealthStatus.AVAILABLE, "ok")


@pytest.mark.parametrize("language", ["de", "en"])
async def test_zero_is_announced_once_and_names_forever(db: Database, language: str) -> None:
    folder = db.path.parent
    stored_before_the_update(db, session(db), "old talk")
    proactive = _Proactive()
    extensions = {"proactive": proactive}

    await transcripts.announce_zero_retention(0, db, folder, extensions, language)
    await transcripts.announce_zero_retention(0, db, folder, extensions, language)

    [(kind, priority, text)] = proactive.said
    assert (kind, priority) == ("urgent", "data_loss")
    assert "0" in text and "nox transcripts forget-older" in text
    assert ("für immer" if language == "de" else "forever") in text
    assert str(folder) not in text
    assert texts(db) == ["old talk"]  # telling deletes nothing


async def test_no_announcement_without_zero_and_a_retry_when_it_was_not_heard(
    db: Database,
) -> None:
    folder = db.path.parent
    proactive = _Proactive(allowed=False)
    await transcripts.announce_zero_retention(7, db, folder, {"proactive": proactive}, "en")
    assert proactive.said == []
    await transcripts.announce_zero_retention(0, db, folder, {"proactive": proactive}, "en")
    assert transcripts.load_notice(folder).announced is False
    proactive.allowed = True
    await transcripts.announce_zero_retention(0, db, folder, {"proactive": proactive}, "en")
    assert transcripts.load_notice(folder).announced is True
    assert len(proactive.said) == 2


def test_older_turns_go_only_on_an_explicit_request(db: Database) -> None:
    folder = db.path.parent
    sid = session(db)
    stored_before_the_update(db, sid, "old talk")
    TurnRepository(db).add(sid, "user", "still within its days", retain_until=NOW + timedelta(9999))
    said: list[str] = []

    refused = transcripts.forget_older(0, db.path, say=said.append, confirm=lambda _question: False)
    assert refused == 1 and "Nothing was changed." in said
    assert texts(db) == ["old talk", "still within its days"]

    kept = transcripts.forget_older(7, db.path, say=said.append, confirm=lambda _q: True)
    assert kept == 1
    assert texts(db) == ["old talk", "still within its days"]

    done = transcripts.forget_older(0, db.path, say=said.append, confirm=lambda _q: True, now=NOW)
    assert done == 0
    assert texts(db) == []  # with 0 days every stored turn is an older one
    assert transcripts.load_notice(folder).acknowledged_at == NOW
    assert transcripts.status(0, db, folder)[0] is HealthStatus.AVAILABLE


def test_the_command_line_asks_before_it_removes_anything(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner  # noqa: PLC0415

    from nox import cli  # noqa: PLC0415

    stored_before_the_update(db, session(db), "old talk")
    monkeypatch.setattr(cli, "_transcripts_setting", lambda: (0, db.path, False))
    runner = CliRunner()

    status = runner.invoke(cli.app, ["transcripts", "status"])
    assert status.exit_code == 0 and "1" in status.output

    refused = runner.invoke(cli.app, ["transcripts", "forget-older"], input="n\n")
    assert refused.exit_code != 0
    assert texts(db) == ["old talk"]

    done = runner.invoke(cli.app, ["transcripts", "forget-older", "--yes"])
    assert done.exit_code == 0
    assert texts(db) == []


def test_the_command_says_that_it_removes_every_stored_turn(db: Database) -> None:
    from typer.testing import CliRunner  # noqa: PLC0415

    from nox import cli  # noqa: PLC0415

    stored_before_the_update(db, session(db), "old talk")
    TurnRepository(db).add(session(db), "user", "with days", retain_until=NOW + timedelta(9999))
    asked: list[str] = []

    def no(question: str) -> bool:
        asked.append(question)
        return False

    transcripts.forget_older(0, db.path, say=lambda _line: None, confirm=no)
    assert "all 2 stored" in asked[0].lower()
    help_text = " ".join(
        CliRunner().invoke(cli.app, ["transcripts", "forget-older", "--help"]).output.split()
    )
    assert "without an expiry" not in help_text and "every stored" in help_text


# ---- 0 as the strict fallback of a broken file: not the user's choice ---------------------------


@pytest.mark.parametrize(
    "content",
    [
        "privacy: [unclosed",
        "privacy:\n  retention:\n    raw_transcripts_days: a week\n",
        "privacy:\n  retention:\n    raw_transcript_days: 30\n",
    ],
)
def test_a_fallback_to_zero_is_told_apart_from_a_chosen_zero(tmp_path: Path, content: str) -> None:
    user = tmp_path / "user.yaml"
    user.write_text(content, encoding="utf-8")
    config = load_config(DEFAULTS, user)
    assert config.privacy.retention.raw_transcripts_days == 0
    assert config.is_fallback(transcripts.RETENTION_SETTING)

    user.write_text("privacy:\n  retention:\n    raw_transcripts_days: 0\n", encoding="utf-8")
    assert not load_config(DEFAULTS, user).is_fallback(transcripts.RETENTION_SETTING)


@pytest.mark.parametrize("stored", [(), ("old talk",)])
def test_forget_older_refuses_on_a_fallback_zero(db: Database, stored: tuple[str, ...]) -> None:
    stored_before_the_update(db, session(db), *stored)
    said: list[str] = []

    code = transcripts.forget_older(
        0, db.path, say=said.append, confirm=lambda _q: True, assume_yes=True, fallback=True
    )

    assert code == 1 and "not because you chose it" in " ".join(said)
    assert texts(db) == list(stored)
    assert transcripts.load_notice(db.path.parent).acknowledged_at is None


def test_the_command_line_knows_a_fallback_from_a_choice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner  # noqa: PLC0415

    from nox import cli  # noqa: PLC0415

    user = tmp_path / "user.yaml"
    user.write_text("privacy: [unclosed", encoding="utf-8")
    monkeypatch.setattr(cli, "_config", lambda: load_config(DEFAULTS, user))
    runner = CliRunner()

    refused = runner.invoke(cli.app, ["transcripts", "forget-older", "--yes"])
    assert refused.exit_code == 1 and "not because you chose it" in refused.output
    status = runner.invoke(cli.app, ["transcripts", "status"])
    assert "not because you chose it" in status.output


async def test_a_fallback_zero_is_neither_announced_nor_lets_the_cleanup_remove(
    db: Database,
) -> None:
    folder = db.path.parent
    stored_before_the_update(db, session(db), "old talk")
    transcripts.save_notice(folder, transcripts.TranscriptNotice(acknowledged_at=NOW))
    proactive = _Proactive()

    await transcripts.announce_zero_retention(
        0, db, folder, {"proactive": proactive}, "en", fallback=True
    )

    assert proactive.said == [] and transcripts.load_notice(folder).announced is False
    assert transcripts.older_released(folder) is True
    assert transcripts.older_released(folder, fallback=True) is False
