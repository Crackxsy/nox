"""Session/worker token behaviour: file ACL, one-time consumption, TTL, constant-time compare."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from nox.ipc.tokens import (
    SESSION_TOKEN_FILE,
    WORKER_TOKEN_ENV,
    TokenStore,
    constant_time_equals,
    generate_token,
    read_session_token,
    role_token,
)


def test_generate_token_is_long_and_unique() -> None:
    a, b = generate_token(), generate_token()
    assert a != b
    assert len(a) >= 40  # 32 bytes url-safe base64


def test_constant_time_equals() -> None:
    assert constant_time_equals("abc", "abc")
    assert not constant_time_equals("abc", "abd")
    assert not constant_time_equals("abc", "abcd")


def test_session_token_written_and_readable(tmp_path: Path) -> None:
    store = TokenStore()
    path = store.write_session_token(tmp_path / "runtime")
    assert path.name == SESSION_TOKEN_FILE
    assert read_session_token(tmp_path / "runtime") == store.session_token
    assert store.session_file_restricted is True
    store.remove_session_token()
    assert not path.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="icacls ACL check is Windows-only")
def test_session_token_file_acl_is_owner_only(tmp_path: Path) -> None:
    store = TokenStore()
    path = store.write_session_token(tmp_path / "runtime")
    out = subprocess.run(["icacls", str(path)], capture_output=True, text=True, check=True).stdout
    assert "BUILTIN\\Users" not in out
    assert "Everyone" not in out
    assert "Authenticated Users" not in out
    assert "(I)" not in out  # nothing inherited


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits")
def test_session_token_file_mode_posix(tmp_path: Path) -> None:
    store = TokenStore()
    path = store.write_session_token(tmp_path / "runtime")
    assert path.stat().st_mode & 0o777 == 0o600


def test_read_session_token_rejects_short_file(tmp_path: Path) -> None:
    (tmp_path / SESSION_TOKEN_FILE).write_text("short")
    with pytest.raises(ValueError):
        read_session_token(tmp_path)


def test_session_roles_use_session_token() -> None:
    store = TokenStore()
    for role in ("shell", "pet", "dashboard"):
        assert store.authenticate(store.session_token, role, f"{role}:1").ok
        assert not store.authenticate(generate_token(), role, f"{role}:1").ok


@pytest.mark.parametrize("role", ["pet", "dashboard"])
def test_a_page_token_is_good_for_its_own_role_only(role: str) -> None:
    """What ends up in a page's address cannot become the shell, or the other page."""
    store = TokenStore()
    token = role_token(store.session_token, role)

    assert token != store.session_token and len(token) >= 40
    assert store.authenticate(token, role, f"{role}:1").ok
    for other in {"shell", "pet", "dashboard"} - {role}:
        assert not store.authenticate(token, other, f"{other}:1").ok
    assert not store.authenticate(token, role, f"{role}:1", via_lan=True).ok
    assert not TokenStore().authenticate(token, role, f"{role}:1").ok  # another start


def test_no_role_token_stands_in_for_the_shell() -> None:
    store = TokenStore()
    assert not store.authenticate(role_token(store.session_token, "shell"), "shell", "shell:1").ok


def test_worker_cannot_use_session_token_and_shell_cannot_use_worker_token() -> None:
    store = TokenStore()
    wt = store.issue_worker_token("worker:stt")
    assert not store.authenticate(store.session_token, "worker", "worker:stt").ok
    assert not store.authenticate(wt, "shell", "shell:1").ok
    # the failed shell attempt must not have consumed the worker token
    assert store.authenticate(wt, "worker", "worker:stt").ok


def test_worker_token_is_one_time() -> None:
    store = TokenStore()
    wt = store.issue_worker_token("worker:tts")
    assert store.outstanding_worker_tokens() == 1
    first = store.authenticate(wt, "worker", "worker:tts")
    assert first.ok and first.kind == "worker"
    second = store.authenticate(wt, "worker", "worker:tts")
    assert not second.ok
    assert store.outstanding_worker_tokens() == 0


