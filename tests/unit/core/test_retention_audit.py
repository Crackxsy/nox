"""The retention run also applies the audit log's own periods, when it is told them."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from nox.core.boot.retention import purge_expired_text
from nox.core.config.security import AuditConfig


class _Db:
    """A database with nothing expired in it."""

    def execute(self, *_: Any) -> SimpleNamespace:
        return SimpleNamespace(rowcount=0)


class _Turns:
    async def purge_expired(self) -> int:
        return 0


class _Store:
    def __init__(self) -> None:
        self.calls: list[tuple[int, int]] = []

    def purge_expired(self, *, security_days: int, normal_days: int) -> int:
        self.calls.append((security_days, normal_days))
        return 3


class _Audit:
    def __init__(self) -> None:
        self.inner = _Store()
        self.entries: list[dict[str, Any]] = []

    def append(self, **entry: Any) -> int:
        self.entries.append(entry)
        return 0


async def test_the_configured_periods_reach_the_audit_log(monkeypatch: Any) -> None:
    monkeypatch.setattr("nox.core.boot.retention.purge_all_expired", lambda *_: {})
    audit = _Audit()
    config = AuditConfig(retention_days_security=400, retention_days_normal=7)

    counts = await purge_expired_text(_Turns(), _Db(), audit, audit_config=config)  # type: ignore[arg-type]

    assert audit.inner.calls == [(400, 7)]
    assert counts["audit_log"] == 3
    assert audit.entries[-1]["details"] == {"audit_log": "3"}


async def test_without_periods_the_audit_log_is_left_alone(monkeypatch: Any) -> None:
    monkeypatch.setattr("nox.core.boot.retention.purge_all_expired", lambda *_: {})
    audit = _Audit()
    warned: list[str] = []
    monkeypatch.setattr(
        "nox.core.boot.retention.log",
        SimpleNamespace(
            warning=lambda event, **_: warned.append(event), info=lambda *_, **__: None
        ),
    )

    await purge_expired_text(_Turns(), _Db(), audit)  # type: ignore[arg-type]

    assert audit.inner.calls == []
    assert warned == ["retention.audit_not_configured"]
