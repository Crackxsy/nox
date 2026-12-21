"""nox.health.checks: the four Failure and Recovery Model rows HealthService did not yet cover."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from nox.core.config import ConfigWarning
from nox.core.events import HealthStatus
from nox.health.checks import (
    config_code,
    config_summary,
    make_audit_chain_check,
    make_config_check,
    make_disk_full_check,
    make_vault_unreachable_check,
)
from tests.unit.fakes import record_health_details


class FakeAudit:
    def __init__(self, ok: bool) -> None:
        self.ok = ok

    def verify_chain(self) -> bool:
        return self.ok


async def test_disk_full_check_available_with_plenty_of_space(tmp_path: Path) -> None:
    check = make_disk_full_check(tmp_path, warn_free_mb=1.0, critical_free_mb=0.1)
    status, reason = await check.probe()
    assert status is HealthStatus.AVAILABLE
    assert reason == "ok"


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
    assert reason == "vault_missing"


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
    assert reason == "audit_chain_broken"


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
    assert reason == "config_strict_values"


def test_config_summary_names_settings_but_no_paths_or_values() -> None:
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
    summary = config_summary(found)
    assert "not used: ipc.bogus" in summary
    assert "strictest value in force: privacy.mode" in summary
    assert "somewhere" not in summary
    assert "secret-value" not in summary
    assert config_code(found[:1]) == "config_settings_ignored"
    unreadable = ConfigWarning(layer="user", source="x", message="m", key="", kind="unreadable")
    assert config_code([*found, unreadable]) == "config_unreadable"


def test_config_check_does_not_repeat_odd_keys() -> None:
    odd = ConfigWarning(
        layer="user",
        source="x",
        message="m",
        key="sk-live-ABC123 not a setting",
        kind="unknown_key",
    )
    summary = config_summary([odd])
    assert "sk-live" not in summary
    assert "(another key)" in summary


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


class _Slow:
    """A chain walk that ends when the test says so."""

    def __init__(self) -> None:
        import threading

        self.release = threading.Event()
        self.walks = 0
        self.ok = True

    def verify_chain(self) -> bool:
        self.walks += 1
        self.release.wait(5)
        return self.ok


async def _until(check: object, wanted: HealthStatus) -> tuple[HealthStatus, str]:
    for _ in range(500):
        result = await check.probe()  # type: ignore[attr-defined]
        if result[0] is wanted:
            return result
    raise AssertionError(f"never reported {wanted}")


async def test_nothing_is_available_before_a_walk_has_completed() -> None:
    verifier = _Slow()
    check = make_audit_chain_check(verifier, wait_s=0.01)
    for _ in range(3):
        assert await check.probe() == (HealthStatus.LIMITED, "audit_chain_pending")
    assert verifier.walks == 1, "a running walk must not be started twice"
    verifier.release.set()
    assert await _until(check, HealthStatus.AVAILABLE) == (HealthStatus.AVAILABLE, "")


async def test_a_good_result_stops_counting_when_the_next_walk_takes_long() -> None:
    verifier = _Slow()
    verifier.release.set()
    now = [0.0]
    check = make_audit_chain_check(verifier, wait_s=0.5, fresh_s=30.0, clock=lambda: now[0])
    assert (await check.probe())[0] is HealthStatus.AVAILABLE
    verifier.release.clear()
    assert (await check.probe())[0] is HealthStatus.AVAILABLE
    now[0] = 31.0
    assert (await check.probe())[0] is HealthStatus.LIMITED
    verifier.release.set()


async def test_a_running_walk_never_hides_an_earlier_failure() -> None:
    verifier = _Slow()
    verifier.ok = False
    verifier.release.set()
    now = [0.0]
    check = make_audit_chain_check(verifier, wait_s=0.5, clock=lambda: now[0])
    broken = (HealthStatus.UNAVAILABLE, "audit_chain_broken")
    assert await check.probe() == broken
    verifier.release.clear()
    assert await check.probe() == broken
    now[0] = 100.0
    assert await check.probe() == broken
    verifier.release.set()


async def test_a_failure_that_ended_between_two_rounds_is_reported_first() -> None:
    verifier = _Slow()
    verifier.ok = False
    check = make_audit_chain_check(verifier, wait_s=0.01)
    assert (await check.probe())[0] is HealthStatus.LIMITED
    verifier.release.set()
    await asyncio.sleep(0.2)
    verifier.ok = True  # a walk started now would find nothing
    assert await check.probe() == (HealthStatus.UNAVAILABLE, "audit_chain_broken")
    assert verifier.walks == 1


async def test_two_probes_at_once_share_one_walk() -> None:
    verifier = _Slow()
    check = make_audit_chain_check(verifier, wait_s=2.0)
    both = asyncio.gather(check.probe(), check.probe())
    await asyncio.sleep(0.05)
    verifier.release.set()
    assert await both == [(HealthStatus.AVAILABLE, "")] * 2
    assert verifier.walks == 1


async def test_an_audit_walk_that_never_ends_counts_as_unverifiable() -> None:
    verifier = _Slow()
    now = [0.0]
    check = make_audit_chain_check(verifier, wait_s=0.01, stall_s=300.0, clock=lambda: now[0])
    assert (await check.probe())[0] is HealthStatus.LIMITED
    now[0] = 301.0
    assert (await check.probe())[0] is HealthStatus.UNAVAILABLE
    assert (await check.probe())[0] is HealthStatus.UNAVAILABLE
    verifier.release.set()


async def test_an_audit_verifier_that_raises_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Raises:
        def verify_chain(self) -> bool:
            raise OSError("disk gone")

    details = record_health_details(monkeypatch)
    status, reason = await make_audit_chain_check(_Raises()).probe()
    assert status is HealthStatus.UNAVAILABLE
    # The code goes to /health; the exception text only to the local log.
    assert reason == "audit_chain_error"
    assert "disk gone" in details.text()