def test_worker_token_bound_to_worker_id() -> None:
    store = TokenStore()
    wt = store.issue_worker_token("worker:stt")
    decision = store.authenticate(wt, "worker", "plugin:evil")
    assert not decision.ok
    assert "different worker" in decision.reason
    # a mismatch consumes the token as well (no second try)
    assert not store.authenticate(wt, "worker", "worker:stt").ok


def test_worker_token_expires() -> None:
    now = [1000.0]
    store = TokenStore(worker_ttl_s=5.0, clock=lambda: now[0])
    wt = store.issue_worker_token("worker:stt")
    now[0] += 6.0
    decision = store.authenticate(wt, "worker", "worker:stt")
    assert not decision.ok
    assert store.purge_expired() == 0  # already removed by the failed attempt
    wt2 = store.issue_worker_token("worker:stt", ttl_s=1.0)
    now[0] += 2.0
    assert store.purge_expired() == 1
    assert not store.authenticate(wt2, "worker", "worker:stt").ok


def test_worker_env_carries_token_only_in_env() -> None:
    store = TokenStore()
    env = store.worker_env("plugin:x")
    assert set(env) == {WORKER_TOKEN_ENV}
    assert store.authenticate(env[WORKER_TOKEN_ENV], "plugin", "plugin:x").ok


def test_unknown_roles_never_authenticate() -> None:
    store = TokenStore()
    for role in ("core", "supervisor", "remote", "bogus"):
        assert not store.authenticate(store.session_token, role, "x").ok


@pytest.mark.skipif(sys.platform != "win32", reason="icacls ACL check is Windows-only")
def test_a_restricted_folder_passes_only_the_owner_on_to_new_files(tmp_path: Path) -> None:
    from nox.ipc.tokens import restrict_to_owner  # noqa: PLC0415

    folder = tmp_path / "private"
    folder.mkdir()
    assert restrict_to_owner(folder, directory=True) is True
    (folder / "inside.db").write_bytes(b"x")
    out = subprocess.run(
        ["icacls", str(folder / "inside.db")], capture_output=True, text=True, check=True
    ).stdout
    assert "BUILTIN\\Users" not in out
    assert "Everyone" not in out
    assert "Authenticated Users" not in out


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits")
def test_a_restricted_folder_is_0700_on_posix(tmp_path: Path) -> None:
    from nox.ipc.tokens import restrict_to_owner  # noqa: PLC0415

    folder = tmp_path / "private"
    folder.mkdir(mode=0o755)
    assert restrict_to_owner(folder, directory=True) is True
    assert folder.stat().st_mode & 0o777 == 0o700


# ---- restrict_to_owner: False instead of a crash, whatever icacls writes ----------------------


