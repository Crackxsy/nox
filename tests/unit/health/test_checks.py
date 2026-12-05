"""nox.health.checks: the four Failure and Recovery Model rows HealthService did not yet cover."""

from __future__ import annotations

from pathlib import Path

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
    check = make_config_check(lambda: ["bad profile layer"])
    status, reason = await check.probe()
    assert status is HealthStatus.LIMITED
    assert "1 config layer" in reason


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


async def test_a_slow_audit_walk_is_not_a_broken_chain_and_is_not_started_twice() -> None:
    verifier = _Slow()
    check = make_audit_chain_check(verifier, wait_s=0.01)
    for _ in range(3):
        status, reason = await check.probe()
        assert status is HealthStatus.AVAILABLE
        assert "still running" in reason
    assert verifier.walks == 1
    verifier.ok = False
    verifier.release.set()
    check_result = await check.probe()
    while check_result[0] is HealthStatus.AVAILABLE:
        check_result = await check.probe()
    assert check_result == (HealthStatus.UNAVAILABLE, "audit hash chain broken")


async def test_the_last_verdict_is_repeated_during_a_slow_walk() -> None:
    import threading

    gate = threading.Event()

    class _BrokenThenSlow:
        walks = 0

        def verify_chain(self) -> bool:
            self.walks += 1
            if self.walks > 1:
                gate.wait(5)
            return False

    check = make_audit_chain_check(_BrokenThenSlow(), wait_s=0.5)
    assert (await check.probe())[0] is HealthStatus.UNAVAILABLE
    assert await check.probe() == (HealthStatus.UNAVAILABLE, "audit hash chain broken")
    gate.set()


async def test_an_audit_walk_that_never_ends_counts_as_unverifiable() -> None:
    verifier = _Slow()
    now = [0.0]
    check = make_audit_chain_check(verifier, wait_s=0.01, stall_s=600.0, clock=lambda: now[0])
    assert (await check.probe())[0] is HealthStatus.AVAILABLE
    now[0] = 601.0
    status, _reason = await check.probe()
    assert status is HealthStatus.UNAVAILABLE
    verifier.release.set()


async def test_an_audit_verifier_that_raises_is_unavailable() -> None:
    class _Raises:
        def verify_chain(self) -> bool:
            raise OSError("disk gone")

    status, reason = await make_audit_chain_check(_Raises()).probe()
    assert status is HealthStatus.UNAVAILABLE
    assert "disk gone" in reason
