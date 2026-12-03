"""nox.health.checks: the four Failure and Recovery Model rows HealthService did not yet cover."""

from __future__ import annotations

from pathlib import Path

from nox.core.config import ConfigWarning
from nox.core.events import HealthStatus
from nox.health.checks import (
    make_audit_chain_check,
    make_config_check,
    make_disk_full_check,
    make_vault_unreachable_check,
)


class FakeAudit:
    def __init__(self, ok: bool) -> None:
        self.ok = ok

    def verify_chain(self) -> bool:
        return self.ok


async def test_disk_full_check_available_with_plenty_of_space(tmp_path: Path) -> None:
    check = make_disk_full_check(tmp_path, warn_free_mb=1.0, critical_free_mb=0.1)
    status, reason = await check.probe()
    assert status is HealthStatus.AVAILABLE
    assert reason


async def test_disk_full_check_unavailable_below_critical(tmp_path: Path) -> None:
    check = make_disk_full_check(tmp_path, warn_free_mb=10**9, critical_free_mb=10**9)
    status, _reason = await check.probe()
    assert status is HealthStatus.UNAVAILABLE


async def test_disk_full_check_limited_between_warn_and_critical(tmp_path: Path) -> None:
    check = make_disk_full_check(tmp_path, warn_free_mb=10**9, critical_free_mb=0.1)
    status, _reason = await check.probe()
    assert status is HealthStatus.LIMITED


async def test_vault_unreachable_check_missing_dir(tmp_path: Path) -> None:
    check = make_vault_unreachable_check(tmp_path / "does-not-exist")
    status, reason = await check.probe()
    assert status is HealthStatus.UNAVAILABLE
    assert "missing" in reason


async def test_vault_unreachable_check_present_dir(tmp_path: Path) -> None:
    check = make_vault_unreachable_check(tmp_path)
    status, _reason = await check.probe()
    assert status is HealthStatus.AVAILABLE


async def test_audit_chain_check_ok(tmp_path: Path) -> None:
    check = make_audit_chain_check(FakeAudit(ok=True))
    status, _reason = await check.probe()
    assert status is HealthStatus.AVAILABLE


async def test_audit_chain_check_broken(tmp_path: Path) -> None:
    check = make_audit_chain_check(FakeAudit(ok=False))
    status, reason = await check.probe()
    assert status is HealthStatus.UNAVAILABLE
    assert "broken" in reason


async def test_config_check_no_warnings() -> None:
    check = make_config_check(lambda: [])
    status, _reason = await check.probe()
    assert status is HealthStatus.AVAILABLE


async def test_config_check_with_warnings() -> None:
    found: list[object] = [
        ConfigWarning(
            layer="user",
            source="C:/somewhere/user.yaml",
            message="ipc.bogus: unknown setting, ignored",
            key="ipc.bogus",
            kind="unknown_key",
        ),
        ConfigWarning(
            layer="user",
            source="C:/somewhere/user.yaml",
            message="privacy.mode: secret-value",
            key="privacy.mode",
            kind="strict_value",
        ),
    ]
    check = make_config_check(lambda: found)
    status, reason = await check.probe()
    assert status is HealthStatus.LIMITED
    assert "not used: ipc.bogus" in reason
    assert "strictest value in force: privacy.mode" in reason
    # The health page needs no authentication: no paths and no values.
    assert "somewhere" not in reason
    assert "secret-value" not in reason


async def test_config_check_does_not_repeat_odd_keys() -> None:
    odd = ConfigWarning(
        layer="user",
        source="x",
        message="m",
        key="sk-live-ABC123 not a setting",
        kind="unknown_key",
    )
    _status, reason = await make_config_check(lambda: [odd]).probe()
    assert "sk-live" not in reason
    assert "(another key)" in reason


async def test_audit_chain_walk_runs_off_the_event_loop_with_room_for_a_cold_drive() -> None:
    """The walk re-hashes every audit row; on the loop it stalled the core on a cold disk."""
    import threading

    from nox.health.checks import AUDIT_CHAIN_TIMEOUT_S

    walked_on: list[threading.Thread] = []

    class _Verifier:
        def verify_chain(self) -> bool:
            walked_on.append(threading.current_thread())
            return True

    check = make_audit_chain_check(_Verifier())
    assert await check.probe() == (HealthStatus.AVAILABLE, "")
    assert walked_on and walked_on[0] is not threading.main_thread()
    assert check.timeout_s == AUDIT_CHAIN_TIMEOUT_S > 5.0