class _Icacls:
    """Stands in for `subprocess.run`: records the call, answers like icacls would."""

    def __init__(self, returncode: int, stdout: bytes | None, stderr: bytes | None) -> None:
        self.result = subprocess.CompletedProcess([], returncode, stdout, stderr)
        self.calls: list[dict[str, object]] = []

    def __call__(self, cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        self.calls.append({"cmd": cmd, **kwargs})
        return self.result


_SID = "S-1-5-21-1111111111-2222222222-3333333333-1001"


def _as_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    from nox.ipc import tokens  # noqa: PLC0415

    monkeypatch.setattr(tokens.sys, "platform", "win32")
    monkeypatch.setattr(tokens, "_current_user_sid", lambda: _SID)
    # What the environment says about who this is must not matter.
    monkeypatch.setenv("USERNAME", "Jürgen")
    monkeypatch.setenv("USERDOMAIN", "MUSTERPC")


def test_an_umlaut_in_the_path_and_the_answer_is_read_as_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nox.ipc import tokens  # noqa: PLC0415

    _as_windows(monkeypatch)
    folder = tmp_path / "Prüfordner"
    folder.mkdir()
    # cp850, as the console writes it: "Prüfordner" is not valid UTF-8 or cp1252 text here.
    icacls = _Icacls(0, "bearbeitet: Prüfordner\r\n".encode("cp850"), b"")
    monkeypatch.setattr(tokens.subprocess, "run", icacls)
    assert tokens.restrict_to_owner(folder, directory=True) is True
    [call] = icacls.calls
    assert "text" not in call and "encoding" not in call
    assert call["cmd"] == [
        "icacls",
        str(folder),
        "/inheritance:r",
        "/grant:r",
        f"*{_SID}:(OI)(CI)F",
    ]


def test_without_the_sid_of_this_account_nothing_is_restricted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nox.ipc import tokens  # noqa: PLC0415

    _as_windows(monkeypatch)

    def unknown() -> str:
        raise OSError("OpenProcessToken failed")

    icacls = _Icacls(0, b"", b"")
    monkeypatch.setattr(tokens, "_current_user_sid", unknown)
    monkeypatch.setattr(tokens.subprocess, "run", icacls)
    assert tokens.restrict_to_owner(tmp_path) is False
    assert icacls.calls == []


def test_a_refusal_without_stderr_is_false_not_an_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nox.ipc import tokens  # noqa: PLC0415

    _as_windows(monkeypatch)
    monkeypatch.setattr(tokens.subprocess, "run", _Icacls(5, None, None))
    assert tokens.restrict_to_owner(tmp_path / "Prüfordner") is False
    monkeypatch.setattr(
        tokens.subprocess, "run", _Icacls(5, b"", "Zugriff verweigert: \x81".encode())
    )
    assert tokens.restrict_to_owner(tmp_path / "Prüfordner") is False


def test_any_failure_of_the_call_itself_is_false(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nox.ipc import tokens  # noqa: PLC0415

    _as_windows(monkeypatch)

    def undecodable(*_args: object, **_kwargs: object) -> None:
        raise UnicodeDecodeError("cp1252", b"\x81", 0, 1, "character maps to <undefined>")

    monkeypatch.setattr(tokens.subprocess, "run", undecodable)
    assert tokens.restrict_to_owner(tmp_path) is False


def test_a_failing_chmod_raises_for_secrets_and_is_false_only_when_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nox.ipc import tokens  # noqa: PLC0415

    monkeypatch.setattr(tokens.sys, "platform", "linux")

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(tokens.os, "chmod", refuse)
    with pytest.raises(PermissionError):
        tokens.restrict_to_owner(tmp_path / "file")
    assert tokens.restrict_to_owner(tmp_path / "file", strict=False) is False
    assert tokens.restrict_to_owner(tmp_path, directory=True, strict=False) is False


# ---- a secret is written protected, or not at all ------------------------------------------------


@pytest.mark.parametrize("failure", ["false", "raises"])
def test_a_secret_that_cannot_be_protected_is_not_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    from nox.ipc import tokens  # noqa: PLC0415

    def restrict(_path: Path, **_kwargs: object) -> bool:
        if failure == "raises":
            raise PermissionError(1, "Operation not permitted")
        return False

    monkeypatch.setattr(tokens, "restrict_to_owner", restrict)
    path = tmp_path / "runtime" / "secret.json"
    with pytest.raises(PermissionError):
        tokens.write_secret_file(path, "geheimer-beispielwert")
    assert not path.exists()


def test_the_session_token_is_not_left_readable_when_it_cannot_be_protected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nox.ipc import tokens  # noqa: PLC0415

    monkeypatch.setattr(tokens, "restrict_to_owner", lambda _path, **_kw: False)
    store = TokenStore()
    path = store.write_session_token(tmp_path / "runtime")
    assert not path.exists()
    assert store.session_file_restricted is False


def test_whatever_stood_at_the_path_is_replaced_not_reused(tmp_path: Path) -> None:
    from nox.ipc.tokens import write_secret_file  # noqa: PLC0415

    elsewhere = tmp_path / "elsewhere.txt"
    elsewhere.write_text("not yours", encoding="utf-8")
    path = tmp_path / "secret.json"
    try:
        path.symlink_to(elsewhere)
    except OSError:  # no right to make links (Windows without developer mode): a plain file then
        path.write_text("old", encoding="utf-8")
    write_secret_file(path, "neu")
    assert not path.is_symlink()
    assert path.read_text(encoding="utf-8") == "neu"
    assert elsewhere.read_text(encoding="utf-8") == "not yours"
    if sys.platform != "win32":
        assert path.stat().st_mode & 0o777 == 0o600


def test_a_backup_fails_closed_when_icacls_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3  # noqa: PLC0415

    from nox.data.backup import BackupError, create_backup  # noqa: PLC0415
    from nox.ipc import tokens  # noqa: PLC0415

    db = tmp_path / "nox.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE t (a)")
    conn.close()
    (tmp_path / "Sicherungen-Prüfung").mkdir()
    _as_windows(monkeypatch)
    monkeypatch.setattr(tokens.subprocess, "run", _Icacls(5, None, None))
    with pytest.raises(BackupError) as caught:
        create_backup(db, tmp_path / "Sicherungen-Prüfung", "manual")
    assert caught.value.problem == "not_private"


# ---- a failed write costs nothing that was there ------------------------------------------------


@pytest.mark.parametrize("failure", ["restrict", "replace"])
def test_a_failed_write_keeps_the_old_file_and_leaves_no_temporary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    from nox.ipc import tokens  # noqa: PLC0415

    path = tmp_path / "secret.json"
    path.write_text("old", encoding="utf-8")

    def broken(*_args: object, **_kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    if failure == "restrict":
        monkeypatch.setattr(tokens, "restrict_to_owner", lambda _path, **_kw: False)
    else:
        monkeypatch.setattr(tokens.os, "replace", broken)
    with pytest.raises(OSError):
        tokens.write_secret_file(path, "neu")
    assert path.read_text(encoding="utf-8") == "old"
    assert [p.name for p in tmp_path.iterdir()] == ["secret.json"]


def test_a_failed_issue_keeps_the_overlay_access_there_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nox.ipc import tokens  # noqa: PLC0415
    from nox.ipc.overlay_tokens import OverlayTokenStore  # noqa: PLC0415

    path = tmp_path / "overlay.json"
    store = OverlayTokenStore(path)
    _credential, token = store.issue()
    monkeypatch.setattr(tokens, "restrict_to_owner", lambda _path, **_kw: False)
    with pytest.raises(PermissionError):
        store.issue()
    assert store.verify(token) is not None
    assert OverlayTokenStore(path).verify(token) is not None


def _held_open(monkeypatch: pytest.MonkeyPatch) -> None:
    """What Windows answers when another program holds the file that is to be replaced."""
    from nox.ipc import tokens  # noqa: PLC0415

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(tokens.os, "replace", refuse)


def test_a_held_token_file_does_not_stop_the_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "session.token").write_text("stale-token-of-the-last-start", encoding="utf-8")
    _held_open(monkeypatch)
    store = TokenStore()
    store.write_session_token(tmp_path)
    assert store.session_file_restricted is False
    assert store.session_file_blocked is True
    assert store.session_file is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows refuses to replace an open file")
def test_a_file_really_held_open_is_reported_as_blocked(tmp_path: Path) -> None:
    from nox.ipc import tokens  # noqa: PLC0415

    path = tmp_path / "secret.json"
    path.write_text("old", encoding="utf-8")
    with path.open(encoding="utf-8"), pytest.raises(tokens.SecretFileBlockedError):
        tokens.write_secret_file(path, "neu")
    assert path.read_text(encoding="utf-8") == "old"
    assert [p.name for p in tmp_path.iterdir()] == ["secret.json"]
